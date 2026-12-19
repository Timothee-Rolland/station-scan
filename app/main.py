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

from . import assemblage, config, controle, db, detourage, fusion, imaging, metadonnees, rangement, scanner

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


def _url(chemin) -> Optional[str]:
    if not chemin:
        return None
    return "/media/" + Path(chemin).relative_to(config.DATA_DIR).as_posix() + f"?v={int(Path(chemin).stat().st_mtime) if Path(chemin).exists() else 0}"


def _oeuvre(c, oid: int) -> dict:
    o = _row(c.execute("SELECT * FROM oeuvres WHERE id=?", (oid,)).fetchone())
    if not o:
        raise HTTPException(404, "Œuvre introuvable")
    o["techniques"] = json.loads(o["techniques"])
    parties = [dict(p) for p in c.execute(
        "SELECT * FROM parties WHERE oeuvre_id=? AND etat!='remplacee' ORDER BY numero", (oid,))]
    for p in parties:
        ctrl = json.loads(p["controles"])
        p["cadrage"] = ctrl.pop("_cadrage", None)
        p["cadrage_auto"] = ctrl.pop("_auto", None)
        entier = ctrl.pop("_entier", None)
        ctrl.pop("_boite", None)
        p["controles"] = ctrl
        p["entier"] = _url(entier)
        for k in ("apercu", "detail"):
            p[k] = _url(p[k])
        p.pop("fichier")
    o["parties"] = parties
    asm = json.loads(o["assemblage"]) if o.get("assemblage") else None
    if asm:
        asm["apercu"] = _url(asm["apercu"])
    o["assemblage"] = asm
    suivi = _enregistrements.get(oid)
    o["enregistrement"] = (dict(suivi, duree=int(time.time() - suivi["debut"])) if suivi and "debut" in suivi
                           else (dict(suivi) if suivi else None))
    if o["serie_id"]:
        s = c.execute("SELECT nom FROM series WHERE id=?", (o["serie_id"],)).fetchone()
        o["serie"] = s["nom"] if s else None
    if o.get("verso_de"):
        r = c.execute("SELECT id, code, titre, etat FROM oeuvres WHERE id=?", (o["verso_de"],)).fetchone()
        o["recto"] = dict(r) if r else None
    else:
        v = _verso_de(c, oid)
        o["verso"] = {"id": v["id"], "code": v["code"], "etat": v["etat"]} if v else None
    return o


def _archive(o: dict) -> Path:
    """Dossier actuel d'une œuvre validée (voir rangement.py)."""
    return config.ARCHIVE_DIR / (o.get("dossier") or o["code"])


def _ecrire_fiches(arch: Path, fiche: dict, d: dict) -> None:
    (arch / rangement.FICHE_TXT).write_text(rangement.fiche_texte(d, fiche), encoding="utf-8")
    (arch / rangement.FICHE_JSON).write_text(json.dumps(dict(fiche, metadonnees=d), ensure_ascii=False,
                                                         indent=1, default=str))


def _nouveau_code(c, oeuvre: dict) -> str:
    lettre = "X"
    if oeuvre["techniques"]:
        t = c.execute("SELECT lettre FROM techniques WHERE id=?", (oeuvre["techniques"][0],)).fetchone()
        if t:
            lettre = t["lettre"]
    annee = f"{oeuvre['annee'] % 100:02d}" if oeuvre["annee"] else "XX"
    serie = ""
    if oeuvre.get("serie_id"):
        r = c.execute("SELECT abrev FROM series WHERE id=?", (oeuvre["serie_id"],)).fetchone()
        serie = (r["abrev"] or "") if r else ""

    def former(n: int) -> str:
        code = config.CODE_PATTERN.format(lettre=lettre, serie=serie, annee=annee, numero=n)
        while "--" in code:   # pas de série : on retire le segment vide
            code = code.replace("--", "-")
        return code.strip("-")

    prefixe = former(0)[: -len(f"{0:03d}")]
    n = c.execute("SELECT COUNT(*) FROM oeuvres WHERE code LIKE ?", (prefixe + "%",)).fetchone()[0]
    while True:
        n += 1
        code = former(n)
        if not c.execute("SELECT 1 FROM oeuvres WHERE code=? UNION SELECT 1 FROM codes_retires WHERE code=?",
                         (code, code)).fetchone():
            return code


def _alertes_scan(oid: int, pid: int, fichier: Path, dpi: int, cadrage: dict) -> dict:
    """Œuvre en plusieurs parties : ce scan est-il à refaire tout de suite ? (voir controle.py)"""
    with db.tx() as c:
        o = c.execute("SELECT plusieurs_parties, sens FROM oeuvres WHERE id=?", (oid,)).fetchone()
        if not o["plusieurs_parties"]:
            return {}
        avant = c.execute("""SELECT fichier, controles FROM parties WHERE oeuvre_id=? AND etat='pret' AND numero <
                             (SELECT numero FROM parties WHERE id=?) ORDER BY numero DESC LIMIT 1""",
                          (oid, pid)).fetchone()
    precedent = (Path(avant["fichier"]), json.loads(avant["controles"]).get("_cadrage")) if avant else None
    try:
        return controle.apres_scan(fichier, dpi, o["sens"], precedent, cadrage)
    except Exception:   # noqa: BLE001 — une alerte manquée ne doit jamais faire perdre un scan
        log.exception("contrôle après scan")
        return {}


def _traiter_fichier(oid: int, pid: int, fichier: Path, dpi: int, cadrage: Optional[dict] = None) -> None:
    dossier = config.WORK_DIR / f"oeuvre-{oid}"
    dossier.mkdir(parents=True, exist_ok=True)
    try:
        a, cadrage_final, ap, de, en = imaging.preparer_verification(fichier, dossier, f"p{pid}", cadrage)
        auto = cadrage_final if cadrage is None else None
        alertes = _alertes_scan(oid, pid, fichier, dpi, cadrage_final) if cadrage is None else None
        with db.tx() as c:
            if auto is None:
                ancien = json.loads(c.execute("SELECT controles FROM parties WHERE id=?", (pid,)).fetchone()[0])
                auto, alertes = ancien.get("_auto"), ancien.get("alertes")
            controles = dict(a.controles, alertes=alertes or {}, _cadrage=cadrage_final, _auto=auto,
                             _entier=str(en))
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


def _limiter_arenes() -> None:
    """Moins de tas mémoire séparés par fil (glibc) : la mémoire rendue revient vraiment au système,
    au lieu de rester éparpillée puis partir en swap sur le Pi (équivaut à MALLOC_ARENA_MAX=2)."""
    import ctypes
    try:
        ctypes.CDLL("libc.so.6").mallopt(-8, 2)     # M_ARENA_MAX
    except (OSError, AttributeError):                # pas Linux/glibc (Mac de test)
        pass


def _demarrage() -> None:
    _limiter_arenes()
    db.init()
    # Après une coupure : un scan interrompu est marqué en erreur, l'appli proposera de le refaire.
    with db.tx() as c:
        if scanner.peut_piloter():
            c.execute("UPDATE parties SET etat='erreur', erreur='Scan interrompu' WHERE etat='scan'")
    if config.SCANNER_MODE == "dossier":
        threading.Thread(target=_surveiller_dossier, daemon=True).start()
    try:
        _vider_fusions_precedentes()
    except OSError:
        log.exception("Ménage des anciennes fusions impossible")
    threading.Thread(target=_retirer_versions_web, daemon=True).start()


