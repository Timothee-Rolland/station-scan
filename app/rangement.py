"""Rangement des œuvres validées, pensé pour être parcouru à la main (Finder, Drive) :

    Oeuvres/
      In comune/
        Recto n°1 - novembre 2023 (A-INC-23-001)/
          Recto n°1 - novembre 2023 (A-INC-23-001).png     ← l'original détouré, fond transparent
          Recto n°1 - novembre 2023 (A-INC-23-001).jpg     ← le même sur fond blanc, plus léger
          Fiche.txt                                          ← lisible d'un double-clic
          Scans d'origine/…                                  ← fichiers du scanner, intacts
          Scans partiels/…  - partie 2.jpg                   ← œuvres en plusieurs scans, recadrées
          Versions web/…  - 2000 px.webp
          .fiche.json                                        ← pour les programmes (caché)

Le nom commence par ce qu'un humain cherche (titre, ou technique si pas de titre, puis date) ;
le code entre parenthèses distingue deux œuvres de même titre et renvoie à l'appli.
Quand la fiche est corrigée, dossier et fichiers sont renommés (voir renommer)."""
from __future__ import annotations

import re
from pathlib import Path

from . import metadonnees

ORIGINES = "Scans d'origine"
PARTIES = "Scans partiels"
WEB = "Versions web"
FICHE_TXT = "Fiche.txt"
FICHE_JSON = ".fiche.json"


def propre(texte: str, n: int = 80) -> str:
    """Nom utilisable comme dossier ou fichier sur le Pi, le Mac, Windows et le Drive."""
    t = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", texte)
    t = re.sub(r"\s+", " ", t).strip(" .")
    return t[:n].rstrip(" .-") or "Sans nom"


def libelle(f: dict) -> str:
    """« Recto n°1 - novembre 2023 (A-INC-23-001) » ; sans titre : « Sans titre - aquarelle - … »."""
    titre = (f.get("titre") or "").strip()
    morceaux = [titre] if titre else ["Sans titre"] + [", ".join(t.lower() for t in f.get("techniques_noms") or [])]
    morceaux.append(metadonnees.date_texte(f))
    return propre(" - ".join(m for m in morceaux if m), 90) + f" ({f['code']})"


def dossier_relatif(f: dict) -> str:
    return f"{propre(f.get('serie') or 'Sans série', 60)}/{libelle(f)}"


def original(arch: Path, lib: str) -> Path:
    return arch / f"{lib}.jpg"


def partie(arch: Path, lib: str, n: int) -> Path:
    return arch / PARTIES / f"{lib} - partie {n}.jpg"


def web(arch: Path, lib: str, taille: int, n: int | None = None) -> Path:
    return arch / WEB / (f"{lib} - partie {n} - {taille} px.webp" if n else f"{lib} - {taille} px.webp")


def detoure(arch: Path, lib: str) -> Path:
    """L'œuvre détourée sur fond transparent, en pleine définition : le fichier maître quand il existe."""
    return arch / f"{lib}.png"


def trouver_original(arch: Path) -> Path | None:
    """Le JPEG de l'œuvre (toujours présent)."""
    return next(iter(sorted(arch.glob("*.jpg"))), None)


def trouver_detoure(arch: Path) -> Path | None:
    return next(iter(sorted(arch.glob("*.png"))), None)


def trouver_parties(arch: Path) -> dict[int, Path]:
    res = {}
    for p in (arch / PARTIES).glob("*.jpg"):
        m = re.search(r" - partie (\d+)$", p.stem)
        if m:
            res[int(m.group(1))] = p
    return res


def fiche_texte(d: dict, f: dict) -> str:
    lignes = [
        d["titre"],
        "",
        f"Artiste : {d['artiste']}",
        f"Série : {d['serie'] or '—'}",
        f"Technique : {', '.join(d['techniques']) or '—'}",
        f"Date : {d['date'] or '—'}",
        f"Dimensions : {d['dimensions'] or '—'}",
        f"Référence : {d['code']}",
    ]
    if f.get("validee_le"):
        lignes.append(f"Numérisée le : {str(f['validee_le'])[:10]}")
    lignes += ["", d["droits"], ""]
    return "\n".join(lignes)


def renommer(arch: Path, ancien: str, nouveau: str) -> None:
    """Renomme les fichiers d'une œuvre quand son libellé change (le dossier est déplacé à part)."""
    if ancien == nouveau:
        return
    for p in list(arch.rglob("*")):
        if p.is_file() and p.name.startswith(ancien):
            p.rename(p.with_name(nouveau + p.name[len(ancien):]))
