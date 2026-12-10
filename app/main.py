"""Station de scan des œuvres : serveur web du Pi.

Lancement en local : uvicorn app.main:app --reload
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db, imaging, metadonnees, scanner

log = logging.getLogger("station")
STATIC = Path(__file__).parent / "static"

FORMATS = [
    {"id": "petit", "nom": "Petit", "aide": "jusqu'à A5"},
    {"id": "moyen", "nom": "Moyen", "aide": "jusqu'à A4"},
    {"id": "a3", "nom": "Grand", "aide": "jusqu'à A3"},
    {"id": "plusieurs", "nom": "Très grand ou leporello", "aide": "en plusieurs scans"},
]

_verrou_scan = threading.Lock()


# ---------- outils ----------

def _row(r) -> dict:
    return dict(r) if r else None


def _oeuvre(c, oid: int) -> dict:
    o = _row(c.execute("SELECT * FROM oeuvres WHERE id=?", (oid,)).fetchone())
    if not o:
        raise HTTPException(404, "Œuvre introuvable")
    o["techniques"] = json.loads(o["techniques"])
    parties = [dict(p) for p in c.execute(
        "SELECT * FROM parties WHERE oeuvre_id=? AND etat!='remplacee' ORDER BY numero", (oid,))]
    for p in parties:
        p["controles"] = json.loads(p["controles"])
        p["controles"].pop("_boite", None)
        for k in ("apercu", "detail"):
            if p[k]:
                p[k] = "/media/" + Path(p[k]).relative_to(config.DATA_DIR).as_posix()
        p.pop("fichier")
    o["parties"] = parties
    if o["serie_id"]:
        s = c.execute("SELECT nom FROM series WHERE id=?", (o["serie_id"],)).fetchone()
        o["serie"] = s["nom"] if s else None
    return o


def _nouveau_code(c, oeuvre: dict) -> str:
    lettre = "X"
    if oeuvre["techniques"]:
        t = c.execute("SELECT lettre FROM techniques WHERE id=?", (oeuvre["techniques"][0],)).fetchone()
        if t:
            lettre = t["lettre"]
    annee = f"{oeuvre['annee'] % 100:02d}" if oeuvre["annee"] else "XX"
    prefixe = config.CODE_PATTERN.split("{numero")[0].format(lettre=lettre, annee=annee)
    n = c.execute("SELECT COUNT(*) FROM oeuvres WHERE code LIKE ?", (prefixe + "%",)).fetchone()[0]
    while True:
        n += 1
        code = config.CODE_PATTERN.format(lettre=lettre, annee=annee, numero=n)
        if not c.execute("SELECT 1 FROM oeuvres WHERE code=?", (code,)).fetchone():
            return code


def _traiter_fichier(oid: int, pid: int, fichier: Path, dpi: int) -> None:
    dossier = config.WORK_DIR / f"oeuvre-{oid}"
    dossier.mkdir(parents=True, exist_ok=True)
    try:
        a, ap, de = imaging.preparer_verification(fichier, dpi, dossier, f"p{pid}")
        controles = dict(a.controles, _boite=list(a.boite))
        with db.tx() as c:
            c.execute("""UPDATE parties SET etat='pret', fichier=?, apercu=?, detail=?,
                         largeur_px=?, hauteur_px=?, dpi=?, controles=? WHERE id=?""",
                      (str(fichier), str(ap), str(de), a.largeur_px, a.hauteur_px, dpi,
                       json.dumps(controles), pid))
            c.execute("UPDATE oeuvres SET etat='verification' WHERE id=? AND etat='attente'", (oid,))
    except Exception as e:  # image illisible, disque plein…
        log.exception("traitement")
        with db.tx() as c:
            c.execute("UPDATE parties SET etat='erreur', erreur=? WHERE id=?", (str(e), pid))


def _lancer_scan(oid: int, pid: int) -> None:
    dest = config.WORK_DIR / f"oeuvre-{oid}" / f"p{pid}-brut"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _verrou_scan:  # un seul scan à la fois
        try:
            fichier = scanner.scanner(dest)
        except Exception as e:
            with db.tx() as c:
                c.execute("UPDATE parties SET etat='erreur', erreur=? WHERE id=?", (str(e), pid))
            return
    _traiter_fichier(oid, pid, fichier, scanner.dpi_du_fichier(fichier))


def _surveiller_dossier() -> None:
    """Mode « dossier » : rattache chaque fichier arrivé à la partie en attente."""
    while True:
        try:
            for f in scanner.fichiers_arrives():
                with db.tx() as c:
                    p = c.execute("""SELECT parties.id, parties.oeuvre_id FROM parties
                                     JOIN oeuvres ON oeuvres.id = parties.oeuvre_id
                                     WHERE parties.etat='scan' AND oeuvres.etat IN ('attente','verification')
                                     ORDER BY parties.id LIMIT 1""").fetchone()
                if not p:
                    break  # personne n'attend : on laisse le fichier, il sera pris au prochain « Scanner »
                dest = config.WORK_DIR / f"oeuvre-{p['oeuvre_id']}" / f"p{p['id']}-brut{f.suffix.lower()}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), dest)
                _traiter_fichier(p["oeuvre_id"], p["id"], dest, scanner.dpi_du_fichier(dest))
        except Exception:
            log.exception("surveillance du dossier")
        time.sleep(1)


def _demarrage() -> None:
    db.init()
    # Après une coupure : un scan interrompu est marqué en erreur, l'appli proposera de le refaire.
    with db.tx() as c:
        if scanner.peut_piloter():
            c.execute("UPDATE parties SET etat='erreur', erreur='Scan interrompu' WHERE etat='scan'")
    if config.SCANNER_MODE == "dossier":
        threading.Thread(target=_surveiller_dossier, daemon=True).start()


@asynccontextmanager
async def _cycle(_app):
    _demarrage()
    yield


app = FastAPI(title="Station de scan", lifespan=_cycle)


# ---------- référentiels ----------

@app.get("/api/sante")
def sante():
    libre = shutil.disk_usage(config.DATA_DIR).free
    return {"ok": True, "mode": config.SCANNER_MODE, "disque_libre_go": round(libre / 1e9, 1),
            "heure": datetime.now().isoformat(timespec="seconds")}


@app.get("/api/referentiel")
def referentiel():
    with db.tx() as c:
        return {
            "techniques": [dict(r) for r in c.execute("SELECT * FROM techniques ORDER BY ordre, nom")],
            "series": [dict(r, techniques=json.loads(r["techniques"]))
                       for r in c.execute("SELECT * FROM series ORDER BY nom COLLATE NOCASE")],
            "formats": FORMATS,
            "pilotage": scanner.peut_piloter(),
            "depot_fichier": config.SCANNER_MODE == "simulation" or config.DEPOT_FICHIER,
        }


class NouvelleTechnique(BaseModel):
    nom: str = Field(min_length=1, max_length=60)
    lettre: Optional[str] = Field(default=None, max_length=1)


@app.post("/api/techniques")
def ajouter_technique(t: NouvelleTechnique):
    nom = t.nom.strip()
    lettre = (t.lettre or nom[0]).upper()
    with db.tx() as c:
        ex = c.execute("SELECT * FROM techniques WHERE nom=? COLLATE NOCASE", (nom,)).fetchone()
        if ex:
            return dict(ex)
        ordre = c.execute("SELECT COALESCE(MAX(ordre),0)+1 FROM techniques").fetchone()[0]
        cur = c.execute("INSERT INTO techniques (nom, lettre, ordre) VALUES (?,?,?)", (nom, lettre, ordre))
        return dict(c.execute("SELECT * FROM techniques WHERE id=?", (cur.lastrowid,)).fetchone())


class NouvelleSerie(BaseModel):
    nom: str = Field(min_length=1, max_length=120)
    depuis_id: Optional[int] = None   # « reprendre une série existante »


@app.post("/api/series")
def ajouter_serie(s: NouvelleSerie):
    nom = s.nom.strip()
    with db.tx() as c:
        ex = c.execute("SELECT * FROM series WHERE nom=? COLLATE NOCASE", (nom,)).fetchone()
        if ex:
            raise HTTPException(409, "Cette série existe déjà")
        fmt, annee, techs = None, None, "[]"
        if s.depuis_id:
            src = c.execute("SELECT * FROM series WHERE id=?", (s.depuis_id,)).fetchone()
            if src:
                fmt, annee, techs = src["format"], src["annee"], src["techniques"]
        cur = c.execute("INSERT INTO series (nom, format, annee, techniques) VALUES (?,?,?,?)",
                        (nom, fmt, annee, techs))
        r = c.execute("SELECT * FROM series WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(r, techniques=json.loads(r["techniques"]))


# ---------- œuvres ----------

class Fiche(BaseModel):
    titre: Optional[str] = Field(default=None, max_length=200)
    serie_id: Optional[int] = None
    format: str
    annee: Optional[int] = Field(default=None, ge=1940, le=2100)
    mois: Optional[int] = Field(default=None, ge=1, le=12)
    vers: bool = False
    techniques: list[int] = []


@app.get("/api/en-cours")
def en_cours():
    with db.tx() as c:
        r = c.execute("""SELECT id FROM oeuvres WHERE etat IN ('attente','verification')
                         ORDER BY id DESC LIMIT 1""").fetchone()
        return _oeuvre(c, r["id"]) if r else None


@app.post("/api/oeuvres")
def creer(f: Fiche):
    if f.format not in {x["id"] for x in FORMATS}:
        raise HTTPException(422, "Format inconnu")
    with db.tx() as c:
        cur = c.execute("""INSERT INTO oeuvres (titre, serie_id, format, annee, mois, vers,
                           techniques, plusieurs_parties) VALUES (?,?,?,?,?,?,?,?)""",
                        ((f.titre or "").strip() or None, f.serie_id, f.format, f.annee, f.mois,
                         int(f.vers), json.dumps(f.techniques), int(f.format == "plusieurs")))
        if f.serie_id:  # la série retient les derniers choix
            c.execute("UPDATE series SET techniques=?, format=COALESCE(format,?), annee=COALESCE(annee,?) WHERE id=?",
                      (json.dumps(f.techniques), f.format, f.annee, f.serie_id))
        return _oeuvre(c, cur.lastrowid)


@app.put("/api/oeuvres/{oid}")
def modifier(oid: int, f: Fiche):
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] in ("validee", "annulee"):
            raise HTTPException(409, "Cette œuvre est déjà enregistrée")
        c.execute("""UPDATE oeuvres SET titre=?, serie_id=?, format=?, annee=?, mois=?, vers=?,
                     techniques=?, plusieurs_parties=? WHERE id=?""",
                  ((f.titre or "").strip() or None, f.serie_id, f.format, f.annee, f.mois, int(f.vers),
                   json.dumps(f.techniques), int(f.format == "plusieurs"), oid))
        return _oeuvre(c, oid)


@app.get("/api/oeuvres/{oid}")
def lire(oid: int):
    with db.tx() as c:
        return _oeuvre(c, oid)


def _nouvelle_partie(oid: int, refaire: Optional[int]) -> Optional[int]:
    """Prépare la partie à scanner (ou la remplace). None si un scan est déjà en cours."""
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] not in ("attente", "verification"):
            raise HTTPException(409, "Cette œuvre est déjà enregistrée")
        if any(p["etat"] == "scan" for p in o["parties"]):
            return None  # double appui : on ignore
        if refaire:
            old = c.execute("SELECT * FROM parties WHERE oeuvre_id=? AND numero=? AND etat!='remplacee'",
                            (oid, refaire)).fetchone()
            if not old:
                raise HTTPException(404, "Partie introuvable")
            c.execute("UPDATE parties SET etat='remplacee' WHERE id=?", (old["id"],))
            numero = refaire
        elif not o["plusieurs_parties"]:
            # Œuvre en un seul scan : un nouveau scan remplace le précédent
            c.execute("UPDATE parties SET etat='remplacee' WHERE oeuvre_id=? AND etat!='remplacee'", (oid,))
            numero = 1
        else:
            numero = len(o["parties"]) + 1
        cur = c.execute("INSERT INTO parties (oeuvre_id, numero) VALUES (?,?)", (oid, numero))
        c.execute("UPDATE oeuvres SET etat='attente' WHERE id=?", (oid,))
        return cur.lastrowid


@app.post("/api/oeuvres/{oid}/scanner")
def scanner_partie(oid: int, refaire: Optional[int] = None):
    """Démarre le scan d'une nouvelle partie (ou remplace la partie `refaire`)."""
    pid = _nouvelle_partie(oid, refaire)
    if pid and scanner.peut_piloter():
        threading.Thread(target=_lancer_scan, args=(oid, pid), daemon=True).start()
    return lire(oid)


