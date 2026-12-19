"""Porte du site : ce que l'atelier du site (cecilerollandhaas.com) lit et écrit sur la station.

Le site joint le Pi par un Cloudflare Tunnel (Workers VPC) : seules les adresses /site/… lui sont
ouvertes, et chaque appel porte la clé partagée STATION_CLE_SITE (en-tête X-Cle-Site). Sans clé
réglée, la porte est fermée.

- GET  /site/oeuvres                     œuvres enregistrées, avec leur fiche
- GET  /site/oeuvres/{id}/apercu         version web 2000 px
- GET  /site/oeuvres/{id}/original       PNG détouré pleine définition (JPEG pour les anciennes)
- GET  /site/oeuvres/{id}/images         versions aux tailles du site, avec empreinte SHA-256
- GET  /site/oeuvres/{id}/images/{nom}   l'une d'elles
- PUT  /site/oeuvres/{id}                numéro CRH, publication, et fiche modifiée sur le site
- GET  /site/referentiel                 séries, techniques et lieux
- POST/PUT/DELETE /site/referentiel/{genre}[/{id}]   ajout, renommage, suppression
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import config, db, rangement

log = logging.getLogger("station.site")


def _cle(x_cle_site: str = Header(default="")) -> None:
    attendue = config.CLE_SITE
    if not attendue:
        raise HTTPException(503, "Porte du site fermée (STATION_CLE_SITE non réglée)")
    if not hmac.compare_digest(x_cle_site.encode(), attendue.encode()):
        raise HTTPException(401, "Clé du site invalide")


router = APIRouter(prefix="/site", dependencies=[Depends(_cle)])


# ---------- œuvres ----------

def _fiche(c, r, noms: dict) -> dict:
    t = json.loads(r["techniques"])
    return {
        "id": r["id"], "code": r["code"], "titre": r["titre"], "serie_id": r["serie_id"], "serie": r["serie"],
        "annee": r["annee"], "mois": r["mois"], "vers": bool(r["vers"]),
        "techniques": t, "techniques_noms": [noms[i] for i in t if i in noms], "lieu": r["lieu"],
        "largeur_cm": r["largeur_cm"], "hauteur_cm": r["hauteur_cm"], "format": r["format"],
        "validee_le": r["validee_le"], "modifiee_le": r["modifiee_le"] or r["validee_le"],
        "site_id": r["site_id"], "publiee": bool(r["site_publiee"]),
        "apercu": (config.WEB_DIR / f"{r['code']}-2000.webp").exists(),
        "source": _source(r),
    }


def _source(r) -> Optional[str]:
    """Signature de l'image pleine définition (nom, taille, date) : change quand la fusion est refaite,
    et le site recopie alors les images d'une œuvre déjà importée."""
    try:
        arch = config.ARCHIVE_DIR / (r["dossier"] or r["code"])
        f = rangement.trouver_detoure(arch) or rangement.trouver_original(arch)
        if not f:
            return None
        st = f.stat()
        return f"{f.name}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        return None


def _lire(c, oid: Optional[int] = None) -> list[dict]:
    noms = {t["id"]: t["nom"] for t in c.execute("SELECT id, nom FROM techniques")}
    rows = c.execute("""SELECT oeuvres.*, series.nom AS serie FROM oeuvres
                        LEFT JOIN series ON series.id = oeuvres.serie_id
                        WHERE etat='validee'""" + (" AND oeuvres.id=?" if oid else " AND verso_de IS NULL") +
                     " ORDER BY validee_le, oeuvres.id", (oid,) if oid else ()).fetchall()
    out = []
    for r in rows:
        f = _fiche(c, r, noms)
        if r["verso_de"]:
            f["verso_de"] = r["verso_de"]
        else:
            # œuvre peinte des deux côtés : le verso enregistré, que le site joint à la fiche du recto
            v = c.execute("SELECT * FROM oeuvres WHERE verso_de=? AND etat='validee' ORDER BY id DESC LIMIT 1",
                          (r["id"],)).fetchone()
            f["verso"] = ({"id": v["id"], "code": v["code"], "annee": v["annee"], "mois": v["mois"],
                           "vers": bool(v["vers"]), "source": _source(v)} if v else None)
        out.append(f)
    return out


def _une(oid: int) -> dict:
    with db.tx() as c:
        o = _lire(c, oid)
        if not o:
            raise HTTPException(404, "Œuvre introuvable sur le Pi")
        r = c.execute("SELECT dossier FROM oeuvres WHERE id=?", (oid,)).fetchone()
        return dict(o[0], dossier=r["dossier"])


