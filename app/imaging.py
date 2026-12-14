"""Traitement d'image : détection de l'œuvre, redressement, cadrage, mesures, contrôles, déclinaisons.

Le « cadrage » d'un scan tient en trois valeurs, appliquées dans cet ordre au scan brut :
  - quarts : nombre de quarts de tour dans le sens des aiguilles d'une montre (0 à 3) ;
  - angle  : redressement fin en degrés (positif = sens inverse des aiguilles), avec agrandissement du cadre ;
  - boite  : rectangle gardé, en fractions (0 à 1) de l'image tournée.
Les deux rotations se font en une seule opération (voir `tourner`), exactement comme l'écran
« Ajuster le cadrage » les dessine dans le navigateur.
"""
from __future__ import annotations

import io
import math
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps, ImageStat

Image.MAX_IMAGE_PIXELS = 400_000_000  # A3 à 1200 dpi ≈ 280 Mpx

APERCU_PX = 1600
ENTIER_PX = 1400      # scan entier non recadré, pour l'écran d'ajustement
VIGNETTE_PX = 480
DETAIL_PX = 700
ANALYSE_PX = 900      # taille de travail de la détection
ANGLE_MAX = 20        # au-delà, ce n'est sans doute pas un rectangle penché : on ne redresse pas


@dataclass
class Analyse:
    largeur_px: int
    hauteur_px: int
    controles: dict = field(default_factory=dict)


# ---------- géométrie ----------

def cadrage_vide() -> dict:
    return {"quarts": 0, "angle": 0.0, "boite": [0.0, 0.0, 1.0, 1.0]}


