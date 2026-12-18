"""Rangement des œuvres validées, pensé pour être parcouru à la main (Finder, Drive) :

    Oeuvres/
      In comune/
        Recto n°1 - novembre 2023 (A-INC-23-001)/
          Recto n°1 - novembre 2023 (A-INC-23-001).png     ← l'original détouré, fond transparent
          Fiche.txt                                          ← lisible d'un double-clic
          Scans d'origine/…                                  ← fichiers du scanner, intacts
          .fiche.json                                        ← pour les programmes (caché)

Sans détourage possible (capot blanc), l'original est un JPEG recadré au lieu du PNG. Les archives plus
anciennes ont aussi un JPEG de l'œuvre et un dossier « Scans partiels » : ils restent lus et tenus à jour.

Le nom commence par ce qu'un humain cherche (titre, ou technique si pas de titre, puis date) ;
le code entre parenthèses distingue deux œuvres de même titre et renvoie à l'appli.
Quand la fiche est corrigée, dossier et fichiers sont renommés (voir renommer)."""
from __future__ import annotations

import re
import shutil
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


def web(arch: Path, lib: str, taille: int, n: int | None = None) -> Path:
    return arch / WEB / (f"{lib} - partie {n} - {taille} px.webp" if n else f"{lib} - {taille} px.webp")


def detoure(arch: Path, lib: str) -> Path:
    """L'œuvre détourée sur fond transparent, en pleine définition : le fichier maître quand il existe."""
    return arch / f"{lib}.png"


def trouver_original(arch: Path) -> Path | None:
    """Le JPEG de l'œuvre : sans détourage, ou dans une ancienne archive."""
    return next(iter(sorted(arch.glob("*.jpg"))), None)


def trouver_detoure(arch: Path) -> Path | None:
    return next(iter(sorted(arch.glob("*.png"))), None)


def trouver_origine(arch: Path, n: int) -> Path | None:
    """Scan d'origine de la partie `n` (sans numéro quand l'œuvre n'a qu'un scan)."""
    tous = sorted((arch / ORIGINES).glob("* - scan d'origine*"))
    return next((f for f in tous if f.stem.endswith(f" {n}")), None) or (tous[0] if len(tous) == 1 else None)


def trouver_parties(arch: Path) -> dict[int, Path]:
    res = {}
    for p in (arch / PARTIES).glob("*.jpg"):
        m = re.search(r" - partie (\d+)$", p.stem)
        if m:
            res[int(m.group(1))] = p
    return res


def numero_partie(f: Path) -> int | None:
    """Numéro de la page dans un nom de fichier : « … - partie 3 - 800 px » ou, côté appli, « CODE-p3-800 »."""
    m = re.search(r" - partie (\d+)(?: - \d+ px)?$", f.stem) or re.search(r"-p(\d+)-\d+$", f.stem)
    return int(m.group(1)) if m else None


def moderniser(arch: Path, code: str) -> None:
    """Toute première disposition des archives (CODE.jpg, parties/, web/, fiche.json) → l'actuelle."""
    if (arch / "web").is_dir():                      # anciennes versions web : plus gardées dans les archives
        shutil.rmtree(arch / "web")
    for ancien, nouveau, motif, nom in (("parties", PARTIES, r"-p(\d+)\.jpg$", r" - partie \1.jpg"),):
        if not (arch / ancien).is_dir():
            continue
        (arch / nouveau).mkdir(exist_ok=True)
        for f in list((arch / ancien).iterdir()):
            m = re.fullmatch(re.escape(code) + motif, f.name)
            if m and nom:
                f.rename(arch / nouveau / (code + m.expand(nom)))
            elif m:
                f.rename(web(arch, code, int(m.group(2)), int(m.group(1)) if m.group(1) else None))
        if not any((arch / ancien).iterdir()):
            (arch / ancien).rmdir()
    if (arch / "fiche.json").exists() and not (arch / FICHE_JSON).exists():
        (arch / "fiche.json").rename(arch / FICHE_JSON)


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
    if d.get("lieu"):
        lignes.insert(5, f"Lieu : {d['lieu']}")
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