def _retirer_versions_web() -> None:
    """Les copies « Versions web » des dossiers d'œuvres ne servent plus (le site fait ses images
    depuis le PNG) : on les retire. Celles de l'appli (config.WEB_DIR) restent."""
    for d in [*config.ARCHIVE_DIR.glob(f"*/{rangement.WEB}"), *config.ARCHIVE_DIR.glob(f"*/*/{rangement.WEB}")]:
        try:
            shutil.rmtree(d)
            log.info("Retiré : %s", d)
        except OSError:
            log.exception("Impossible de retirer %s", d)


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


@app.get("/api/version")
def version():
    """Empreinte de ce que l'écran affiche (fiches, séries, techniques, lieux) : l'appli la relit
    souvent et se met à jour toute seule quand elle change (renommage ici, sur un autre appareil ou depuis le site)."""
    with db.tx() as c:
        parts = [tuple(c.execute("SELECT COUNT(*), MAX(id), MAX(modifiee_le), MAX(validee_le), "
                                 "GROUP_CONCAT(etat), SUM(LENGTH(COALESCE(titre,''))) FROM oeuvres").fetchone())]
        for t in ("series", "techniques", "lieux"):
            parts.append(tuple(c.execute(f"SELECT COUNT(*), GROUP_CONCAT(id || ':' || nom, '|') FROM {t}").fetchone()))
    import hashlib
    return {"version": hashlib.sha1(repr(parts).encode()).hexdigest()[:16]}