def couleur_fond(img: Image.Image) -> tuple[int, int, int]:
    """Couleur du capot : médiane d'une fine bande sur le pourtour."""
    a = np.asarray(img.convert("RGB").reduce(max(1, max(img.size) // 400)))
    b = max(2, min(a.shape[:2]) // 60)
    bord = np.concatenate([a[:b].reshape(-1, 3), a[-b:].reshape(-1, 3),
                           a[:, :b].reshape(-1, 3), a[:, -b:].reshape(-1, 3)])
    return tuple(int(v) for v in np.median(bord, axis=0))


def tourner(img: Image.Image, quarts: int, angle: float, fond=None) -> Image.Image:
    total = (angle - 90 * (quarts % 4))  # Pillow : positif = sens inverse des aiguilles
    if abs(angle) < 1e-6:
        return img.rotate(total, expand=True) if quarts % 4 else img
    if fond is None:
        fond = couleur_fond(img)
    return img.rotate(total, resample=Image.Resampling.BICUBIC, expand=True,
                      fillcolor=fond if img.mode == "RGB" else None)


def appliquer(img: Image.Image, cadrage: dict, fond=None) -> Image.Image:
    t = tourner(img, cadrage.get("quarts", 0), cadrage.get("angle", 0.0), fond)
    fx0, fy0, fx1, fy1 = cadrage.get("boite", [0, 0, 1, 1])
    W, H = t.size
    return t.crop((round(fx0 * W), round(fy0 * H), round(fx1 * W), round(fy1 * H)))


# ---------- détection automatique ----------

def _plus_grandes_zones(masque: np.ndarray) -> np.ndarray:
    """Garde la plus grande tache, plus les taches proches et assez grandes (morceaux d'un collage),
    et jette les poussières."""
    h, w = masque.shape
    etiq = np.zeros((h, w), dtype=np.int32)
    tailles, boites = [0], [None]
    n = 0
    for y, x in zip(*np.nonzero(masque)):
        if etiq[y, x]:
            continue
        n += 1
        etiq[y, x] = n
        file, taille = deque([(y, x)]), 0
        y0 = y1 = y; x0 = x1 = x
        while file:
            cy, cx = file.popleft(); taille += 1
            y0, y1, x0, x1 = min(y0, cy), max(y1, cy), min(x0, cx), max(x1, cx)
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and masque[ny, nx] and not etiq[ny, nx]:
                    etiq[ny, nx] = n
                    file.append((ny, nx))
        tailles.append(taille); boites.append((y0, x0, y1, x1))
    if n == 0:
        return masque
    grand = int(np.argmax(tailles))
    gy0, gx0, gy1, gx1 = boites[grand]
    marge = max(h, w) * 0.08
    garder = [grand]
    for i in range(1, n + 1):
        if i == grand or tailles[i] < max(30, tailles[grand] * 0.01):
            continue
        y0, x0, y1, x1 = boites[i]
        if x1 >= gx0 - marge and x0 <= gx1 + marge and y1 >= gy0 - marge and y0 <= gy1 + marge:
            garder.append(i)
    return np.isin(etiq, garder)


def _enveloppe(points: np.ndarray) -> np.ndarray:
    """Enveloppe convexe (chaîne monotone d'Andrew)."""
    pts = sorted(set(map(tuple, points)))
    if len(pts) < 3:
        return np.array(pts, dtype=float)
    croix = lambda o, a, b: (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    bas, haut = [], []
    for p in pts:
        while len(bas) >= 2 and croix(bas[-2], bas[-1], p) <= 0:
            bas.pop()
        bas.append(p)
    for p in reversed(pts):
        while len(haut) >= 2 and croix(haut[-2], haut[-1], p) <= 0:
            haut.pop()
        haut.append(p)
    return np.array(bas[:-1] + haut[:-1], dtype=float)


def _angle_rectangle(env: np.ndarray) -> float:
    """Angle (degrés) du plus petit rectangle qui contient l'enveloppe, ramené entre -45 et 45."""
    meilleur, aire_min = 0.0, float("inf")
    for i in range(len(env)):
        dx, dy = env[(i + 1) % len(env)] - env[i]
        if dx == 0 and dy == 0:
            continue
        a = math.atan2(dy, dx)
        c, s = math.cos(-a), math.sin(-a)
        xs = env[:, 0] * c - env[:, 1] * s
        ys = env[:, 0] * s + env[:, 1] * c
        aire = (xs.max() - xs.min()) * (ys.max() - ys.min())
        if aire < aire_min - 1e-9:
            aire_min, meilleur = aire, math.degrees(a)
    meilleur = (meilleur + 45) % 90 - 45
    return meilleur


def _masque_propre(brut: np.ndarray) -> np.ndarray:
    m = Image.fromarray((brut * 255).astype(np.uint8))
    m = m.filter(ImageFilter.MedianFilter(5)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    masque = np.asarray(m) > 0
    b = max(2, min(masque.shape) // 150)   # bord du scan (bande sombre de la vitre) : ignoré
    masque[:b] = masque[-b:] = False
    masque[:, :b] = masque[:, -b:] = False
    return masque


def _rectangularite(env: np.ndarray, angle: float) -> float:
    """Aire de l'enveloppe / aire du rectangle qui la contient (1 = rectangle parfait)."""
    if len(env) < 3:
        return 0.0
    x, y = env[:, 0], env[:, 1]
    aire_env = 0.5 * abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1)))
    a = math.radians(angle)
    xs = x * math.cos(a) - y * math.sin(a)
    ys = x * math.sin(a) + y * math.cos(a)
    aire_rect = (xs.max() - xs.min()) * (ys.max() - ys.min())
    return float(aire_env / aire_rect) if aire_rect else 0.0


def detecter(img: Image.Image) -> dict:
    """Cadrage automatique : l'œuvre (ou sa feuille) sur le fond du capot, redressée si elle est penchée.

    Deux passes : d'abord le bord de la feuille, même à peine plus claire ou plus sombre que le
    capot (seuil calé sur le bruit du fond) ; à défaut, les zones nettement colorées (encre,
    peinture). Le cadrage porte une clé « doute » quand le résultat n'est pas sûr."""
    petit = img.convert("RGB")
    petit.thumbnail((ANALYSE_PX, ANALYSE_PX))
    lisse = petit.filter(ImageFilter.GaussianBlur(1.5))
    a = np.asarray(lisse, dtype=np.int16)

    # Couleur et bruit du capot, mesurés sur les côtés les plus calmes : l'œuvre est souvent
    # calée dans un coin et touche presque deux côtés.
    e, b = max(2, min(a.shape[:2]) // 100), max(3, min(a.shape[:2]) // 50)
    cotes = [a[e:e + b, e:-e], a[-e - b:-e, e:-e], a[e:-e, e:e + b], a[e:-e, -e - b:-e]]
    mesures = []
    for c in cotes:
        px = c.reshape(-1, 3)
        med = np.median(px, axis=0)
        mesures.append((float(np.percentile(np.abs(px - med).max(axis=1), 99)), med))
    mesures.sort(key=lambda m: m[0])
    fond = np.mean([m[1] for m in mesures[:2]], axis=0)
    ecart = np.abs(a - fond.astype(np.int16)).max(axis=2)
    seuil_bas = max(3.0, mesures[1][0] + 1.5)
    seuil_haut = 22 if float(np.mean(fond)) > 120 else 35
    total = ecart.size

    candidats = []
    for nom, seuil in (("feuille", seuil_bas), ("encre", seuil_haut)):
        masque = _masque_propre(ecart > seuil)
        if masque.sum() < 50:
            continue
        masque = _plus_grandes_zones(masque)
        ys, xs = np.nonzero(masque)
        env = _enveloppe(np.stack([xs, ys], axis=1)[:: max(1, len(xs) // 20000)])
        if len(env) < 3:
            continue
        a_img = _angle_rectangle(env)
        rect = _rectangularite(env, -a_img)
        candidats.append((nom, masque, a_img, rect))
    if not candidats:
        return dict(cadrage_vide(), doute="Œuvre non trouvée sur le scan : ajustez le cadrage.")

    # la feuille l'emporte si elle forme un rectangle net qui contient l'encre
    nom, masque, a_img, rect = candidats[0]
    if nom == "feuille" and (rect < 0.85 or masque.sum() > 0.97 * total) and len(candidats) > 1:
        nom, masque, a_img, rect = candidats[1]
    doute = None
    if nom == "encre":
        doute = ("Bord de la feuille non trouvé, le cadrage suit le dessin : vérifiez-le. "
                 "Une feuille noire posée sur l'œuvre évite ce problème.")
    elif rect < 0.9:
        doute = "Forme de l'œuvre inhabituelle : vérifiez le cadrage."

    angle = round(a_img, 2) if 0.25 <= abs(a_img) <= ANGLE_MAX else 0.0
    mm = Image.fromarray((masque * 255).astype(np.uint8))
    if nom == "feuille":
        mm = mm.filter(ImageFilter.MinFilter(3))   # le flou a élargi le bord d'environ 1 px
    if angle:
        mm = mm.rotate(angle, resample=Image.Resampling.NEAREST, expand=True)
    bb = mm.getbbox()
    if not bb:
        return dict(cadrage_vide(), doute="Œuvre non trouvée sur le scan : ajustez le cadrage.")
    W, H = mm.size
    res = {"quarts": 0, "angle": angle,
           "boite": [round(bb[0] / W, 5), round(bb[1] / H, 5), round(bb[2] / W, 5), round(bb[3] / H, 5)]}
    if doute:
        res["doute"] = doute
    return res


# ---------- contrôles ----------

def analyser(apercu: Image.Image, detail: Image.Image, cadrage: dict, w: int, h: int) -> Analyse:
    """Contrôles : lumière (sur l'aperçu), netteté (sur le détail à 100 %), bords, cadrage."""
    moyenne = ImageStat.Stat(apercu.convert("L")).mean[0]
    contours = ImageStat.Stat(detail.convert("L").filter(ImageFilter.FIND_EDGES)).var[0]

    fx0, fy0, fx1, fy1 = cadrage["boite"]
    eps = 0.004
    touche = sum((fx0 <= eps, fy0 <= eps, fx1 >= 1 - eps, fy1 >= 1 - eps)) if not cadrage.get("angle") else 0
    controles = {
        "nettete": {"ok": contours > 20, "valeur": round(contours, 1),
                    "texte": "Image nette" if contours > 20 else "Image peut-être floue"},
        "lumiere": {"ok": 45 < moyenne < 235, "valeur": round(moyenne),
                    "texte": "Lumière correcte" if 45 < moyenne < 235
                    else ("Image trop sombre" if moyenne <= 45 else "Image très pâle")},
        "bords": {"ok": touche < 2, "valeur": touche,
                  "texte": "Rien de coupé" if touche < 2
                  else "L'œuvre touche les bords : elle est peut-être coupée"},
    }
    if cadrage.get("doute"):
        controles["cadrage"] = {"ok": False, "valeur": 0, "texte": cadrage["doute"]}
    if cadrage.get("angle"):
        controles["redresse"] = {"ok": True, "valeur": cadrage["angle"],
                                 "texte": f"Redressée de {abs(cadrage['angle']):.1f}°".replace(".", ",")}
    return Analyse(w, h, controles)


# ---------- fichiers ----------

def _jpeg(img: Image.Image, chemin: Path, qualite: int = 85) -> None:
    tmp = chemin.with_suffix(chemin.suffix + ".tmp")
    img.convert("RGB").save(tmp, "JPEG", quality=qualite, optimize=True)
    tmp.replace(chemin)  # écriture atomique : jamais de fichier à moitié écrit


def _ouvrir(source: Path, cote_min: int | None = None) -> Image.Image:
    """Ouvre un scan. Avec `cote_min`, le JPEG est décodé directement en plus petit (1/2, 1/4, 1/8)
    tant que son grand côté reste au-dessus de `cote_min` : beaucoup moins de mémoire sur le Pi."""
    with Image.open(source) as img:
        if cote_min and img.format == "JPEG":
            k = 1
            while k < 8 and max(img.size) / (k * 2) >= cote_min:
                k *= 2
            if k > 1:
                img.draft("RGB", (img.width // k, img.height // k))
        img.load()
        if img.getexif().get(0x0112, 1) != 1:     # sinon exif_transpose ferait une copie inutile
            img = ImageOps.exif_transpose(img)
    if cote_min and max(img.size) >= 2 * cote_min:   # PNG / TIFF : réduction après coup
        img = img.reduce(max(img.size) // cote_min)
    return img.convert("RGB") if img.mode not in ("RGB", "L") else img


def taille_brute(fichier: Path) -> tuple[int, int]:
    """Taille d'un scan, orientation EXIF comprise, sans le décoder."""
    with Image.open(fichier) as img:
        w, h = img.size
        o = img.getexif().get(0x0112, 1)
    return (h, w) if o in (5, 6, 7, 8) else (w, h)


# ---------- géométrie sans tout tourner : on ne travaille que sur la zone utile ----------

def _geometrie(w: int, h: int, cadrage: dict):
    T = cadrage.get("angle", 0.0) - 90 * (cadrage.get("quarts", 0) % 4)
    t = math.radians(T)
    c, s = math.cos(t), math.sin(t)
    if abs(c) < 1e-12: c = 0.0
    if abs(s) < 1e-12: s = 0.0
    We, He = abs(w * c) + abs(h * s), abs(w * s) + abs(h * c)
    return T, c, s, We, He


def taille_finale(w: int, h: int, cadrage: dict) -> tuple[int, int]:
    """Taille en pixels de l'œuvre recadrée, calculée sans ouvrir l'image."""
    _, _, _, We, He = _geometrie(w, h, cadrage)
    b = cadrage.get("boite", [0, 0, 1, 1])
    return max(1, round((b[2] - b[0]) * We)), max(1, round((b[3] - b[1]) * He))


def extraire(img, cadrage: dict, fr=(0.0, 0.0, 1.0, 1.0), fond=None,
             taille_source: tuple[int, int] | None = None) -> Image.Image:
    """Morceau `fr` (fractions de l'œuvre recadrée) du scan `img`, redressé.

    Équivalent à appliquer(img, cadrage).crop(...), mais en une seule transformation affine :
    aucune image intermédiaire tournée, donc environ deux fois moins de mémoire.
    `taille_source` : taille du scan en pleine définition quand `img` est une version réduite.
    `img` peut être une liste [image] : elle est alors vidée, pour que l'appelant ne garde pas
    le scan complet en mémoire plus longtemps que nécessaire."""
    jetable = img if isinstance(img, list) else None
    if jetable is not None:
        img = jetable.pop()
    w, h = img.size
    W0, H0 = taille_source or (w, h)
    k = w / W0                                     # échelle de img par rapport au scan complet
    T, c, s, We, He = _geometrie(W0, H0, cadrage)
    b = cadrage.get("boite", [0, 0, 1, 1])
    X0 = (b[0] + fr[0] * (b[2] - b[0])) * We; X1 = (b[0] + fr[2] * (b[2] - b[0])) * We
    Y0 = (b[1] + fr[1] * (b[3] - b[1])) * He; Y1 = (b[1] + fr[3] * (b[3] - b[1])) * He
    out_w, out_h = max(1, round((X1 - X0) * k)), max(1, round((Y1 - Y0) * k))
    if abs(T % 360) < 1e-9:
        x, y = round(X0 * k), round(Y0 * k)
        return img.crop((x, y, x + out_w, y + out_h))
    if fond is None and img.mode == "RGB":
        fond = couleur_fond(img)
    # point (u, v) du résultat → point du scan réduit : rotation inverse autour des centres
    ox, oy = X0 - We / 2, Y0 - He / 2
    coef = (c, -s, k * (W0 / 2 + c * ox - s * oy),
            s, c, k * (H0 / 2 + s * ox + c * oy))
    return img.transform((out_w, out_h), Image.Transform.AFFINE, coef,
                         resample=Image.Resampling.BICUBIC, fillcolor=fond)


def preparer_verification(source: Path, dossier: Path, base: str,
                          cadrage: dict | None = None) -> tuple[Analyse, dict, Path, Path, Path]:
    """Aperçu recadré, détail à 100 % et scan entier (pour l'ajustement).

    Sans cadrage fourni, il est détecté automatiquement. Pour ménager la mémoire du Pi, tout se
    fait sur une version réduite du scan, sauf le détail, extrait seul en pleine définition."""
    with Image.open(source) as im:
        W0, H0 = ImageOps.exif_transpose(im).size if im.getexif().get(0x0112) else im.size
    petit = _ouvrir(source, cote_min=2 * APERCU_PX)
    if cadrage is None:
        cadrage = detecter(petit)
    fond = couleur_fond(petit)
    apercu = extraire(petit, cadrage, fond=fond, taille_source=(W0, H0))
    apercu.thumbnail((APERCU_PX, APERCU_PX))
    p_apercu = dossier / f"{base}-apercu.jpg"; _jpeg(apercu, p_apercu, 82)
    p_entier = dossier / f"{base}-entier.jpg"
    if not p_entier.exists():
        entier = petit.copy(); entier.thumbnail((ENTIER_PX, ENTIER_PX)); _jpeg(entier, p_entier, 80)
    del petit

    larg, haut = taille_finale(W0, H0, cadrage)
    d = min(DETAIL_PX, larg, haut)
    fx, fy = d / larg / 2, d / haut / 2
    plein = _ouvrir(source)
    detail = extraire(plein, cadrage, (0.5 - fx, 0.5 - fy, 0.5 + fx, 0.5 + fy), fond=fond)
    del plein
    p_detail = dossier / f"{base}-detail.jpg"; _jpeg(detail, p_detail, 88)

    a = analyser(apercu, detail, cadrage, larg, haut)
    _cache.clear()
    return a, cadrage, p_apercu, p_detail, p_entier


def _profil_srgb() -> bytes:
    from PIL import ImageCms
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


_SRGB = _profil_srgb()   # profil couleur inscrit dans chaque fichier : couleurs lues pareil partout


def recadrer(source: Path, cadrage: dict) -> Image.Image:
    """L'œuvre recadrée en pleine définition (la seule opération qui ouvre tout le scan)."""
    tenue = [_ouvrir(source)]
    fond = couleur_fond(tenue[0])
    return extraire(tenue, cadrage, fond=fond)


def enregistrer(img: Image.Image, dpi: int, p_original: Path, p_web_dir: Path, base: str,
                tailles=(2000, 800, VIGNETTE_PX), exif=None, xmp: bytes = b"") -> None:
    """Original en haute qualité + versions web WebP, avec les métadonnées de l'œuvre
    (EXIF + XMP) dans chaque fichier."""
    meta = {"icc_profile": _SRGB}
    if exif is not None:
        meta["exif"] = exif.tobytes()
    if xmp:
        meta["xmp"] = xmp
    p_original.parent.mkdir(parents=True, exist_ok=True)
    tmp = p_original.with_suffix(".tmp.jpg")
    img.convert("RGB").save(tmp, "JPEG", quality=95, dpi=(dpi, dpi), subsampling=0, **meta)
    tmp.replace(p_original)
    versions_web(img, p_web_dir, base, tailles, exif, xmp)


def versions_web(img: Image.Image, p_web_dir: Path, base: str, tailles=(2000, 800, VIGNETTE_PX),
                 exif=None, xmp: bytes = b"") -> None:
    """Versions WebP ; une image détourée (RVBA) garde sa transparence."""
    meta = {"icc_profile": _SRGB}
    if exif is not None:
        meta["exif"] = exif.tobytes()
    if xmp:
        meta["xmp"] = xmp
    for taille in tailles:
        r = min(1.0, taille / max(img.size))   # réduction directe : pas de copie pleine taille
        v = img.resize((max(1, round(img.width * r)), max(1, round(img.height * r))),
                       Image.Resampling.LANCZOS, reducing_gap=3.0)
        dest = p_web_dir / f"{base}-{taille}.webp"
        t = dest.with_suffix(".tmp.webp")
        (v if v.mode == "RGBA" else v.convert("RGB")).save(t, "WEBP", quality=82, **meta)
        t.replace(dest)


_cache: dict = {}


def zone(source: Path, cadrage: dict, fx0: float, fy0: float,
         fx1: float, fy1: float, largeur: int) -> bytes:
    """Morceau de l'œuvre recadrée en pleine définition, pour le zoom de la visionneuse.

    Le scan est décodé seulement à la finesse utile à l'écran ; sauf sur un Pi à peu de mémoire,
    il reste en mémoire pour que les zooms suivants soient rapides."""
    from . import config
    fx0, fy0, fx1, fy1 = max(0.0, fx0), max(0.0, fy0), min(1.0, fx1), min(1.0, fy1)
    largeur = max(50, min(largeur, 3000))
    with Image.open(source) as im:
        W0, H0 = im.size
    larg, _ = taille_finale(W0, H0, cadrage)
    utile = (fx1 - fx0) * larg                      # pixels réels dans la zone demandée
    cote_min = int(max(W0, H0) * min(1.0, largeur / max(utile, 1)))
    cle = (str(source), cote_min)
    if cle in _cache:
        img = _cache[cle]
    else:
        _cache.clear()
        img = _ouvrir(source, cote_min=cote_min if cote_min < max(W0, H0) else None)
        if not config.MEMOIRE_REDUITE:
            _cache[cle] = img
    morceau = extraire(img, cadrage, (fx0, fy0, fx1, fy1), taille_source=(W0, H0))
    if morceau.width > largeur:
        morceau = morceau.resize((largeur, max(1, round(morceau.height * largeur / morceau.width))),
                                 Image.Resampling.LANCZOS)
    out = io.BytesIO()
    morceau.convert("RGB").save(out, "JPEG", quality=88)
    return out.getvalue()