def _arch(o: dict) -> Path:
    return config.ARCHIVE_DIR / (o.get("dossier") or o["code"])


@router.get("/oeuvres")
def oeuvres():
    with db.tx() as c:
        return _lire(c)


@router.get("/oeuvres/{oid}/apercu")
def apercu(oid: int):
    o = _une(oid)
    f = config.WEB_DIR / f"{o['code']}-2000.webp"
    if not f.exists():
        raise HTTPException(404, "Pas encore de version web")
    return FileResponse(f, media_type="image/webp", headers={"Cache-Control": "no-store"})


def _original(o: dict) -> Path:
    arch = _arch(o)
    f = rangement.trouver_detoure(arch) or rangement.trouver_original(arch)
    if not f:
        raise HTTPException(404, "Original introuvable dans les archives")
    return f


@router.get("/oeuvres/{oid}/original")
def original(oid: int):
    o = _une(oid)
    f = _original(o)
    return FileResponse(f, filename=f.name, headers={"Cache-Control": "no-store",
                                                     "X-Empreinte": _empreinte(f)})


# Empreintes gardées à côté des fichiers du site, pour ne pas relire 500 Mo à chaque appel.
def _empreinte(f: Path) -> str:
    st = f.stat()
    cache = config.WEB_DIR / "site" / "empreintes.json"
    cle = f"{f}|{st.st_size}|{int(st.st_mtime)}"
    with _verrou_images:
        connu = json.loads(cache.read_text()) if cache.exists() else {}
        if cle in connu:
            return connu[cle]
    h = hashlib.sha256()
    with open(f, "rb") as fd:
        for bloc in iter(lambda: fd.read(4 << 20), b""):
            h.update(bloc)
    with _verrou_images:
        connu = json.loads(cache.read_text()) if cache.exists() else {}
        connu = {k: v for k, v in connu.items() if not k.startswith(f"{f}|")}
        connu[cle] = h.hexdigest()
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(connu))
        tmp.replace(cache)
    return connu[cle]


# ---------- versions aux tailles du site ----------
# Mêmes règles que l'import du site (prototype/admin/image-policy.js et cloud-store.js) :
# lecture ≤ 2400 px (panorama : 1200 px de haut, ≤ 16 380 px de large, ≤ 24 Mpx), galerie ≤ 1200 px,
# mobile 800 px de large (sauf panorama), vignette 600 × 450.

def taille_lecture(w: int, h: int) -> tuple[int, int, bool]:
    panorama = w / h >= 3
    if panorama:
        r = min(1, 1200 / h, 16380 / w, (24_000_000 / (w * h)) ** 0.5)
    else:
        r = min(1, 2400 / max(w, h))
    return max(1, round(w * r)), max(1, round(h * r)), panorama


def taille_mobile(gw: int, gh: int) -> Optional[tuple[int, int]]:
    if not gw > 800 or gw / gh >= 3:
        return None
    return 800, max(1, round(gh * 800 / gw))


_verrou_images = threading.Lock()
_verrou_calcul = threading.Lock()   # une préparation à la fois : le Pi n'a qu'1 Go


def _dossier_site(code: str) -> Path:
    return config.WEB_DIR / "site" / code