@app.get("/api/referentiel")
def referentiel():
    with db.tx() as c:
        return {
            "techniques": [dict(r) for r in c.execute("SELECT * FROM techniques ORDER BY ordre, nom")],
            "series": [dict(r, techniques=json.loads(r["techniques"]))
                       for r in c.execute("SELECT * FROM series ORDER BY nom COLLATE NOCASE")],
            "lieux": [r["nom"] for r in c.execute("SELECT nom FROM lieux ORDER BY nom COLLATE NOCASE")],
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
        cur = c.execute("INSERT INTO series (nom, format, annee, techniques, abrev) VALUES (?,?,?,?,?)",
                        (nom, fmt, annee, techs, db.abreviation(c, nom)))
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
    lieu: Optional[str] = Field(default=None, max_length=200)
    verso_de: Optional[int] = None      # verso d'une œuvre peinte des deux côtés : son recto


VERSO = "Verso"   # dossier du verso, dans celui du recto


def _verso_de(c, oid: int) -> Optional[dict]:
    """Verso vivant d'une œuvre (en cours ou enregistré), ou None."""
    return _row(c.execute("""SELECT * FROM oeuvres WHERE verso_de=? AND etat NOT IN ('annulee','corbeille')
                             ORDER BY id DESC LIMIT 1""", (oid,)).fetchone())


def _code_verso(c, code_recto: str, oid: int) -> str:
    """Code du verso : celui du recto suivi de V (sans tiret : les fichiers « code-… » du recto restent à part)."""
    n = 1
    while True:
        code = f"{code_recto}V" + (str(n) if n > 1 else "")
        if not c.execute("""SELECT 1 FROM oeuvres WHERE code=? AND id!=?
                            UNION SELECT 1 FROM codes_retires WHERE code=?""", (code, oid, code)).fetchone():
            return code
        n += 1


def _lieu(c, nom: Optional[str]) -> Optional[str]:
    """Lieu tel qu'il est écrit dans la liste (créé s'il est nouveau), ou None."""
    nom = " ".join((nom or "").split())
    if not nom:
        return None
    ex = c.execute("SELECT nom FROM lieux WHERE nom=? COLLATE NOCASE", (nom,)).fetchone()
    if ex:
        return ex["nom"]
    c.execute("INSERT INTO lieux (nom) VALUES (?)", (nom,))
    return nom


def _verifier_pas_publiee(o: dict) -> None:
    # dès que sa fiche existe sur le site (publiée ou non), c'est le site qui fait foi
    if o.get("site_id") or o.get("site_publiee"):
        etat = "publiée" if o.get("site_publiee") else "envoyée"
        raise HTTPException(409, f"Cette œuvre est {etat} sur le site ({o.get('site_id') or 'CRH'}) : "
                                 "sa fiche se modifie maintenant dans l'atelier du site")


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
        if f.verso_de:     # verso d'une œuvre enregistrée : même œuvre, scannée de l'autre côté
            r = c.execute("SELECT etat, verso_de FROM oeuvres WHERE id=?", (f.verso_de,)).fetchone()
            if not r or r["etat"] != "validee":
                raise HTTPException(409, "Le recto doit d'abord être enregistré")
            if r["verso_de"]:
                raise HTTPException(409, "Cette œuvre est déjà un verso")
            if _verso_de(c, f.verso_de):
                raise HTTPException(409, "Cette œuvre a déjà un verso")
        cur = c.execute("""INSERT INTO oeuvres (titre, serie_id, format, annee, mois, vers,
                           techniques, plusieurs_parties, lieu, verso_de) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        ((f.titre or "").strip() or None, f.serie_id, f.format, f.annee, f.mois,
                         int(f.vers), json.dumps(f.techniques), int(f.format == "plusieurs"), _lieu(c, f.lieu),
                         f.verso_de))
        if f.serie_id:  # la série retient les derniers choix
            c.execute("UPDATE series SET techniques=?, format=COALESCE(format,?), annee=COALESCE(annee,?) WHERE id=?",
                      (json.dumps(f.techniques), f.format, f.annee, f.serie_id))
        return _oeuvre(c, cur.lastrowid)


def _pas_pendant_enregistrement(oid: int):
    """Pendant l'enregistrement (fusion…), l'œuvre et ses fichiers ne doivent pas bouger."""
    if (_enregistrements.get(oid) or {}).get("etat") == "en_cours":
        raise HTTPException(409, "L'enregistrement de cette œuvre est en cours : attends qu'il soit fini")


@app.put("/api/oeuvres/{oid}")
def modifier(oid: int, f: Fiche):
    _pas_pendant_enregistrement(oid)
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] in ("validee", "annulee"):
            raise HTTPException(409, "Cette œuvre est déjà enregistrée")
        c.execute("""UPDATE oeuvres SET titre=?, serie_id=?, format=?, annee=?, mois=?, vers=?,
                     techniques=?, plusieurs_parties=?, lieu=? WHERE id=?""",
                  ((f.titre or "").strip() or None, f.serie_id, f.format, f.annee, f.mois, int(f.vers),
                   json.dumps(f.techniques), int(f.format == "plusieurs"), _lieu(c, f.lieu), oid))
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
        c.execute("UPDATE oeuvres SET etat='attente', assemblage=NULL WHERE id=?", (oid,))
        return cur.lastrowid


@app.post("/api/oeuvres/{oid}/scanner")
def scanner_partie(oid: int, refaire: Optional[int] = None):
    """Démarre le scan d'une nouvelle partie (ou remplace la partie `refaire`)."""
    _pas_pendant_enregistrement(oid)
    pid = _nouvelle_partie(oid, refaire)
    if pid and scanner.peut_piloter():
        threading.Thread(target=_lancer_scan, args=(oid, pid), daemon=True).start()
    return lire(oid)


@app.post("/api/parties/{pid}/garder")
def garder_partie(pid: int):
    """« Garder ce scan » : l'alerte a été lue, elle ne revient plus."""
    with db.tx() as c:
        p = c.execute("SELECT oeuvre_id, controles FROM parties WHERE id=?", (pid,)).fetchone()
        if not p:
            raise HTTPException(404, "Partie introuvable")
        c.execute("UPDATE parties SET controles=? WHERE id=?",
                  (json.dumps(dict(json.loads(p["controles"]), alertes={})), pid))
    return lire(p["oeuvre_id"])


@app.post("/api/oeuvres/{oid}/fichier")
def deposer_fichier(oid: int, fichier: UploadFile, refaire: Optional[int] = None):
    """Utilise un fichier existant (vrai scan, photo) à la place d'un scan."""
    ext = Path(fichier.filename or "").suffix.lower()
    if ext not in scanner.FORMATS_IMAGE:
        raise HTTPException(422, "Format non pris en charge : JPEG, PNG ou TIFF")
    _pas_pendant_enregistrement(oid)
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


def _invalider_assemblage(oid: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE oeuvres SET assemblage=NULL WHERE id=?", (oid,))


VERSION_ASSEMBLAGE = 9   # à changer quand le calcul des raccords change : on le refait à la validation


def _cadrage_choisi(p) -> tuple[dict, bool]:
    """Cadrage d'une partie, et s'il a été réglé à la main."""
    ctrl = json.loads(p["controles"])
    cad = ctrl.get("_cadrage") or imaging.cadrage_vide()
    auto = ctrl.get("_auto")
    return cad, bool(auto) and cad != auto


def _calculer_assemblage(oid: int, parties=None) -> dict:
    """Raccord des parties sur les aperçus : rapide, sert à l'écran de vérification
    et donne les décalages reportés en pleine définition à la validation (voir fusion.py).
    `parties` : pour refaire la fusion d'une œuvre validée, à partir de ses scans d'origine."""
    with db.tx() as c:
        sens = c.execute("SELECT sens FROM oeuvres WHERE id=?", (oid,)).fetchone()["sens"]
        if parties is None:
            parties = c.execute("SELECT * FROM parties WHERE oeuvre_id=? AND etat='pret' ORDER BY numero",
                                (oid,)).fetchall()
    # une page décodée à la fois, en réduit ; toutes à l'échelle de la première
    apercus, cadres, ref = [], [], None
    couchees, vus = fusion.lire_pages([p["fichier"] for p in parties], sens)
    for i, p in enumerate(parties):
        cad, manuel = _cadrage_choisi(p)
        if couchees[i] and not manuel:   # scan couché : des deux quarts de tour, celui qui raccorde
            essais = []
            for q in (1, 3):
                a, c2, r = fusion.apercu(Path(p["fichier"]), dict(cad, quarts=q, angle=0.0), False, sens, ref)
                voisine = apercus[-1] if apercus else fusion.apercu(
                    Path(parties[i + 1]["fichier"]), *_cadrage_choisi(parties[i + 1]), sens, r)[0]
                j = assemblage.analyser([voisine, a] if apercus else [a, voisine], sens)[0]
                essais.append((j.points, j.score, q, a, c2, r))
            *_, q, a, cad, ref = max(essais, key=lambda e: e[:2])
            log.info("Œuvre %s : scan %s couché, remis droit (%s quart de tour)", oid, p["numero"], q)
        else:
            a, cad, ref = fusion.apercu(Path(p["fichier"]), cad, manuel, sens, ref)
        apercus.append(a); cadres.append(cad)
    js = assemblage.analyser(apercus, sens)
    angles = assemblage.angles_parties(js, sens)
    if any(abs(x) >= 0.02 for x in angles):      # pages remises parallèles, puis deuxième passe
        apercus = [assemblage.tourner_partie(a, x) for a, x in zip(apercus, angles)]
        js = assemblage.analyser(apercus, sens)
    else:
        angles = [0.0] * len(apercus)
    image = assemblage.assembler(apercus, js, [1.0] * len(apercus), sens, assemblage.coutures(apercus, js, sens))
    image.thumbnail((2400, 2400))
    chemin = config.WORK_DIR / f"oeuvre-{oid}" / "assemblage-apercu.jpg"
    chemin.parent.mkdir(parents=True, exist_ok=True)
    imaging._jpeg(image, chemin, 82)
    asm = {"jointures": [vars(j) for j in js], "fiable": all(j.fiable for j in js),
           "douteuses": [i + 1 for i, j in enumerate(js) if not j.fiable],
           "avertissements": fusion.avertissements(apercus, js, vus, sens),
           "recouvrements": assemblage.recouvrements_retenus(js),
           "largeurs_apercu": [a.width for a in apercus], "hauteurs_apercu": [a.height for a in apercus],
           "apercu": str(chemin), "echelle": ref, "angles": angles, "cadres": cadres,
           "version": VERSION_ASSEMBLAGE}
    with db.tx() as c:
        c.execute("UPDATE oeuvres SET assemblage=? WHERE id=?", (json.dumps(asm), oid))
    return asm


@app.post("/api/oeuvres/{oid}/assembler")
def assembler(oid: int):
    _pas_pendant_enregistrement(oid)
    with db.tx() as c:
        o = _oeuvre(c, oid)
    prets = [p for p in o["parties"] if p["etat"] == "pret"]
    if len(prets) < 2:
        raise HTTPException(409, "Il faut au moins deux parties")
    _calculer_assemblage(oid)
    return lire(oid)


class Sens(BaseModel):
    sens: str = Field(pattern="^(droite|bas)$")


@app.put("/api/oeuvres/{oid}/sens")
def changer_sens(oid: int, s: Sens):
    _pas_pendant_enregistrement(oid)
    with db.tx() as c:
        _oeuvre(c, oid)
        c.execute("UPDATE oeuvres SET sens=?, assemblage=NULL WHERE id=?", (s.sens, oid))
    return lire(oid)


@app.post("/api/oeuvres/{oid}/valider")
def valider(oid: int):
    """Lance l'enregistrement en tâche de fond (plusieurs minutes pour un long leporello sur le Pi) :
    la page suit l'avancement en relisant l'œuvre, et un second clic ne relance rien."""
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] == "validee":
            return o
        prets = [p for p in o["parties"] if p["etat"] == "pret"]
        if not prets or any(p["etat"] != "pret" for p in o["parties"]):
            raise HTTPException(409, "Il reste un scan en cours ou en erreur")
    suivi = _enregistrements.get(oid)
    if suivi and suivi["etat"] == "en_cours":
        return lire(oid)
    if not _verrou_validation.acquire(blocking=False):
        raise HTTPException(409, "Une autre œuvre est en train d'être enregistrée, patiente un peu")
    _enregistrements[oid] = {"etat": "en_cours", "etape": "Préparation", "debut": time.time()}

    def travail():
        try:
            _valider(oid)
            _enregistrements.pop(oid, None)
        except HTTPException as e:
            _enregistrements[oid] = {"etat": "erreur", "message": e.detail}
        except Exception as e:   # noqa: BLE001 — on le dit à la page au lieu de rester bloqué
            log.exception("Enregistrement de l'œuvre %s impossible", oid)
            _enregistrements[oid] = {"etat": "erreur", "message": f"L'enregistrement a échoué ({e})"}
        finally:
            _verrou_validation.release()
            _rendre_memoire()

    threading.Thread(target=travail, name=f"enregistrement-{oid}", daemon=True).start()
    return lire(oid)


_verrou_validation = threading.Lock()
_enregistrements: dict[int, dict] = {}   # œuvre → avancement de l'enregistrement en cours ou dernière erreur


def _rendre_memoire() -> None:
    """Rend au système la mémoire des grosses images (sinon elle reste en swap sur le Pi)."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):   # pas Linux/glibc (Mac de test)
        pass


def _etape(oid: int, texte: str) -> None:
    if oid in _enregistrements:
        _enregistrements[oid]["etape"] = texte


def _valider(oid: int):
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] == "validee":
            return o
        parties = c.execute("SELECT * FROM parties WHERE oeuvre_id=? AND etat='pret' ORDER BY numero",
                            (oid,)).fetchall()
        if not parties or any(p["etat"] != "pret" for p in o["parties"]):
            raise HTTPException(409, "Il reste un scan en cours ou en erreur")
        o_brut = c.execute("SELECT sens, assemblage FROM oeuvres WHERE id=?", (oid,)).fetchone()
        recto = _row(c.execute("SELECT * FROM oeuvres WHERE id=?", (o["verso_de"],)).fetchone()) if o.get("verso_de") else None
        if recto and recto["etat"] != "validee":
            raise HTTPException(409, "Le recto de ce verso n'est plus dans le catalogue")
        code = _code_verso(c, recto["code"], oid) if recto else _nouveau_code(c, o)
        larg = haut = 0.0
        for p in parties:  # parties posées côte à côte
            larg += round(p["largeur_px"] / p["dpi"] * 2.54, 1)
            haut = max(haut, round(p["hauteur_px"] / p["dpi"] * 2.54, 1))
        noms = {t["id"]: t["nom"] for t in c.execute("SELECT id, nom FROM techniques")}
        fiche = dict(o, code=code, largeur_cm=larg, hauteur_cm=haut,
                     techniques_noms=[noms[t] for t in o["techniques"] if t in noms])
    # le verso se range dans le dossier de son recto
    dossier = f"{_archive(recto).relative_to(config.ARCHIVE_DIR).as_posix()}/{VERSO}" if recto else rangement.dossier_relatif(fiche)
    lib = rangement.libelle(fiche)
    final = config.ARCHIVE_DIR / dossier
    if final.exists():
        raise HTTPException(409, "Un dossier porte déjà ce nom dans les archives")
    # tout est écrit dans un dossier caché, renommé à la fin : un échec ne laisse rien de bancal
    arch = final.parent / f".en-cours-{final.name}"
    shutil.rmtree(arch, ignore_errors=True)
    arch.mkdir(parents=True)
    try:
        _ecrire_archive(arch, lib, code, fiche, parties, o_brut, oid)
        arch.rename(final)
    except BaseException:
        shutil.rmtree(arch, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(config.DATA_DIR / "tmp" / f"assemblage-{oid}", ignore_errors=True)
    fiche = json.loads((final / rangement.FICHE_JSON).read_text())
    with db.tx() as c:
        c.execute("""UPDATE oeuvres SET code=?, dossier=?, etat='validee', largeur_cm=?, hauteur_cm=?,
                     validee_le=datetime('now','localtime') WHERE id=?""",
                  (code, dossier, fiche["largeur_cm"], fiche["hauteur_cm"], oid))
        res = _oeuvre(c, oid)
    shutil.move(str(config.WORK_DIR / f"oeuvre-{oid}"), str(config.TRASH_DIR / f"oeuvre-{oid}-brut"))
    return res


def _ecrire_archive(arch: Path, lib: str, code: str, fiche: dict, parties, o_brut, oid: int,
                    copier_origines: bool = True) -> None:
    """Remplit le dossier d'une œuvre : scans d'origine intacts, parties recadrées, œuvre entière,
    versions web et fiches. Une seule image en pleine définition en mémoire à la fois."""
    d = metadonnees.description(fiche)
    _etape(oid, "Copie des scans d'origine" if copier_origines else "Calcul des raccords")
    for p in (parties if copier_origines else []):   # copies exactes des fichiers du scanner : ni recadrage, ni recompression
        src = Path(p["fichier"])
        n = f" {p['numero']}" if len(parties) > 1 else ""
        dest = arch / rangement.ORIGINES / f"{lib} - scan d'origine{n}{src.suffix.lower()}"
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(src, dest)
    original = rangement.original(arch, lib)
    detoure = rangement.detoure(arch, lib)
    if len(parties) == 1:
        p = parties[0]
        cad, manuel = _cadrage_choisi(p)
        _etape(oid, "Détourage")
        taille = fusion.detourer(Path(p["fichier"]), cad, manuel, detoure, p["dpi"])
        if taille:
            d = _finir_detoure(fiche, code, detoure, taille, p["dpi"])
        else:      # capot blanc, ou bord de la feuille pas sûr : cadrage rectangulaire
            img = imaging.recadrer(Path(p["fichier"]), cad)
            imaging.enregistrer(img, p["dpi"], original, config.WEB_DIR, code,
                                exif=metadonnees.exif(d, p["dpi"]), xmp=metadonnees.xmp(d, p["dpi"]))
            del img
    else:
        asm = json.loads(o_brut["assemblage"]) if o_brut["assemblage"] else None
        if not asm or asm.get("version") != VERSION_ASSEMBLAGE:   # absent, ou d'une ancienne version
            _etape(oid, "Calcul des raccords")
            asm = _calculer_assemblage(oid, parties)
        dpi = parties[0]["dpi"]

        def partie_seule(i: int, brut: Path) -> None:
            """Versions web d'une page seule, sur fond blanc."""
            p = parties[i]
            partie = f"partie {p['numero']} sur {len(parties)}"
            base = f"{code}-p{p['numero']}"
            meta = metadonnees.exif(d, p["dpi"], partie), metadonnees.xmp(d, p["dpi"], partie)
            petit = fusion.reduire_partie(brut, 1600)
            imaging.versions_web(petit, config.WEB_DIR, base, (800, imaging.VIGNETTE_PX), *meta)

        js = [assemblage._a_l_echelle(assemblage.Jointure(**j), asm["echelle"]) for j in asm["jointures"]]
        tmp = config.DATA_DIR / "tmp" / f"assemblage-{oid}"
        shutil.rmtree(tmp, ignore_errors=True)
        tranches, boite, bilan = fusion.fusionner(
            [Path(p["fichier"]) for p in parties], asm["cadres"], asm["angles"], js, o_brut["sens"], tmp,
            lambda texte: _etape(oid, texte), partie_seule)
        log.info("Œuvre %s, raccords : %s", oid, bilan)
        _etape(oid, "Assemblage en pleine définition")
        taille = fusion.ecrire(tranches, boite, o_brut["sens"], detoure, dpi)
        _etape(oid, "Versions web")
        petit = fusion.reduite_tranches(tranches, boite, o_brut["sens"], 4000)
        shutil.rmtree(tmp, ignore_errors=True)
        d = _finir_detoure(fiche, code, detoure, taille, dpi, petit)
        del petit
        fiche["raccords"] = bilan
    if not fiche.get("validee_le"):
        fiche["validee_le"] = datetime.now().strftime("%Y-%m-%d")
    _ecrire_fiches(arch, fiche, d)


def _finir_detoure(fiche: dict, code: str, detoure: Path, taille, dpi: int, petit=None) -> dict:
    """Dimensions mesurées sur l'image détourée, métadonnées et versions web."""
    fiche.update(largeur_cm=round(taille[0] / dpi * 2.54, 1), hauteur_cm=round(taille[1] / dpi * 2.54, 1))
    d = metadonnees.description(fiche)
    metadonnees.reecrire_png(detoure, metadonnees.exif(d, dpi).tobytes(), metadonnees.xmp(d, dpi),
                             imaging._SRGB, dpi)
    imaging.versions_web(petit if petit is not None else fusion.reduite(detoure, 4000), config.WEB_DIR, code,
                         exif=metadonnees.exif(d, dpi), xmp=metadonnees.xmp(d, dpi))
    return d


def _origines(arch: Path, parties) -> list[Path]:
    """Scans d'origine d'un leporello validé, dans l'ordre des parties."""
    dossier = arch / rangement.ORIGINES
    out = []
    for p in parties:
        trouves = sorted(dossier.glob(f"* - scan d'origine {p['numero']}.*"))
        if len(trouves) != 1:
            raise HTTPException(409, f"Scan d'origine {p['numero']} introuvable dans les archives")
        out.append(trouves[0])
    return out


@app.post("/api/oeuvres/{oid}/refaire-fusion")
def refaire_fusion(oid: int):
    """Refait la fusion d'un leporello déjà validé, à partir de ses scans d'origine, avec le
    calcul actuel. La fusion précédente est gardée dans un sous-dossier ; code et fiche ne changent pas."""
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] != "validee":
            raise HTTPException(409, "Seule une œuvre enregistrée peut être refusionnée")
        # permise même si l'œuvre est sur le site : la fiche ne change pas, et le site reprend
        # tout seul la nouvelle image à sa relève suivante (« source » de /site/oeuvres)
        parties = c.execute("SELECT * FROM parties WHERE oeuvre_id=? AND etat='pret' ORDER BY numero",
                            (oid,)).fetchall()
    if len(parties) < 2:
        raise HTTPException(409, "Cette œuvre n'est faite que d'un scan")
    if oid in _corrections:
        raise HTTPException(409, "La fiche de cette œuvre est en train d'être modifiée, patiente un peu")
    _origines(_archive(o), parties)   # vérifie avant de lancer
    suivi = _enregistrements.get(oid)
    if suivi and suivi["etat"] == "en_cours":
        return lire(oid)
    if not _verrou_validation.acquire(blocking=False):
        raise HTTPException(409, "Une autre œuvre est en train d'être enregistrée, patiente un peu")
    _enregistrements[oid] = {"etat": "en_cours", "etape": "Préparation", "debut": time.time()}

    def travail():
        try:
            _refaire_fusion(oid)
            _enregistrements.pop(oid, None)
        except HTTPException as e:
            _enregistrements[oid] = {"etat": "erreur", "message": e.detail}
        except Exception as e:   # noqa: BLE001
            log.exception("Nouvelle fusion de l'œuvre %s impossible", oid)
            _enregistrements[oid] = {"etat": "erreur", "message": f"La fusion a échoué ({e})"}
        finally:
            _verrou_validation.release()
            _rendre_memoire()

    threading.Thread(target=travail, name=f"refusion-{oid}", daemon=True).start()
    return lire(oid)


def _vider_fusions_precedentes() -> None:
    """Anciennes fusions gardées dans les dossiers (« Fusion précédente du … ») : à la corbeille du Pi."""
    for d in config.ARCHIVE_DIR.glob("*/*/Fusion précédente du *"):
        if d.is_dir():
            dest = config.TRASH_DIR / f"{d.parent.name} - {d.name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(d), str(dest))
            log.info("Ancienne fusion mise à la corbeille : %s", d)


def _refaire_fusion(oid: int) -> None:
    with db.tx() as c:
        o = _oeuvre(c, oid)
        parties = [dict(p) for p in c.execute(
            "SELECT * FROM parties WHERE oeuvre_id=? AND etat='pret' ORDER BY numero", (oid,))]
        sens = c.execute("SELECT sens FROM oeuvres WHERE id=?", (oid,)).fetchone()["sens"]
    final = _archive(o)
    fiche = json.loads((final / rangement.FICHE_JSON).read_text())
    fiche.pop("metadonnees", None)
    lib = rangement.libelle(fiche)
    for p, f in zip(parties, _origines(final, parties)):
        p["fichier"] = str(f)
    neuf = final.parent / f".refonte-{final.name}"
    shutil.rmtree(neuf, ignore_errors=True)
    neuf.mkdir(parents=True)
    try:
        _ecrire_archive(neuf, lib, o["code"], fiche, parties, {"sens": sens, "assemblage": None}, oid,
                        copier_origines=False)
        # la nouvelle prend la place de l'ancienne, qui part dans la corbeille du Pi (hors des archives) ;
        # les scans d'origine ne bougent jamais
        _etape(oid, "Rangement")
        ancien = config.TRASH_DIR / f"oeuvre-{oid}-{o['code']}-fusion-du-{datetime.now():%Y-%m-%d-%Hh%M%S}"
        ancien.mkdir(parents=True)
        for e in list(final.iterdir()):
            if e.name == rangement.ORIGINES:
                continue
            if e.name == rangement.FICHE_JSON:
                shutil.copy2(e, ancien / e.name)
                continue
            shutil.move(str(e), str(ancien / e.name))
        for e in list(neuf.iterdir()):
            cible = final / e.name
            if cible.exists():
                shutil.rmtree(cible) if cible.is_dir() else cible.unlink()
            shutil.move(str(e), str(cible))
    finally:
        shutil.rmtree(neuf, ignore_errors=True)
        shutil.rmtree(config.DATA_DIR / "tmp" / f"assemblage-{oid}", ignore_errors=True)
    fiche = json.loads((final / rangement.FICHE_JSON).read_text())
    with db.tx() as c:
        c.execute("UPDATE oeuvres SET largeur_cm=?, hauteur_cm=? WHERE id=?",
                  (fiche["largeur_cm"], fiche["hauteur_cm"], oid))


@app.post("/api/oeuvres/{oid}/corbeille")
def mettre_a_la_corbeille(oid: int):
    """Œuvre enregistrée en double (ou ratée) : son dossier et ses versions web partent dans la corbeille
    du Pi (récupérables à la main). Son code n'est jamais redonné à une autre œuvre."""
    _pas_pendant_enregistrement(oid)
    with _verrou_fiche:
        if oid in _corrections:
            raise HTTPException(409, "La fiche de cette œuvre est en train d'être modifiée, patiente un peu")
        with db.tx() as c:
            o = _oeuvre(c, oid)
            if o["etat"] != "validee":
                raise HTTPException(409, "Seule une œuvre enregistrée peut aller à la corbeille")
            _verifier_pas_publiee(o)
            if o.get("verso_de"):    # le verso suit son recto : sur le site, il se retire là-bas
                _verifier_pas_publiee(_oeuvre(c, o["verso_de"]))
            verso = _verso_de(c, oid)
            if verso and (verso["id"] in _corrections or
                          (_enregistrements.get(verso["id"]) or {}).get("etat") == "en_cours"):
                raise HTTPException(409, "Le verso de cette œuvre est en train d'être enregistré, patiente un peu")
            dest = config.TRASH_DIR / f"oeuvre-{oid}-{o['code']}-{int(time.time())}"
            dest.mkdir(parents=True)
            arch = _archive(o)
            if arch.exists():
                shutil.move(str(arch), str(dest / arch.name))
            (dest / "web").mkdir()
            for v in config.WEB_DIR.glob(f"{o['code']}-*"):
                shutil.move(str(v), str(dest / "web" / v.name))
            c.execute("UPDATE oeuvres SET etat='corbeille' WHERE id=?", (oid,))
            c.execute("INSERT OR IGNORE INTO codes_retires (code) VALUES (?)", (o["code"],))
            if verso:   # son dossier est parti avec celui du recto ; ses versions web le suivent
                for v in config.WEB_DIR.glob(f"{verso['code']}-*") if verso["code"] else []:
                    shutil.move(str(v), str(dest / "web" / v.name))
                c.execute("UPDATE oeuvres SET etat=CASE WHEN etat='validee' THEN 'corbeille' ELSE 'annulee' END WHERE id=?",
                          (verso["id"],))
                if verso["code"]:
                    c.execute("INSERT OR IGNORE INTO codes_retires (code) VALUES (?)", (verso["code"],))
    return {"ok": True, "corbeille": dest.name}


@app.post("/api/oeuvres/{oid}/annuler")
def annuler(oid: int):
    _pas_pendant_enregistrement(oid)
    with db.tx() as c:
        _oeuvre(c, oid)
        c.execute("UPDATE oeuvres SET etat='annulee' WHERE id=? AND etat!='validee'", (oid,))
    src = config.WORK_DIR / f"oeuvre-{oid}"
    if src.exists():
        shutil.move(str(src), str(config.TRASH_DIR / f"oeuvre-{oid}-annulee-{int(time.time())}"))
    return {"ok": True}


@app.get("/api/catalogue")
def catalogue(limite: int = 60, q: str = ""):
    """Œuvres enregistrées, les plus récentes d'abord. `q` cherche dans le code, le titre et la série."""
    import unicodedata
    plat = lambda t: unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    mots = [plat(m) for m in q.split()]
    with db.tx() as c:
        noms = {t["id"]: t["nom"] for t in c.execute("SELECT id, nom FROM techniques")}
        rows = c.execute("""SELECT oeuvres.*, series.nom AS serie FROM oeuvres
                             LEFT JOIN series ON series.id = oeuvres.serie_id
                             WHERE etat='validee' AND verso_de IS NULL
                             ORDER BY validee_le DESC, oeuvres.id DESC""").fetchall()
        out = []
        for r in rows:
            d = dict(r, techniques=json.loads(r["techniques"]))
            d["techniques_noms"] = [noms[t] for t in d["techniques"] if t in noms]
            if mots:   # recherche sans accents ni majuscules, dans tous les champs utiles
                texte = plat(" ".join(map(str, [d["code"], d["titre"], d["serie"], d["annee"], *d["techniques_noms"]])))
                if not all(m in texte for m in mots):
                    continue
            if len(out) >= limite:
                break
            out.append(_entree_catalogue(c, d))
        return out


def _entree_catalogue(c, d: dict) -> dict:
    d["nb_parties"] = c.execute("SELECT COUNT(*) FROM parties WHERE oeuvre_id=? AND etat='pret'",
                                (d["id"],)).fetchone()[0]
    if not d.get("dossier") and (config.ARCHIVE_DIR / d["code"]).is_dir():   # toutes premières archives
        d["dossier"] = d["code"]
    d["vignette"] = _url(config.WEB_DIR / f"{d['code']}-{imaging.VIGNETTE_PX}.webp")
    d["image"] = _url(config.WEB_DIR / f"{d['code']}-2000.webp")
    d.pop("assemblage", None)
    if d.get("verso_de"):       # un verso s'ouvre aussi seul : son recto
        r = c.execute("SELECT id, code, titre FROM oeuvres WHERE id=?", (d["verso_de"],)).fetchone()
        d["recto"] = dict(r) if r else None
    else:                       # recto : son verso, enregistré ou en cours
        v = _verso_de(c, d["id"])
        d["verso"] = None
        if v:
            d["verso"] = {"id": v["id"], "code": v["code"], "etat": v["etat"], "annee": v["annee"],
                          "mois": v["mois"], "vers": bool(v["vers"])}
            if v["etat"] == "validee":
                d["verso"]["image"] = _url(config.WEB_DIR / f"{v['code']}-2000.webp")
                d["verso"]["vignette"] = _url(config.WEB_DIR / f"{v['code']}-{imaging.VIGNETTE_PX}.webp")
    return d


@app.get("/api/catalogue/{oid}")
def entree_catalogue(oid: int):
    """Une œuvre enregistrée, comme dans le catalogue (pour ouvrir son adresse directement)."""
    with db.tx() as c:
        noms = {t["id"]: t["nom"] for t in c.execute("SELECT id, nom FROM techniques")}
        r = c.execute("""SELECT oeuvres.*, series.nom AS serie FROM oeuvres
                         LEFT JOIN series ON series.id = oeuvres.serie_id
                         WHERE etat='validee' AND oeuvres.id=?""", (oid,)).fetchone()
        if not r:
            raise HTTPException(404, "Cette œuvre n'existe plus")
        d = dict(r, techniques=json.loads(r["techniques"]))
        d["techniques_noms"] = [noms[t] for t in d["techniques"] if t in noms]
        return _entree_catalogue(c, d)


def _dpi(image: Path) -> int:
    from PIL import Image
    with Image.open(image) as im:
        return int(round(im.info.get("dpi", (config.SCAN_DPI,))[0]))


class Correction(BaseModel):
    titre: Optional[str] = Field(default=None, max_length=200)
    serie_id: Optional[int] = None
    annee: Optional[int] = Field(default=None, ge=1940, le=2100)
    mois: Optional[int] = Field(default=None, ge=1, le=12)
    vers: bool = False
    techniques: list[int] = []
    lieu: Optional[str] = Field(default=None, max_length=200)          # None : inchangé
    largeur_cm: Optional[float] = Field(default=None, gt=0, le=10000)   # None : inchangé (mesuré au scan)
    hauteur_cm: Optional[float] = Field(default=None, gt=0, le=10000)


@app.put("/api/oeuvres/{oid}/fiche")
def corriger(oid: int, f: Correction):
    """Corrige la fiche d'une œuvre enregistrée : métadonnées de tous ses fichiers réécrites, dossier
    et fichiers renommés si le titre, la date ou la série changent (et le Drive suit).
    Le code ne change pas : c'est l'identifiant de l'œuvre, sauf un code provisoire sans année
    (« XX »), remplacé une fois par un vrai code quand l'année est saisie.
    Une œuvre publiée sur le site ne se corrige plus ici : c'est le site qui renvoie sa fiche."""
    with db.tx() as c:
        _verifier_pas_publiee(_oeuvre(c, oid))
    return corriger_fiche(oid, f)


def corriger_fiche(oid: int, f: Correction) -> dict:
    """Correction d'une fiche, depuis l'appli ou envoyée par le site (app/site.py)."""
    with _verrou_fiche:      # une correction à la fois
        if (_enregistrements.get(oid) or {}).get("etat") == "en_cours":
            raise HTTPException(409, "La fusion de cette œuvre est en cours : attends qu'elle soit finie")
        _corrections.add(oid)
        try:
            return _corriger(oid, f)
        finally:
            _corrections.discard(oid)


_verrou_fiche = threading.Lock()
_corrections: set[int] = set()      # œuvres dont les fichiers sont en train d'être renommés


def _corriger(oid: int, f: Correction) -> dict:
    with db.tx() as c:
        o = _oeuvre(c, oid)
        if o["etat"] != "validee":
            raise HTTPException(409, "Cette œuvre n'est pas encore enregistrée")
        ancien_arch = _archive(o)
        ancien_code = o["code"]
        c.execute("""UPDATE oeuvres SET titre=?, serie_id=?, annee=?, mois=?, vers=?, techniques=? WHERE id=?""",
                  ((f.titre or "").strip() or None, f.serie_id, f.annee, f.mois, int(f.vers),
                   json.dumps(f.techniques), oid))
        if f.lieu is not None:
            c.execute("UPDATE oeuvres SET lieu=? WHERE id=?", (_lieu(c, f.lieu), oid))
        for k in ("largeur_cm", "hauteur_cm"):
            if getattr(f, k) is not None:
                c.execute(f"UPDATE oeuvres SET {k}=? WHERE id=?", (round(getattr(f, k), 1), oid))
        c.execute("UPDATE oeuvres SET modifiee_le=datetime('now','localtime') WHERE id=?", (oid,))
        o = _oeuvre(c, oid)
        recto = _row(c.execute("SELECT * FROM oeuvres WHERE id=?", (o["verso_de"],)).fetchone()) if o.get("verso_de") else None
        # code provisoire (année inconnue, « XX ») : il devient définitif dès que l'année est connue ;
        # celui d'un verso suit le code de son recto
        nouveau_code = None
        if recto:
            if not ancien_code.startswith(recto["code"] + "V"):
                nouveau_code = _code_verso(c, recto["code"], oid)
        elif "-XX-" in f"-{ancien_code}-" and o["annee"]:
            nouveau_code = _nouveau_code(c, o)
        if nouveau_code:
            o["code"] = nouveau_code
            c.execute("UPDATE oeuvres SET code=? WHERE id=?", (o["code"], oid))
            c.execute("INSERT OR IGNORE INTO codes_retires (code) VALUES (?)", (ancien_code,))
            for v in config.WEB_DIR.glob(f"{ancien_code}-*.webp"):
                v.rename(v.with_name(o["code"] + v.name[len(ancien_code):]))
        noms = {t["id"]: t["nom"] for t in c.execute("SELECT id, nom FROM techniques")}
        fiche = dict(o, serie=o.get("serie"), techniques_noms=[noms[t] for t in o["techniques"] if t in noms])
        dossier, lib = rangement.dossier_relatif(fiche), rangement.libelle(fiche)
        if recto:        # le verso reste dans le dossier de son recto, sous le même nom
            dossier = f"{_archive(recto).relative_to(config.ARCHIVE_DIR).as_posix()}/{VERSO}"
        arch = config.ARCHIVE_DIR / dossier
        if arch == ancien_arch and recto and arch.exists():   # dossier fixe : seuls les fichiers changent de nom
            ancien_orig = rangement.trouver_detoure(arch) or rangement.trouver_original(arch)
            if ancien_orig:
                rangement.renommer(arch, ancien_orig.stem, lib)
        if arch != ancien_arch:
            if arch.exists():
                raise HTTPException(409, "Une autre œuvre porte déjà ce nom dans les archives")
            if ancien_arch.exists():
                rangement.moderniser(ancien_arch, ancien_code)
                ancien_orig = rangement.trouver_detoure(ancien_arch) or rangement.trouver_original(ancien_arch)
                if ancien_orig:
                    rangement.renommer(ancien_arch, ancien_orig.stem, lib)
                arch.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(ancien_arch), str(arch))
                if ancien_arch.parent != config.ARCHIVE_DIR and not any(ancien_arch.parent.iterdir()):
                    ancien_arch.parent.rmdir()
                # même déplacement à refaire sur le Drive (voir deploy/envoi-drive.sh)
                with open(config.DATA_DIR / "drive-deplacements.tsv", "a", encoding="utf-8") as fd:
                    fd.write(f"{ancien_arch.relative_to(config.ARCHIVE_DIR).as_posix()}\t{dossier}\n")
        c.execute("UPDATE oeuvres SET dossier=? WHERE id=?", (dossier, oid))
        o["dossier"] = fiche["dossier"] = dossier
    # image jamais retouchée ni recompressée : seules les métadonnées changent, dans chaque fichier
    d = metadonnees.description(fiche)
    n = len([p for p in o["parties"] if p["etat"] == "pret"])
    web = [f for f in config.WEB_DIR.glob(f"{o['code']}-*.webp") if not f.name.endswith(".tmp.webp")]
    for f in [*arch.glob("*.png"), *arch.glob("*.jpg"), *rangement.trouver_parties(arch).values(),
              *web]:
        num = rangement.numero_partie(f)
        partie = f"partie {num} sur {n}" if num else ""
        dpi = _dpi(f) if f.suffix != ".webp" else o["parties"][0]["dpi"] if o["parties"] else None
        metadonnees.reecrire(f, metadonnees.exif(d, dpi, partie).tobytes(), metadonnees.xmp(d, dpi, partie))
    ancienne = {}
    if (arch / rangement.FICHE_JSON).exists():
        ancienne = json.loads((arch / rangement.FICHE_JSON).read_text())
    nouvelle = dict(ancienne, **fiche)
    if o["code"] != ancien_code:
        nouvelle["codes_precedents"] = ancienne.get("codes_precedents", []) + [ancien_code]
    _ecrire_fiches(arch, nouvelle, d)
    _suivre_verso(oid, o)
    return o


