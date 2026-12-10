"""Les trois façons de faire arriver un scan sur le Pi.

- simulation : fabrique une fausse œuvre, pour tester sans imprimante ;
- escl       : le Pi demande lui-même le scan à l'imprimante (bouton « Scanner » de l'appli) ;
- dossier    : l'imprimante dépose le fichier dans le dossier partagé (bouton « Œuvre »).
"""
from __future__ import annotations

import random
import subprocess
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from . import config

FORMATS_IMAGE = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


class ScanErreur(Exception):
    pass


def peut_piloter() -> bool:
    """Vrai si l'appli peut lancer le scan elle-même (sinon : bouton de l'imprimante)."""
    return config.SCANNER_MODE in ("simulation", "escl")


def scanner(dest: Path) -> Path:
    if config.SCANNER_MODE == "simulation":
        return _simuler(dest)
    if config.SCANNER_MODE == "escl":
        return _escl(dest)
    raise ScanErreur("En mode dossier, le scan se lance depuis l'imprimante.")


def _simuler(dest: Path) -> Path:
    """Une « œuvre » colorée posée dans le coin d'une vitre A3, à 150 dpi pour aller vite."""
    time.sleep(config.SIMULATION_DELAY)
    dpi = 150
    vitre = Image.new("RGB", (int(29.7 / 2.54 * dpi), int(42 / 2.54 * dpi)), (246, 246, 243))
    w = random.randint(int(vitre.width * .45), int(vitre.width * .9))
    h = random.randint(int(vitre.height * .35), int(vitre.height * .85))
    oeuvre = Image.new("RGB", (w, h), tuple(random.randint(150, 235) for _ in range(3)))
    d = ImageDraw.Draw(oeuvre)
    for _ in range(40):
        x, y = random.randint(-50, w), random.randint(-50, h)
        r = random.randint(15, max(20, w // 5))
        d.ellipse((x, y, x + r, y + r), fill=tuple(random.randint(10, 220) for _ in range(3)))
    for _ in range(25):
        d.line([(random.randint(0, w), random.randint(0, h)) for _ in range(3)],
               fill=tuple(random.randint(0, 90) for _ in range(3)), width=random.randint(1, 6))
    oeuvre = oeuvre.filter(ImageFilter.SMOOTH)
    vitre.paste(oeuvre, (40, 40))
    sortie = dest.with_suffix(".jpg")
    vitre.save(sortie, "JPEG", quality=92, dpi=(dpi, dpi))
    return sortie


def _escl(dest: Path) -> Path:
    """scanimage + sane-airscan : à valider sur le vrai WF-7840."""
    sortie = dest.with_suffix(".png")
    cmd = ["scanimage", "--format=png", "--mode", "Color",
           "--resolution", str(config.SCAN_DPI), "-x", "297", "-y", "420",
           "-o", str(sortie)]
    if config.SCANNER_DEVICE:
        cmd[1:1] = ["-d", config.SCANNER_DEVICE]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ScanErreur(f"L'imprimante ne répond pas ({e}).") from e
    if r.returncode != 0 or not sortie.exists():
        raise ScanErreur(r.stderr.strip() or "Le scan a échoué.")
    return sortie


def fichiers_arrives() -> list[Path]:
    """Fichiers complets du dossier d'arrivée (taille stable depuis 2 s)."""
    prets = []
    for p in sorted(config.INBOX_DIR.iterdir(), key=lambda p: p.stat().st_mtime):
        if p.suffix.lower() not in FORMATS_IMAGE or p.name.startswith("."):
            continue
        t1 = p.stat().st_size
        if time.time() - p.stat().st_mtime < 2:
            continue
        if t1 > 0 and t1 == p.stat().st_size:
            prets.append(p)
    return prets


def dpi_du_fichier(p: Path) -> int:
    try:
        with Image.open(p) as img:
            dpi = img.info.get("dpi")
            if dpi and dpi[0] > 1:
                return int(round(dpi[0]))
    except Exception:
        pass
    return config.SCAN_DPI