def preparer(o: dict) -> dict:
    """Crée (une fois) les versions du site à partir de l'original détouré et rend leur description."""
    import pyvips
    src = _original(o)
    dest = _dossier_site(o["code"])
    desc = dest / "images.json"
    st = src.stat()
    cle = f"{src.name}|{st.st_size}|{int(st.st_mtime)}"
    with _verrou_calcul:
        if desc.exists():
            d = json.loads(desc.read_text())
            if d.get("source") == cle and all((dest / i["nom"]).exists() for i in d["images"].values()):
                return d
        dest.mkdir(parents=True, exist_ok=True)
        tete = pyvips.Image.new_from_file(str(src), access="sequential")
        W, H = tete.width, tete.height
        lw, lh, panorama = taille_lecture(W, H)

        def reduite(w: int, h: int):
            return pyvips.Image.thumbnail(str(src), w, height=h, size="force")

        def ecrire(img, nom: str, png: bool = False) -> dict:
            if img.bands in (1, 2):      # gris (avec ou sans transparence) → RVB
                img = img.colourspace("srgb")
            f = dest / nom
            t = f.with_name(f.name + ".tmp")
            if png:
                img.pngsave(str(t), compression=6)
            else:
                img.webpsave(str(t), Q=90, strip=True)
            t.replace(f)
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            return {"nom": nom, "largeur": img.width, "hauteur": img.height, "taille": f.stat().st_size,
                    "empreinte": h, "type": "image/png" if png else "image/webp"}

        lecture = reduite(lw, lh).copy_memory()   # relue pour la galerie et la vignette
        png = lw > 16383 or lh > 16383
        images = {"lecture": ecrire(lecture, "lecture.png" if png else "lecture.webp", png)}
        r = min(1, 1200 / max(lw, lh))
        gw, gh = max(1, round(lw * r)), max(1, round(lh * r))
        galerie = lecture.resize(gw / lw, vscale=gh / lh, kernel="lanczos3")
        images["galerie"] = ecrire(galerie, "galerie.webp")
        m = taille_mobile(gw, gh)
        if m:
            images["mobile"] = ecrire(galerie.resize(m[0] / gw, vscale=m[1] / gh, kernel="lanczos3"),
                                      "mobile.webp")
        # vignette 600 × 450 : panorama → début de la bande, sinon l'œuvre entière centrée
        if panorama:
            cw = min(W, H * 4 / 3)
            ch = cw * 3 / 4
            e = lecture.width / W
            x, y = 0, round((H - ch) / 2 * e)
            v = lecture.crop(x, max(0, y), min(lecture.width, round(cw * e)), min(lecture.height, round(ch * e)))
            v = v.resize(600 / v.width, vscale=450 / v.height, kernel="lanczos3")
        else:
            s = min(600 / lw, 450 / lh)
            v = lecture.resize(s, kernel="lanczos3")
            if not v.hasalpha():
                v = v.bandjoin(255)
            v = v.embed(round((600 - v.width) / 2), round((450 - v.height) / 2), 600, 450,
                        extend="background", background=[0] * v.bands)
        images["vignette"] = ecrire(v, "vignette.webp")
        d = {"source": cle, "largeur": W, "hauteur": H, "images": images,
             "original": {"nom": src.name, "taille": st.st_size}}
        tmp = desc.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        tmp.replace(desc)
        return d


# Préparation en tâche de fond : sur un long leporello elle prend plusieurs minutes (Pi de 1 Go),
# plus que ce qu'une requête du site peut attendre. Le site redemande jusqu'à avoir 200.
ATTENTE = 20.0          # secondes d'attente avant de répondre « en préparation » (202)
_fond: dict = {}        # oid -> "en cours" | ("erreur", texte) | description prête
_verrou_fond = threading.Lock()


def _cle_source(o: dict) -> str:
    st = _original(o).stat()
    return f"{_original(o).name}|{st.st_size}|{int(st.st_mtime)}"


def _tout_preparer(o: dict) -> None:
    try:
        d = preparer(o)
        r = dict(d, original=dict(d["original"], empreinte=_empreinte(_original(o))))
    except Exception as e:      # rendu au site à sa prochaine demande
        log.exception("Préparation des images du site impossible (%s)", o["code"])
        r = ("erreur", str(e) or e.__class__.__name__)
    with _verrou_fond:
        _fond[o["id"]] = r


@router.get("/oeuvres/{oid}/images")
def images(oid: int):
    o = _une(oid)
    cle = _cle_source(o)
    with _verrou_fond:
        r = _fond.get(oid)
        if isinstance(r, dict) and r.get("source") == cle:
            return r
        if isinstance(r, tuple):
            _fond.pop(oid)
            raise HTTPException(500, f"Préparation des images impossible : {r[1]}")
        lancer = r != "en cours"
        if lancer:
            _fond[oid] = "en cours"
    if lancer:
        t = threading.Thread(target=_tout_preparer, args=(o,), daemon=True)
        t.start()
        t.join(ATTENTE)          # œuvre ordinaire : prête tout de suite, réponse directe
    with _verrou_fond:
        r = _fond.get(oid)
    if isinstance(r, dict):
        return r
    if isinstance(r, tuple):
        with _verrou_fond:
            _fond.pop(oid, None)
        raise HTTPException(500, f"Préparation des images impossible : {r[1]}")
    return JSONResponse({"preparation": True}, status_code=202)


@router.get("/oeuvres/{oid}/images/{nom}")
def image(oid: int, nom: str):
    if not re.fullmatch(r"(lecture\.(webp|png)|galerie\.webp|mobile\.webp|vignette\.webp)", nom):
        raise HTTPException(404)
    o = _une(oid)
    f = _dossier_site(o["code"]) / nom
    if not f.exists():
        raise HTTPException(404, "Version absente : demandez d'abord /images")
    return FileResponse(f, headers={"Cache-Control": "no-store"})


