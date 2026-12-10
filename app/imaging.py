"""Traitement d'image : recadrage, mesures, contrôles et déclinaisons.

Tout reste en Pillow pur, pour tourner sur un Pi 4 sans dépendance lourde.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps, ImageStat

Image.MAX_IMAGE_PIXELS = 400_000_000  # A3 à 1200 dpi ≈ 280 Mpx

APERCU_PX = 1600
VIGNETTE_PX = 480
DETAIL_PX = 700
MARGE_BORD_PX = 6


@dataclass
class Analyse:
    boite: tuple[int, int, int, int]
    largeur_px: int
    hauteur_px: int
    largeur_cm: float
    hauteur_cm: float
    controles: dict = field(default_factory=dict)


def _boite_oeuvre(img: Image.Image) -> tuple[int, int, int, int]:
    """Trouve l'œuvre sur le fond clair du capot, sur une version réduite."""
    petit = img.convert("L")
    facteur = max(1, max(petit.size) // 1200)
    petit = petit.reduce(facteur)
    masque = ImageOps.invert(petit).point(lambda v: 255 if v > 28 else 0)
    masque = masque.filter(ImageFilter.MedianFilter(5))
    boite = masque.getbbox()
    if not boite:
        return (0, 0, img.width, img.height)
    x0, y0, x1, y1 = (v * facteur for v in boite)
    return (max(0, x0), max(0, y0), min(img.width, x1), min(img.height, y1))


def analyser(img: Image.Image, dpi: int) -> Analyse:
    boite = _boite_oeuvre(img)
    x0, y0, x1, y1 = boite
    w, h = x1 - x0, y1 - y0
    cm = lambda px: round(px / dpi * 2.54, 1)

    # Lumière : moyenne de l'œuvre recadrée
    zone = img.crop(boite).convert("L").reduce(max(1, max(w, h) // 800))
    moyenne = ImageStat.Stat(zone).mean[0]

    # Netteté : énergie des contours sur un détail central en pleine résolution
    cx, cy = x0 + w // 2, y0 + h // 2
    d = min(DETAIL_PX, w, h) // 2
    centre = img.crop((cx - d, cy - d, cx + d, cy + d)).convert("L")
    contours = ImageStat.Stat(centre.filter(ImageFilter.FIND_EDGES)).var[0]

    touche = (x0 <= MARGE_BORD_PX, y0 <= MARGE_BORD_PX,
              x1 >= img.width - MARGE_BORD_PX, y1 >= img.height - MARGE_BORD_PX)
    controles = {
        "nettete": {"ok": contours > 20, "valeur": round(contours, 1),
                    "texte": "Image nette" if contours > 20 else "Image peut-être floue"},
        "lumiere": {"ok": 45 < moyenne < 235, "valeur": round(moyenne),
                    "texte": "Lumière correcte" if 45 < moyenne < 235
                    else ("Image trop sombre" if moyenne <= 45 else "Image très pâle")},
        "bords": {"ok": sum(touche) < 2, "valeur": sum(touche),
                  "texte": "Rien de coupé" if sum(touche) < 2
                  else "L'œuvre touche les bords : elle est peut-être coupée"},
    }
    return Analyse(boite, w, h, cm(w), cm(h), controles)


def _jpeg(img: Image.Image, chemin: Path, qualite: int = 85) -> None:
    tmp = chemin.with_suffix(chemin.suffix + ".tmp")
    img.convert("RGB").save(tmp, "JPEG", quality=qualite, optimize=True)
    tmp.replace(chemin)  # écriture atomique : jamais de fichier à moitié écrit


def preparer_verification(source: Path, dpi: int, dossier: Path, base: str) -> tuple[Analyse, Path, Path]:
    """Produit l'aperçu et le détail à 100 % affichés sur l'écran de vérification."""
    with Image.open(source) as img:
        img = ImageOps.exif_transpose(img)
        a = analyser(img, dpi)
        recadre = img.crop(a.boite)
        apercu = recadre.copy()
        apercu.thumbnail((APERCU_PX, APERCU_PX))
        p_apercu = dossier / f"{base}-apercu.jpg"
        _jpeg(apercu, p_apercu, 82)
        cx, cy = recadre.width // 2, recadre.height // 2
        d = min(DETAIL_PX, recadre.width, recadre.height) // 2
        p_detail = dossier / f"{base}-detail.jpg"
        _jpeg(recadre.crop((cx - d, cy - d, cx + d, cy + d)), p_detail, 88)
    return a, p_apercu, p_detail


def archiver(source: Path, boite: tuple[int, int, int, int], dpi: int,
             p_original: Path, p_web_dir: Path, base: str, exif=None, xmp: bytes = b"") -> None:
    """À la validation : original recadré en haute qualité + versions web WebP,
    avec les métadonnées de l'œuvre (EXIF + XMP) dans chaque fichier."""
    meta = {}
    if exif is not None:
        meta["exif"] = exif.tobytes()
    if xmp:
        meta["xmp"] = xmp
    with Image.open(source) as img:
        img = ImageOps.exif_transpose(img)
        recadre = img.crop(boite)
        tmp = p_original.with_suffix(".tmp.jpg")
        recadre.convert("RGB").save(tmp, "JPEG", quality=95, dpi=(dpi, dpi), subsampling=0, **meta)
        tmp.replace(p_original)
        for taille in (2000, 800, VIGNETTE_PX):
            v = recadre.copy()
            v.thumbnail((taille, taille))
            dest = p_web_dir / f"{base}-{taille}.webp"
            t = dest.with_suffix(".tmp.webp")
            v.convert("RGB").save(t, "WEBP", quality=82, **meta)
            t.replace(dest)


_cache: dict = {}


def zone(source: Path, boite: tuple[int, int, int, int], fx0: float, fy0: float,
         fx1: float, fy1: float, largeur: int) -> bytes:
    """Morceau de l'œuvre en pleine définition, pour le zoom de la visionneuse.

    fx/fy : fractions (0 à 1) de l'œuvre recadrée ; largeur : taille voulue à l'écran.
    Le dernier original ouvert reste en mémoire pour que les zooms suivants soient rapides.
    """
    import io
    cle = str(source)
    if cle not in _cache:
        _cache.clear()
        with Image.open(source) as img:
            img = ImageOps.exif_transpose(img)
            img.load()
        _cache[cle] = img
    img = _cache[cle]
    x0, y0, x1, y1 = boite
    w, h = x1 - x0, y1 - y0
    fx0, fy0 = max(0.0, fx0), max(0.0, fy0)
    fx1, fy1 = min(1.0, fx1), min(1.0, fy1)
    morceau = img.crop((x0 + int(fx0 * w), y0 + int(fy0 * h), x0 + int(fx1 * w), y0 + int(fy1 * h)))
    largeur = max(50, min(largeur, 3000))
    if morceau.width > largeur:
        morceau = morceau.resize((largeur, max(1, round(morceau.height * largeur / morceau.width))),
                                 Image.Resampling.LANCZOS)
    out = io.BytesIO()
    morceau.convert("RGB").save(out, "JPEG", quality=88)
    return out.getvalue()