@app.post("/api/oeuvres/{oid}/fichier")
def deposer_fichier(oid: int, fichier: UploadFile, refaire: Optional[int] = None):
    """Utilise un fichier existant (vrai scan, photo) à la place d'un scan."""
    ext = Path(fichier.filename or "").suffix.lower()
    if ext not in scanner.FORMATS_IMAGE:
        raise HTTPException(422, "Format non pris en charge : JPEG, PNG ou TIFF")
    pid = _nouvelle_partie(oid, refaire)
    if not pid:
        raise HTTPException(409, "Un scan est déjà en cours")
    dest = config.WORK_DIR / f"oeuvre-{oid}" / f"p{pid}-brut{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(ext + ".tmp")
    with open(tmp, "wb") as f:
        shutil.copyfileobj(fichier.file, f, 4 << 20)
    tmp.replace(dest)
    threading.Thread(target=_traiter_fichier, args=(oid, pid, dest, scanner.dpi_du_fichier(dest)),
                     daemon=True).start()
    return lire(oid)


@app.post("/api/oeuvres/{oid}/valider")
def valider(oid: int):
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] == "validee":
            return o
        parties = c.execute("SELECT * FROM parties WHERE oeuvre_id=? AND etat='pret' ORDER BY numero",
                            (oid,)).fetchall()
        if not parties or any(p["etat"] != "pret" for p in o["parties"]):
            raise HTTPException(409, "Il reste un scan en cours ou en erreur")
        code = _nouveau_code(c, o)
        arch = config.ARCHIVE_DIR / code
        arch.mkdir(parents=True, exist_ok=True)
        larg = haut = 0.0
        for p in parties:  # parties posées côte à côte
            larg += round(p["largeur_px"] / p["dpi"] * 2.54, 1)
            haut = max(haut, round(p["hauteur_px"] / p["dpi"] * 2.54, 1))
        noms = {t["id"]: t["nom"] for t in c.execute("SELECT id, nom FROM techniques")}
        fiche = dict(o, code=code, largeur_cm=larg, hauteur_cm=haut,
                     techniques_noms=[noms[t] for t in o["techniques"] if t in noms])
        d = metadonnees.description(fiche)
        for p in parties:
            ctrl = json.loads(p["controles"])
            seule = len(parties) == 1
            base = code if seule else f"{code}-p{p['numero']}"
            partie = "" if seule else f"partie {p['numero']} sur {len(parties)}"
            imaging.archiver(Path(p["fichier"]), tuple(ctrl["_boite"]), p["dpi"],
                             arch / f"{base}.jpg", config.WEB_DIR, base,
                             exif=metadonnees.exif(d, p["dpi"], partie),
                             xmp=metadonnees.xmp(d, p["dpi"], partie))
        (arch / "fiche.json").write_text(json.dumps(dict(fiche, metadonnees=d), ensure_ascii=False, indent=1, default=str))
        c.execute("""UPDATE oeuvres SET code=?, etat='validee', largeur_cm=?, hauteur_cm=?,
                     validee_le=datetime('now','localtime') WHERE id=?""", (code, larg, haut, oid))
        res = _oeuvre(c, oid)
    shutil.move(str(config.WORK_DIR / f"oeuvre-{oid}"), str(config.TRASH_DIR / f"oeuvre-{oid}-brut"))
    return res