class FicheSite(BaseModel):
    titre: Optional[str] = Field(default=None, max_length=200)
    serie_id: Optional[int] = None
    annee: Optional[int] = Field(default=None, ge=1940, le=2100)
    mois: Optional[int] = Field(default=None, ge=1, le=12)
    vers: bool = False
    techniques: list[int] = []
    lieu: Optional[str] = Field(default=None, max_length=200)
    largeur_cm: Optional[float] = Field(default=None, gt=0, le=10000)
    hauteur_cm: Optional[float] = Field(default=None, gt=0, le=10000)


class Suivi(BaseModel):
    site_id: Optional[str] = Field(default=None, pattern=r"^CRH-\d{6,}$")
    publiee: bool = False
    fiche: Optional[FicheSite] = None


@router.put("/oeuvres/{oid}")
def suivre(oid: int, s: Suivi):
    """Le site dit ce qu'est devenue l'œuvre : importée (numéro CRH), publiée ou non, et sa fiche
    telle qu'elle est sur le site, qui fait foi une fois l'œuvre publiée."""
    from . import main
    o = _une(oid)
    with db.tx() as c:
        if s.fiche:
            for t in s.fiche.techniques:
                if not c.execute("SELECT 1 FROM techniques WHERE id=?", (t,)).fetchone():
                    raise HTTPException(422, f"Technique {t} inconnue sur le Pi")
            if s.fiche.serie_id and not c.execute("SELECT 1 FROM series WHERE id=?", (s.fiche.serie_id,)).fetchone():
                raise HTTPException(422, "Série inconnue sur le Pi")
        c.execute("UPDATE oeuvres SET site_id=?, site_publiee=? WHERE id=?", (s.site_id, int(s.publiee), oid))
    if s.fiche:
        f = s.fiche
        avant = (o["titre"], o["serie_id"], o["annee"], o["mois"], o["vers"], o["techniques"], o["lieu"],
                 o["largeur_cm"], o["hauteur_cm"])
        apres = ((f.titre or "").strip() or None, f.serie_id, f.annee, f.mois, f.vers, f.techniques,
                 " ".join((f.lieu or "").split()) or None,
                 f.largeur_cm if f.largeur_cm is not None else o["largeur_cm"],
                 f.hauteur_cm if f.hauteur_cm is not None else o["hauteur_cm"])
        if avant != apres:
            main.corriger_fiche(oid, main.Correction(**dict(f.model_dump(), lieu=f.lieu or "")))
    return _une(oid)


# ---------- séries, techniques, lieux ----------

Genre = Literal["series", "techniques", "lieux"]


@router.get("/referentiel")
def referentiel():
    with db.tx() as c:
        usage = {"series": {}, "techniques": {}, "lieux": {}}
        for r in c.execute("SELECT serie_id, techniques, lieu FROM oeuvres WHERE etat!='annulee'"):
            if r["serie_id"]:
                usage["series"][r["serie_id"]] = usage["series"].get(r["serie_id"], 0) + 1
            for t in json.loads(r["techniques"]):
                usage["techniques"][t] = usage["techniques"].get(t, 0) + 1
            if r["lieu"]:
                k = r["lieu"].lower()
                usage["lieux"][k] = usage["lieux"].get(k, 0) + 1
        return {
            "series": [{"id": r["id"], "nom": r["nom"], "oeuvres": usage["series"].get(r["id"], 0)}
                       for r in c.execute("SELECT id, nom FROM series ORDER BY id")],
            "techniques": [{"id": r["id"], "nom": r["nom"], "lettre": r["lettre"],
                            "oeuvres": usage["techniques"].get(r["id"], 0)}
                           for r in c.execute("SELECT id, nom, lettre FROM techniques ORDER BY id")],
            "lieux": [{"id": r["id"], "nom": r["nom"], "oeuvres": usage["lieux"].get(r["nom"].lower(), 0)}
                      for r in c.execute("SELECT id, nom FROM lieux ORDER BY id")],
        }


class Nom(BaseModel):
    nom: str = Field(min_length=1, max_length=200)


def _propre(nom: str) -> str:
    nom = " ".join(nom.split())
    if not nom:
        raise HTTPException(422, "Nom vide")
    return nom