def _suivre_verso(oid: int, recto: dict) -> None:
    """Le verso enregistré d'une œuvre corrigée prend son titre, sa série, ses techniques et son lieu
    (sa date reste la sienne) ; son dossier, dans celui du recto, a pu bouger avec lui."""
    with db.tx() as c:
        v = _verso_de(c, oid)
        if not v or v["etat"] != "validee":
            return
        c.execute("UPDATE oeuvres SET dossier=? WHERE id=?",
                  (f"{_archive(recto).relative_to(config.ARCHIVE_DIR).as_posix()}/{VERSO}", v["id"]))
    _corriger(v["id"], Correction(titre=recto.get("titre"), serie_id=recto.get("serie_id"), annee=v["annee"],
                                  mois=v["mois"], vers=bool(v["vers"]), techniques=recto["techniques"],
                                  lieu=recto.get("lieu") or ""))


# ---------- fichiers ----------

@app.get("/api/parties/{pid}/zone")
def zone(pid: int, x0: float, y0: float, x1: float, y1: float, largeur: int = 1200):
    """Zoom de la visionneuse : un morceau du scan recadré, en pleine définition."""
    with db.tx() as c:
        p = c.execute("SELECT * FROM parties WHERE id=?", (pid,)).fetchone()
        if not p:
            raise HTTPException(404)
        o = dict(c.execute("SELECT code, dossier FROM oeuvres WHERE id=?", (p["oeuvre_id"],)).fetchone())
        code = o["code"]
    ctrl = json.loads(p["controles"])
    source = Path(p["fichier"]) if p["fichier"] else None
    cadrage = ctrl.get("_cadrage") or imaging.cadrage_vide()
    if code:  # après validation : le scan d'origine est dans les archives (ou l'original déjà recadré)
        arch = _archive(o)
        source = rangement.trouver_origine(arch, p["numero"])
        if not source:
            source = rangement.trouver_parties(arch).get(p["numero"]) or rangement.trouver_original(arch)
            cadrage = imaging.cadrage_vide()
    if not source or not source.exists():
        raise HTTPException(404)
    if x1 <= x0 or y1 <= y0:
        raise HTTPException(422)
    return Response(imaging.zone(source, cadrage, x0, y0, x1, y1, largeur), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600"})


class Cadrage(BaseModel):
    quarts: int = Field(ge=0, le=3)
    angle: float = Field(ge=-45, le=45)
    boite: list[float] = Field(min_length=4, max_length=4)


@app.put("/api/parties/{pid}/cadrage")
def changer_cadrage(pid: int, cad: Optional[Cadrage] = None, auto: bool = False):
    """« Ajuster le cadrage » : applique le cadrage choisi à la main (ou revient à l'automatique)."""
    with db.tx() as c:
        p = c.execute("SELECT * FROM parties WHERE id=?", (pid,)).fetchone()
        if not p or p["etat"] != "pret":
            raise HTTPException(404, "Scan introuvable")
        o = c.execute("SELECT etat FROM oeuvres WHERE id=?", (p["oeuvre_id"],)).fetchone()
        if o["etat"] not in ("attente", "verification"):
            raise HTTPException(409, "Cette œuvre est déjà enregistrée")
    _pas_pendant_enregistrement(p["oeuvre_id"])
    if auto or cad is None:
        nouveau = None  # redétection
    else:
        b = [min(1.0, max(0.0, v)) for v in cad.boite]
        if b[2] - b[0] < 0.02 or b[3] - b[1] < 0.02:
            raise HTTPException(422, "Cadre trop petit")
        nouveau = {"quarts": cad.quarts, "angle": round(cad.angle, 2), "boite": b}
    _traiter_fichier(p["oeuvre_id"], pid, Path(p["fichier"]), p["dpi"] or config.SCAN_DPI, nouveau)
    _invalider_assemblage(p["oeuvre_id"])
    return lire(p["oeuvre_id"])


# ---------- dossiers des archives, tels qu'on les voit sur le disque ----------

def _dans_archives(chemin: str) -> Path:
    racine = config.ARCHIVE_DIR.resolve()
    if any(m.startswith(".") for m in Path(chemin).parts):      # dossiers cachés (.en-cours-…) et « .. »
        raise HTTPException(404)
    p = (racine / chemin).resolve()
    if p != racine and racine not in p.parents:
        raise HTTPException(404)
    return p


def _ordre_naturel(nom: str):
    """« partie 2 » avant « partie 10 »."""
    import re
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", nom)]


def _media_url(p: Path) -> str:
    from urllib.parse import quote
    return "/media/" + quote(p.resolve().relative_to(config.DATA_DIR.resolve()).as_posix())


IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"}
VIGNETTE_MAX_OCTETS = 60 * 1024 * 1024     # au-delà, pas de vignette calculée
_verrou_vignettes = threading.Lock()       # une vignette à la fois : le Pi n'a que 1 Go


@app.get("/api/dossiers")
def dossiers(chemin: str = ""):
    """Contenu d'un dossier des archives : séries, œuvres, puis fichiers (fichiers cachés exclus)."""
    from urllib.parse import quote
    p = _dans_archives(chemin)
    if not p.is_dir():
        raise HTTPException(404, "Dossier introuvable")
    racine = config.ARCHIVE_DIR.resolve()
    rel = "" if p == racine else p.relative_to(racine).as_posix()
    parents, acc = [{"nom": "Archives", "chemin": ""}], ""
    for morceau in (rel.split("/") if rel else []):
        acc = f"{acc}/{morceau}" if acc else morceau
        parents.append({"nom": morceau, "chemin": acc})
    with db.tx() as c:
        par_dossier = {(r["dossier"] or r["code"]): dict(r) for r in c.execute(
            "SELECT id, code, dossier FROM oeuvres WHERE etat='validee' AND code IS NOT NULL")}
    res = {"chemin": rel, "parents": parents, "dossiers": [], "fichiers": [], "oeuvre": par_dossier.get(rel)}
    if res["oeuvre"]:   # version web rapide à charger, en tête du dossier de l'œuvre
        code = res["oeuvre"]["code"]
        res["oeuvre"]["image"] = _url(config.WEB_DIR / f"{code}-2000.webp")
        res["oeuvre"]["vignette"] = _url(config.WEB_DIR / f"{code}-{imaging.VIGNETTE_PX}.webp")
    for e in sorted(p.iterdir(), key=lambda x: _ordre_naturel(x.name)):
        if e.name.startswith("."):
            continue
        r = e.relative_to(racine).as_posix()
        if e.is_dir():
            o = par_dossier.get(r)
            vign = config.WEB_DIR / f"{o['code']}-{imaging.VIGNETTE_PX}.webp" if o else None
            res["dossiers"].append({
                "nom": e.name, "chemin": r, "elements": sum(1 for x in e.iterdir() if not x.name.startswith(".")),
                "vignette": _url(vign) if vign and vign.exists() else None, "oeuvre": bool(o)})
        else:
            taille = e.stat().st_size
            ext = e.suffix.lower()
            vign = None
            if ext == ".webp":
                vign = _media_url(e)
            elif ext in (".jpg", ".jpeg") and taille <= VIGNETTE_MAX_OCTETS:   # JPEG : décodé en réduit
                vign = f"/api/dossiers/vignette?chemin={quote(r)}&v={int(e.stat().st_mtime)}"
            res["fichiers"].append({"nom": e.name, "chemin": r, "taille": taille, "url": _media_url(e),
                                    "image": ext in IMAGES, "vignette": vign,
                                    "telecharger": taille > 20 * 1024 * 1024 or ext not in (".webp", ".txt")})
    return res


@app.get("/api/dossiers/vignette")
def vignette_dossier(chemin: str):
    """Petite vignette d'une image des archives, calculée une fois puis gardée."""
    import hashlib
    p = _dans_archives(chemin)
    if not p.is_file() or p.suffix.lower() not in (".jpg", ".jpeg") or p.stat().st_size > VIGNETTE_MAX_OCTETS:
        raise HTTPException(404)
    cle = hashlib.sha1(f"{p}|{p.stat().st_mtime}".encode()).hexdigest()
    dest = config.WORK_DIR / "vignettes" / f"{cle}.webp"
    with _verrou_vignettes:
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            img = imaging._ouvrir(p, cote_min=imaging.VIGNETTE_PX)   # JPEG décodé directement en réduit
            img.thumbnail((imaging.VIGNETTE_PX, imaging.VIGNETTE_PX))
            t = dest.with_suffix(".tmp.webp")
            img.convert("RGB").save(t, "WEBP", quality=75)
            t.replace(dest)
    return FileResponse(dest, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/media/{chemin:path}")
def media(chemin: str):
    p = (config.DATA_DIR / chemin).resolve()
    if config.DATA_DIR.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "private, max-age=3600"})


@app.get("/")
@app.get("/oeuvres")
@app.get("/oeuvres/{reste:path}")
@app.get("/dossiers")
@app.get("/dossiers/{reste:path}")
@app.get("/nouvelle")
def accueil(reste: str = ""):
    """Chaque écran a son adresse ; l'interface lit l'adresse et ouvre le bon écran."""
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


from . import site as _site   # noqa: E402 — la porte du site importe des fonctions définies plus haut
app.include_router(_site.router)

app.mount("/static", _StaticSansCache(directory=STATIC), name="static")