@app.post("/api/oeuvres/{oid}/annuler")
def annuler(oid: int):
    with db.tx() as c:
        _oeuvre(c, oid)
        c.execute("UPDATE oeuvres SET etat='annulee' WHERE id=? AND etat!='validee'", (oid,))
    src = config.WORK_DIR / f"oeuvre-{oid}"
    if src.exists():
        shutil.move(str(src), str(config.TRASH_DIR / f"oeuvre-{oid}-annulee-{int(time.time())}"))
    return {"ok": True}


@app.get("/api/catalogue")
def catalogue(limite: int = 60):
    with db.tx() as c:
        rows = c.execute("""SELECT oeuvres.*, series.nom AS serie FROM oeuvres
                            LEFT JOIN series ON series.id = oeuvres.serie_id
                            WHERE etat='validee' ORDER BY validee_le DESC LIMIT ?""", (limite,)).fetchall()
        out = []
        for r in rows:
            d = dict(r, techniques=json.loads(r["techniques"]))
            base = d["code"] if not d["plusieurs_parties"] else f"{d['code']}-p1"
            d["vignette"] = f"/media/web/{base}-{imaging.VIGNETTE_PX}.webp"
            out.append(d)
        return out


# ---------- fichiers ----------

@app.get("/api/parties/{pid}/zone")
def zone(pid: int, x0: float, y0: float, x1: float, y1: float, largeur: int = 1200):
    """Zoom de la visionneuse : un morceau du scan en pleine définition."""
    with db.tx() as c:
        p = c.execute("SELECT * FROM parties WHERE id=?", (pid,)).fetchone()
        if not p:
            raise HTTPException(404)
        code = c.execute("SELECT code FROM oeuvres WHERE id=?", (p["oeuvre_id"],)).fetchone()["code"]
    ctrl = json.loads(p["controles"])
    source = Path(p["fichier"]) if p["fichier"] else None
    boite = tuple(ctrl.get("_boite", (0, 0, 0, 0)))
    if code:  # après validation : l'original recadré est dans les archives
        arch = config.ARCHIVE_DIR / code
        cands = [arch / f"{code}-p{p['numero']}.jpg", arch / f"{code}.jpg"]
        source = next((x for x in cands if x.exists()), None)
        if source:
            from PIL import Image
            with Image.open(source) as im:
                boite = (0, 0, im.width, im.height)
    if not source or not source.exists():
        raise HTTPException(404)
    if x1 <= x0 or y1 <= y0:
        raise HTTPException(422)
    return Response(imaging.zone(source, boite, x0, y0, x1, y1, largeur), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600"})


@app.get("/media/{chemin:path}")
def media(chemin: str):
    p = (config.DATA_DIR / chemin).resolve()
    if config.DATA_DIR.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/")
def accueil():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon():
    return FileResponse(STATIC / "favicon.png")


class _StaticSansCache(StaticFiles):
    """Le navigateur revérifie toujours le JS/CSS : une mise à jour se voit au premier rechargement."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/static", _StaticSansCache(directory=STATIC), name="static")