@router.post("/referentiel/{genre}")
def ajouter(genre: Genre, n: Nom):
    nom = _propre(n.nom)
    with db.tx() as c:
        ex = c.execute(f"SELECT id, nom FROM {genre} WHERE nom=? COLLATE NOCASE", (nom,)).fetchone()
        if ex:
            return dict(ex)
        if genre == "series":
            cur = c.execute("INSERT INTO series (nom, abrev) VALUES (?,?)", (nom, db.abreviation(c, nom)))
        elif genre == "techniques":
            ordre = c.execute("SELECT COALESCE(MAX(ordre),0)+1 FROM techniques").fetchone()[0]
            lettre = next((ch for ch in nom.upper() if ch.isalpha()), "X")
            cur = c.execute("INSERT INTO techniques (nom, lettre, ordre) VALUES (?,?,?)", (nom, lettre, ordre))
        else:
            cur = c.execute("INSERT INTO lieux (nom) VALUES (?)", (nom,))
        return {"id": cur.lastrowid, "nom": nom}


def _touchees(c, genre: str, ident, ancien: str) -> list[int]:
    if genre == "series":
        q = c.execute("SELECT id FROM oeuvres WHERE etat='validee' AND serie_id=?", (ident,))
    elif genre == "techniques":
        q = c.execute("SELECT oeuvres.id FROM oeuvres, json_each(oeuvres.techniques) "
                      "WHERE etat='validee' AND json_each.value=?", (ident,))
    else:
        q = c.execute("SELECT id FROM oeuvres WHERE etat='validee' AND lieu=? COLLATE NOCASE", (ancien,))
    return [r[0] for r in q.fetchall()]


def _reecrire(oids: list[int]) -> None:
    """Après un renommage : dossiers, noms de fichiers, Fiche.txt et métadonnées de chaque œuvre touchée."""
    from . import main
    for oid in oids:
        try:
            with db.tx() as c:
                o = main._oeuvre(c, oid)
            main.corriger_fiche(oid, main.Correction(titre=o["titre"], serie_id=o["serie_id"], annee=o["annee"],
                                                     mois=o["mois"], vers=bool(o["vers"]), techniques=o["techniques"]))
        except Exception as e:   # noqa: BLE001 — on continue avec les autres, l'erreur est notée
            log.error("Réécriture de l'œuvre %s après renommage : %s", oid, e)


@router.put("/referentiel/{genre}/{ident}")
def renommer(genre: Genre, ident: int, n: Nom):
    nom = _propre(n.nom)
    with db.tx() as c:
        r = c.execute(f"SELECT id, nom FROM {genre} WHERE id=?", (ident,)).fetchone()
        if not r:
            raise HTTPException(404, "Introuvable sur le Pi")
        if r["nom"] == nom:
            return dict(r)
        if c.execute(f"SELECT 1 FROM {genre} WHERE nom=? COLLATE NOCASE AND id!=?", (nom, ident)).fetchone():
            raise HTTPException(409, "Ce nom existe déjà sur le Pi")
        oids = _touchees(c, genre, ident, r["nom"])
        c.execute(f"UPDATE {genre} SET nom=? WHERE id=?", (nom, ident))
        if genre == "lieux":
            c.execute("UPDATE oeuvres SET lieu=? WHERE lieu=? COLLATE NOCASE", (nom, r["nom"]))
    if oids:   # les fichiers suivent, en tâche de fond (le site n'attend pas)
        threading.Thread(target=_reecrire, args=(oids,), daemon=True).start()
    return {"id": ident, "nom": nom, "oeuvres": len(oids)}


@router.delete("/referentiel/{genre}/{ident}")
def supprimer(genre: Genre, ident: int):
    with db.tx() as c:
        r = c.execute(f"SELECT id, nom FROM {genre} WHERE id=?", (ident,)).fetchone()
        if not r:
            return {"ok": True}
        if genre == "series":
            pris = c.execute("SELECT 1 FROM oeuvres WHERE serie_id=? AND etat!='annulee'", (ident,)).fetchone()
        elif genre == "techniques":
            pris = c.execute("SELECT 1 FROM oeuvres, json_each(oeuvres.techniques) WHERE etat!='annulee' "
                             "AND json_each.value=?", (ident,)).fetchone()
        else:
            pris = c.execute("SELECT 1 FROM oeuvres WHERE lieu=? COLLATE NOCASE AND etat!='annulee'",
                             (r["nom"],)).fetchone()
        if pris:
            raise HTTPException(409, f"« {r['nom']} » est encore utilisé sur le Pi")
        if genre == "techniques":
            c.execute("UPDATE series SET techniques=(SELECT json_group_array(value) FROM json_each(series.techniques)"
                      " WHERE value!=?)", (ident,))
        c.execute(f"DELETE FROM {genre} WHERE id=?", (ident,))
        return {"ok": True}
