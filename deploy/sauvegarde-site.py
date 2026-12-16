#!/usr/bin/env python3
"""Sauvegarde de nuit du site (cecilerollandhaas.com) sur le Pi : la base (fiches, contacts, ventes,
expos, réglages) et chaque fichier de R2, vérifiés par leur empreinte SHA-256.

Incrémental : les fichiers sont rangés par empreinte dans fichiers/ et ne sont téléchargés qu'une fois ;
la base est copiée en entier chaque nuit dans bases/ (30 dernières nuits + la première de chaque mois).
Le dossier n'est pas partagé en Samba : la base contient des coordonnées et des ventes. La sauvegarde
du Pi (sauvegarde.sh, disque USB et R2) l'emporte ensuite avec le reste.

Réglages dans /etc/sauvegarde-atelier.env :
  SITE_URL=https://cecilerollandhaas.com
  CLE_SAUVEGARDE=...          (même valeur que le secret CLE_SAUVEGARDE du site)
  SAUVEGARDE_SITE=/srv/sauvegarde-site
"""
import hashlib
import json
import os
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

URL = os.environ.get("SITE_URL", "https://cecilerollandhaas.com").rstrip("/")
CLE = os.environ.get("CLE_SAUVEGARDE", "")
DEST = Path(os.environ.get("SAUVEGARDE_SITE", "/srv/sauvegarde-site"))
GARDER_NUITS = 30


def lire(chemin: str):
    req = urllib.request.Request(URL + chemin, headers={"X-Cle-Sauvegarde": CLE, "User-Agent": "station-scan"})
    return urllib.request.urlopen(req, timeout=120)


def fichier(f: dict) -> bool:
    """Télécharge un fichier s'il manque ; True s'il a fallu le télécharger."""
    if not re.fullmatch(r"[a-f0-9]{64}", f["hash"]):
        raise ValueError(f"empreinte invalide : {f['hash']!r}")
    cible = DEST / "fichiers" / f["hash"][:2] / f["hash"]
    if cible.exists() and cible.stat().st_size == f["size"]:
        return False
    cible.parent.mkdir(parents=True, exist_ok=True)
    tmp = cible.with_suffix(".partiel")
    h, n = hashlib.sha256(), 0
    with lire("/api/files/" + f["hash"]) as r, open(tmp, "wb") as out:
        for bloc in iter(lambda: r.read(1 << 20), b""):
            h.update(bloc); n += len(bloc); out.write(bloc)
    if n != f["size"] or h.hexdigest() != f["hash"]:
        tmp.unlink()
        raise ValueError(f"contrôle d'intégrité échoué : {f['name']} ({f['hash'][:12]}…)")
    tmp.replace(cible)
    return True


def menage() -> None:
    bases = sorted((DEST / "bases").glob("crh-*.json"))
    garder = set(bases[-GARDER_NUITS:])
    mois = {}
    for b in bases:   # la première de chaque mois
        mois.setdefault(b.name[4:11], b)
    garder |= set(mois.values())
    for b in bases:
        if b not in garder:
            b.unlink()


def main() -> int:
    if not CLE:
        print("CLE_SAUVEGARDE manquante dans /etc/sauvegarde-atelier.env", file=sys.stderr)
        return 1
    DEST.mkdir(parents=True, exist_ok=True, mode=0o700)
    (DEST / "bases").mkdir(exist_ok=True)
    with lire("/api/snapshot") as r:
        brut = r.read()
    base = json.loads(brut)
    nouveaux = erreurs = 0
    for f in base["files"]:
        try:
            nouveaux += fichier(f)
        except Exception as e:   # noqa: BLE001 — on continue, l'erreur fait échouer la nuit
            erreurs += 1
            print(f"Fichier {f.get('name')} : {e}", file=sys.stderr)
    nom = DEST / "bases" / f"crh-{datetime.now():%Y-%m-%d}.json"
    tmp = nom.with_suffix(".partiel")
    tmp.write_bytes(brut); os.chmod(tmp, 0o600); tmp.replace(nom)
    menage()
    print(f"{datetime.now():%Y-%m-%d %H:%M} Sauvegarde du site : {len(base['works'])} fiches, "
          f"{len(base['files'])} fichiers dont {nouveaux} nouveaux, {erreurs} erreur(s).")
    return 1 if erreurs else 0


if __name__ == "__main__":
    sys.exit(main())
