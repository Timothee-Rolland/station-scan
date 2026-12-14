"""Assemblage des œuvres scannées en plusieurs parties (leporellos, grands formats).

Un scanner ne déforme pas l'image : entre deux parties voisines, il n'y a qu'un décalage à trouver
dans la zone commune. On le cherche par corrélation de phase sur les aperçus (≈ 200 dpi, rapide),
puis on le reporte en pleine définition. Les parties sont raccordées avec un fondu sur la jointure.
"""
from __future__ import annotations

from dataclasses import dataclass

from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

CHEVAUCHEMENT_MAX = 0.6   # fraction de la plus petite largeur
SCORE_MIN = 0.75          # en dessous (corrélation seule), le raccord n'est pas fiable
POINTS_MIN = 30           # points de détail concordants pour qu'un appariement soit sûr
DY_MAX = 0.05             # décalage vertical maximal entre deux parties (fraction de la hauteur) :
                          # les pages sont posées alignées ; au-delà, c'est un faux raccord sur du blanc
FOND = (250, 250, 248)
JPEG_MAX = 65000         # plus grand côté possible d'un JPEG (65 535 px)


@dataclass
class Jointure:
    recouvrement: int   # largeur commune, en px de l'image de travail
    dy: int             # décalage vertical de la partie suivante
    score: float        # ressemblance dans la zone commune (0 à 1)
    points: int = 0     # points de détail concordants (appariement + RANSAC), 0 si non utilisé
    angle: float = 0.0  # rotation relative mesurée par l'appariement, en degrés
    echelle: float = 1.0  # rapport de taille de la partie de droite (papier qui a un peu bougé)
    rx: float = 0.0     # recouvrement et décalage exacts (au dixième de pixel), pour la pleine définition
    ry: float = 0.0
    sans_detail: bool = False   # rien à apparier : une ressemblance de papier blanc ne prouve rien

    @property
    def fiable(self) -> bool:
        if self.sans_detail:
            return False
        return self.score >= SCORE_MIN or self.points >= POINTS_MIN


def _gris(img: Image.Image) -> np.ndarray:
    # Les contours plutôt que les couleurs : plus robuste aux petites différences d'exposition
    g = img.convert("L").filter(ImageFilter.GaussianBlur(1)).filter(ImageFilter.FIND_EDGES)
    return np.asarray(g, dtype=np.float32)


def _lisse(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L").filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float32)


def _tukey(n: int, alpha: float = 0.1) -> np.ndarray:
    w = np.ones(n)
    k = max(1, int(alpha * n / 2))
    rampe = 0.5 * (1 - np.cos(np.pi * np.arange(k) / k))
    w[:k] = rampe; w[-k:] = rampe[::-1]
    return w


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean(); b = b - b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 1e-6 else 0.0


def _bande(a: np.ndarray, h: int) -> np.ndarray:
    out = np.zeros((h, a.shape[1]), dtype=np.float32)
    out[: min(h, a.shape[0])] = a[:h]
    return out


def trouver_jointure(gauche: Image.Image, droite: Image.Image) -> Jointure:
    """Décalage de `droite` par rapport à `gauche` (même résolution, posées de gauche à droite).

    1. Appariement de points de détail (SIFT + RANSAC) : retrouve le raccord même avec un grand
       recouvrement ou peu de matière, tant qu'il y a des détails communs.
    2. Sinon corrélation de phase, d'abord jusqu'à 60 % de recouvrement, puis 75 et 85 %
       (chercher large d'emblée dégrade les raccords ordinaires)."""
    pts = _par_points(gauche, droite)
    if pts and pts.fiable:
        return pts
    best = _trouver_jointure(gauche, droite, CHEVAUCHEMENT_MAX)
    for maxi in (0.75, 0.85):
        if best.fiable:
            break
        autre = _trouver_jointure(gauche, droite, maxi)
        if autre.score > best.score:
            best = autre
    if pts is not None and pts.points < 8:   # OpenCV n'a trouvé aucun détail commun
        best.sans_detail = True
    return best


def _par_points(gauche: Image.Image, droite: Image.Image) -> Jointure | None:
    """Raccord par appariement de points de détail (OpenCV), None si OpenCV est absent."""
    try:
        import cv2
    except ImportError:
        return None
    A, B = np.asarray(gauche.convert("L")), np.asarray(droite.convert("L"))
    # seulement les zones où le recouvrement peut se trouver : moins de calcul, moins de faux appariements
    la, lb = int(A.shape[1] * 0.9), int(B.shape[1] * 0.9)
    za, zb = A[:, A.shape[1] - la:], B[:, :lb]
    sift = cv2.SIFT_create(nfeatures=10000, contrastThreshold=0.02)   # papier peu texturé
    ka, da = sift.detectAndCompute(za, None)
    kb, db = sift.detectAndCompute(zb, None)
    if da is None or db is None or len(ka) < 8 or len(kb) < 8:
        return Jointure(0, 0, -1.0)
    paires = cv2.BFMatcher(cv2.NORM_L2).knnMatch(db, da, k=2)
    bons = [m for m, n in (p for p in paires if len(p) == 2) if m.distance < 0.75 * n.distance]
    if len(bons) < 8:
        return Jointure(0, 0, -1.0)
    pb = np.float32([kb[m.queryIdx].pt for m in bons])
    pa = np.float32([ka[m.trainIdx].pt for m in bons]) + [A.shape[1] - la, 0]
    M, inl = cv2.estimateAffinePartial2D(pb, pa, method=cv2.RANSAC, ransacReprojThreshold=3.0,
                                         maxIters=4000, confidence=0.995)
    if M is None:
        return Jointure(0, 0, -1.0)
    n = int(inl.sum())
    if n < 8:
        return Jointure(0, 0, -1.0, n)
    echelle = float(np.hypot(M[0, 0], M[1, 0]))
    angle = float(np.degrees(np.arctan2(M[1, 0], M[0, 0])))
    tx, ty = float(M[0, 2]), float(M[1, 2])   # position du coin haut gauche de `droite` dans `gauche`
    # Avec une page un peu de travers, le décalage à retenir est celui du milieu de la zone commune,
    # pas celui du coin (sinon 3 à 5 mm d'écart sur la couture)
    s = np.sin(np.radians(angle))
    rec0 = A.shape[1] - tx
    rx = rec0 + s * B.shape[0] / 2
    ry = ty + s * rec0 / 2
    rec, dy = int(round(rx)), int(round(ry))
    dy_max = (2 * DY_MAX if n >= POINTS_MIN else DY_MAX) * max(A.shape[0], B.shape[0])
    plausible = (abs(echelle - 1) < 0.02 and abs(angle) < 3 and 10 <= rec < min(A.shape[1], B.shape[1])
                 and abs(dy) <= dy_max)
    if not plausible:
        return Jointure(0, 0, -1.0)
    return Jointure(rec, dy, _score_zone(gauche, droite, rec, dy), n, round(angle, 3), round(echelle, 5),
                    round(rx, 2), round(ry, 2))


def _score_zone(gauche: Image.Image, droite: Image.Image, rec: int, dy: int) -> float:
    LA, LB = _lisse(gauche), _lisse(droite)
    m = max(3, int(min(LA.shape + LB.shape) * 0.015))
    ya0, yb0 = max(0, dy) + m, max(0, -dy) + m
    h = min(LA.shape[0] - ya0, LB.shape[0] - yb0) - m
    if h < 20 or rec <= 3 * m:
        return 0.0
    return round(float(_ncc(LA[ya0:ya0 + h, -rec + m:-m], LB[yb0:yb0 + h, m:rec - m])), 3)


def _trouver_jointure(gauche: Image.Image, droite: Image.Image, chevauchement_max: float) -> Jointure:
    A, B = _gris(gauche), _gris(droite)
    LA, LB = _lisse(gauche), _lisse(droite)   # pour juger la ressemblance
    # Le bord de chaque feuille (et son ombre) ne doit pas servir de repère : on l'efface
    m = max(3, int(min(A.shape + B.shape) * 0.015))
    for X in (A, B):
        X[:m] = 0; X[-m:] = 0; X[:, :m] = 0; X[:, -m:] = 0
    S = int(min(A.shape[1], B.shape[1]) * chevauchement_max)
    H = max(A.shape[0], B.shape[0])
    a = _bande(A[:, -S:], H)
    b = _bande(B[:, :S], H)
    # fenêtre douce seulement sur les bords : la zone commune est tout au bord des bandes,
    # une fenêtre de Hann l'effacerait
    fen = np.outer(_tukey(H), _tukey(S)).astype(np.float32)
    Fa, Fb = np.fft.rfft2(a * fen), np.fft.rfft2(b * fen)
    r = Fa * np.conj(Fb)
    r /= np.abs(r) + 1e-6
    corr = np.fft.irfft2(r, s=(H, S))
    # Plusieurs pics candidats, vérifiés un par un dans l'image réelle
    meilleurs = np.argsort(corr.ravel())[::-1][:20]
    best = Jointure(0, 0, -1.0)
    for idx in meilleurs:
        dy, dx = np.unravel_index(idx, corr.shape)
        dy = dy - H if dy > H // 2 else dy
        if abs(dy) > DY_MAX * H:
            continue
        recouvrement = S - int(dx)          # le pic se trouve à S - recouvrement
        if recouvrement < 10:
            continue
        # zone commune : A[:, -rec:] et B[:, :rec], B décalé de dy
        ya0, yb0 = max(0, dy) + m, max(0, -dy) + m
        h = min(A.shape[0] - ya0, B.shape[0] - yb0) - m
        if h < 20 or recouvrement <= 3 * m:
            continue
        sc = _ncc(LA[ya0:ya0 + h, -recouvrement + m:-m], LB[yb0:yb0 + h, m:recouvrement - m])
        if sc > best.score:
            best = Jointure(int(recouvrement), int(dy), round(sc, 3))
    return best


def positions(tailles: list[tuple[int, int]], jointures: list[Jointure]) -> list[tuple[int, int]]:
    """Coin haut-gauche de chaque partie dans l'image assemblée."""
    pos = [(0, 0)]
    for (w, _), j, rec in zip(tailles, jointures, recouvrements_retenus(jointures)):
        x, y = pos[-1]
        dy = j.dy if (j.fiable or j.score >= 0.5) else 0
        pos.append((x + w - rec, y + dy))
    y_min = min(y for _, y in pos)
    return [(x, y - y_min) for x, y in pos]


def recouvrements_retenus(jointures: list[Jointure]) -> list[int]:
    """Un raccord douteux (zone sans repère) reprend le chevauchement habituel des autres parties :
    l'artiste les pose en général de la même façon."""
    fiables = [j.recouvrement for j in jointures if j.fiable]
    habituel = int(np.median(fiables)) if fiables else 0
    # un raccord douteux mais avec une vraie ressemblance garde sa propre valeur (souvent le dernier
    # pli, au recouvrement bien plus grand que les autres)
    return [j.recouvrement if (j.fiable or j.score >= 0.5) else habituel for j in jointures]


def fondu(rec: int, largeur: int) -> tuple[int, int]:
    """Début et largeur du fondu dans une zone commune de `rec` px : court et centré, pour qu'on ne
    voie jamais deux scans mélangés sur une grande surface (le moindre écart y ferait des fantômes)."""
    bw = min(rec, max(4, round(largeur * 0.002)))   # ≈ 20 px à 600 dpi : assez pour cacher la couture
    return (rec - bw) // 2, bw


def rampe(rec: int, largeur: int) -> np.ndarray:
    """Opacité (0-255) de la partie de droite sur sa largeur : 0 avant la couture, 255 après."""
    r = np.full(largeur, 255, dtype=np.uint8)
    if rec > 0:
        c0, bw = fondu(rec, largeur)
        r[:c0] = 0
        r[c0:c0 + bw] = np.linspace(0, 255, bw).astype(np.uint8)
    return r


def composer(parties: list[Image.Image], pos: list[tuple[int, int]], recouvrements: list[int],
             masques: list | None = None) -> Image.Image:
    """Colle les parties : chaque partie recouvre la précédente à droite de sa couture (`masques`,
    un par partie à partir de la 2e), ou à défaut après un fondu court au milieu de la zone commune."""
    W = max(x + p.width for p, (x, _) in zip(parties, pos))
    H = max(y + p.height for p, (_, y) in zip(parties, pos))
    toile = Image.new("RGB", (W, H), FOND)
    for i, (p, xy) in enumerate(zip(parties, pos)):
        rec = recouvrements[i - 1] if i > 0 else 0
        if masques and i > 0 and masques[i - 1] is not None:
            toile.paste(p.convert("RGB"), xy, masques[i - 1])
        elif rec > 0:
            masque = Image.fromarray(np.tile(rampe(rec, p.width), (p.height, 1)), "L")
            toile.paste(p.convert("RGB"), xy, masque)
        else:
            toile.paste(p.convert("RGB"), xy)
    return toile


def _vers_horizontal(img: Image.Image, sens: str) -> Image.Image:
    return img.transpose(Image.Transpose.TRANSPOSE) if sens == "bas" else img


def analyser(apercus: list[Image.Image], sens: str = "droite") -> list[Jointure]:
    imgs = [_vers_horizontal(a, sens) for a in apercus]
    return [trouver_jointure(imgs[i], imgs[i + 1]) for i in range(len(imgs) - 1)]


def assembler(images: list[Image.Image], jointures: list[Jointure], echelles: list[float],
              sens: str = "droite", coutures_: list | None = None) -> Image.Image:
    """Assemble en pleine définition. `echelles[i]` = taille réelle / taille de l'aperçu de la partie i."""
    imgs = [_vers_horizontal(im, sens) for im in images]
    js = [_a_l_echelle(j, echelles[i + 1])
          for i, j in enumerate(jointures)]
    pos = positions([im.size for im in imgs], js)
    masques = None
    if coutures_:
        masques = [Image.fromarray(masque_couture(c, im.width, im.height)).filter(ImageFilter.BoxBlur(1))
                   for c, im in zip(coutures_, imgs[1:])]
    out = composer(imgs, pos, recouvrements_retenus(js), masques)
    return out.transpose(Image.Transpose.TRANSPOSE) if sens == "bas" else out


def assembler_fichiers(chemins: list, tailles: list[tuple[int, int]], jointures: list[Jointure],
                       echelles: list[float], sens: str = "droite",
                       max_pixels: int = 400_000_000, coupes: list | None = None) -> tuple[Image.Image, float]:
    """Comme assembler(), mais à partir des parties déjà enregistrées sur disque, chargées une par une :
    une seule partie en mémoire à la fois, plus la toile. Si l'œuvre entière dépasse `max_pixels`
    (ou la limite du JPEG), elle est assemblée à une définition réduite (facteur renvoyé) ;
    les parties, elles, restent en pleine définition dans « Scans partiels »."""
    from .imaging import _ouvrir
    coupes = coupes or [(0.0, 1.0)] * len(chemins)
    tailles = [_coupee(t, c, sens) for t, c in zip(tailles, coupes)]
    horiz = [(h, w) if sens == "bas" else (w, h) for w, h in tailles]
    js = [_a_l_echelle(j, echelles[i + 1])
          for i, j in enumerate(jointures)]
    pos = positions(horiz, js)
    recs = recouvrements_retenus(js)
    W = max(x + w for (w, _), (x, _) in zip(horiz, pos))
    H = max(y + h for (_, h), (_, y) in zip(horiz, pos))
    f = min(1.0, (max_pixels / (W * H)) ** 0.5, 65000 / max(W, H))
    taille = (round(W * f), round(H * f))
    toile = Image.new("RGB", (taille[1], taille[0]) if sens == "bas" else taille, FOND)
    for i, (chemin, (w, h), (x, y)) in enumerate(zip(chemins, horiz, pos)):
        cible = (max(1, round(w * f)), max(1, round(h * f)))
        p = _ouvrir(chemin, cote_min=max(cible))
        p = p.crop(_boite_coupe(p.size, coupes[i], sens))
        if sens == "bas":
            p = p.transpose(Image.Transpose.TRANSPOSE)
        if p.size != cible:
            p = p.resize(cible, Image.Resampling.LANCZOS)
        p = p.convert("RGB")
        rec = round(recs[i - 1] * f) if i > 0 else 0
        masque = None
        if rec > 0:
            masque = Image.fromarray(np.tile(rampe(rec, cible[0]), (cible[1], 1)), "L")
        xy = (round(x * f), round(y * f))
        if sens == "bas":   # on revient au sens vertical pour coller, sans retourner toute la toile
            p = p.transpose(Image.Transpose.TRANSPOSE)
            masque = masque.transpose(Image.Transpose.TRANSPOSE) if masque else None
            xy = (xy[1], xy[0])
        toile.paste(p, xy, masque)
        del p, masque
    return toile, f


def bords_sombres(img: Image.Image, seuil: int = 60, part: float = 0.6,
                  sens: str = "droite") -> tuple[int, int, int, int]:
    """Boîte qui exclut les bandes sombres en haut et en bas (fond du scanner ouvert, doigts,
    vêtements) : on retire les lignes où plus de `part` des pixels sont sombres."""
    r = img.convert("L")
    k = max(1, max(r.size) // 1500)
    if k > 1:
        r = r.reduce(k)
    bas = sens == "bas"     # œuvre en hauteur : les bandes sont à gauche et à droite
    sombre = (np.asarray(r) < seuil).mean(axis=0 if bas else 1)
    claires = np.where(sombre < part)[0]
    L = img.width if bas else img.height
    if len(claires) == 0:
        return (0, 0, img.width, img.height)
    a, b = int(claires[0]) * k, min(L, (int(claires[-1]) + 1) * k)
    if b - a < L * 0.3:      # presque tout serait coupé : on n'y touche pas
        return (0, 0, img.width, img.height)
    return (a, 0, b, img.height) if bas else (0, a, img.width, b)


def assembler_pleine_def(chemins: list, tailles: list[tuple[int, int]], jointures: list[Jointure],
                         echelles: list[float], sens: str, p_tiff, p_jpeg, dpi: int,
                         xmp: bytes = b"", icc: bytes = b"", coupes: list | None = None,
                         coutures_: list | None = None, tailles_apercu: list | None = None) -> tuple[tuple[int, int], float] | None:
    """Assemble en pleine définition avec libvips, qui travaille par bandes : quelques dizaines de Mo
    de mémoire, même pour un leporello de plusieurs mètres. Écrit un TIFF sans perte en pleine
    définition (seulement si l'œuvre dépasse la limite du JPEG) et un JPEG, réduit si besoin.
    Renvoie ((largeur, hauteur) pleine définition, facteur du JPEG), ou None sans libvips."""
    try:
        import pyvips
    except (ImportError, OSError):
        return None
    pyvips.cache_set_max_mem(32 * 1024 * 1024)
    coupes = coupes or [(0.0, 1.0)] * len(chemins)
    tailles = [_coupee(t, c, sens) for t, c in zip(tailles, coupes)]
    horiz = [(h, w) if sens == "bas" else (w, h) for w, h in tailles]
    js = [_a_l_echelle(j, echelles[i + 1])
          for i, j in enumerate(jointures)]
    pos = positions(horiz, js)
    recs = recouvrements_retenus(js)
    W = max(x + w for (w, _), (x, _) in zip(horiz, pos))
    H = max(y + h for (_, h), (_, y) in zip(horiz, pos))
    if sens == "bas":
        W, H = H, W
    toile = (pyvips.Image.black(W, H, bands=3) + list(FOND)).cast("uchar")
    for i, (chemin, (x, y)) in enumerate(zip(chemins, pos)):
        p = pyvips.Image.new_from_file(str(chemin), access="sequential")   # sans fichier temporaire
        x0, y0, x1, y1 = _boite_coupe((p.width, p.height), coupes[i], sens)
        p = p.crop(x0, y0, x1 - x0, y1 - y0)
        if p.bands > 3:
            p = p.extract_band(0, n=3)
        elif p.bands == 1:
            p = p.bandjoin([p, p])
        if sens == "bas":
            x, y = y, x
        rec = recs[i - 1] if i > 0 else 0
        if i > 0 and coutures_ and tailles_apercu:
            # couture tracée sur l'aperçu, agrandie à la pleine définition, bord adouci (~16 px)
            wa, ha = tailles_apercu[i]
            if sens == "bas":
                wa, ha = ha, wa
            m = masque_couture(coutures_[i - 1], wa, ha)
            masque = pyvips.Image.new_from_memory(m.tobytes(), wa, ha, 1, "uchar")
            if sens == "bas":
                masque = masque.rot90().flip("horizontal")      # transposition
            masque = masque.resize(p.width / masque.width, vscale=p.height / masque.height, kernel="linear")
            masque = masque.embed(0, 0, p.width, p.height, extend="copy").gaussblur(6).cast("uchar")
        else:
            long_ = p.height if sens == "bas" else p.width
            ligne = pyvips.Image.new_from_memory(rampe(rec, long_).tobytes(), long_, 1, 1, "uchar")
            masque = (ligne.rot90().replicate(p.width, 1) if sens == "bas"
                      else ligne.replicate(1, p.height))   # fondu court, au milieu de la zone commune
        p = p.embed(x, y, W, H, extend="black")
        masque = masque.embed(x, y, W, H, extend="black")
        toile = masque.ifthenelse(p, toile, blend=True)
    toile = toile.copy(xres=dpi / 25.4, yres=dpi / 25.4)
    if icc:
        toile.set_type(pyvips.GValue.blob_type, "icc-profile-data", icc)
    if xmp:
        toile.set_type(pyvips.GValue.blob_type, "xmp-data", xmp)
    res = dpi / 25.4
    f = min(1.0, JPEG_MAX / max(W, H))
    if f < 1:
        tmp = str(p_tiff) + ".tmp.tif"
        toile.tiffsave(tmp, compression="deflate", predictor="horizontal", tile=True, bigtiff=True,
                       xres=res, yres=res)
        Path(tmp).replace(p_tiff)
        source = pyvips.Image.new_from_file(str(p_tiff), access="sequential")
        jpeg = source.resize(f).copy(xres=res * f, yres=res * f)
    else:
        jpeg = toile
    tmp = str(p_jpeg) + ".tmp.jpg"
    jpeg.jpegsave(tmp, Q=95, subsample_mode="off")   # (optimize_coding ferait tout tenir en mémoire)
    Path(tmp).replace(p_jpeg)
    return (W, H), f


def _boite_coupe(taille: tuple[int, int], coupe, sens: str) -> tuple[int, int, int, int]:
    """Boîte d'une partie sans ses bandes sombres : `coupe` = fractions gardées en travers de l'œuvre."""
    w, h = taille
    a, b = coupe
    if sens == "bas":
        return (round(a * w), 0, max(round(a * w) + 1, round(b * w)), h)
    return (0, round(a * h), w, max(round(a * h) + 1, round(b * h)))


def _coupee(taille, coupe, sens):
    x0, y0, x1, y1 = _boite_coupe(taille, coupe, sens)
    return (x1 - x0, y1 - y0)


def coupes_sombres(apercus: list[Image.Image], sens: str) -> list[tuple[float, float]]:
    """Pour chaque partie, la bande à garder en travers de l'œuvre (fond du scanner ouvert, doigts…)."""
    res = []
    for a in apercus:
        x0, y0, x1, y1 = bords_sombres(a, sens=sens)
        res.append((x0 / a.width, x1 / a.width) if sens == "bas" else (y0 / a.height, y1 / a.height))
    return res


def angles_parties(jointures: list[Jointure], sens: str = "droite") -> list[float]:
    """Rotation à appliquer à chaque partie (degrés, sens d'OpenCV : positif = horaire à l'écran)
    pour qu'elles soient parallèles entre elles : une page posée de 0,5° de travers décale sinon
    la couture de plusieurs millimètres d'un bout à l'autre. Les angles relatifs mesurés par
    l'appariement sont cumulés, puis centrés pour que l'ensemble reste droit en moyenne."""
    cumul = [0.0]
    for j in jointures:
        rel = j.angle if j.points >= POINTS_MIN else 0.0
        cumul.append(cumul[-1] + (-rel if sens == "bas" else rel))
    moy = sum(cumul) / len(cumul)
    return [round(c - moy, 3) for c in cumul]


def tourner_partie(img: Image.Image, angle: float, echelle: float = 1.0, fond=FOND) -> Image.Image:
    """Applique angles_parties() et echelles_parties() à une partie (cadre agrandi, coins remplis)."""
    if abs(angle) >= 0.02:
        # cadre inchangé (pas d'agrandissement) : l'arrondi de l'agrandissement n'est pas le même sur
        # l'aperçu et en pleine définition, et décalait les raccords de plusieurs pixels
        img = img.rotate(-angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=fond)
    if abs(echelle - 1) >= 1e-4:
        img = img.resize((max(1, round(img.width * echelle)), max(1, round(img.height * echelle))),
                         Image.Resampling.LANCZOS)
    return img


def dy_retenu(j: Jointure) -> int:
    return j.dy if (j.fiable or j.score >= 0.5) else 0


def coutures(apercus: list[Image.Image], jointures: list[Jointure], sens: str = "droite") -> list[list[int]]:
    """Pour chaque raccord, le tracé de la couture dans la partie de droite (abscisse par ligne) :
    le chemin, d'un bord à l'autre, où les deux scans se ressemblent le plus. Il contourne les
    motifs qui ne se superposent pas parfaitement (papier gondolé près d'un pli) au lieu de les
    couper en deux. Calculé sur les aperçus, reporté à l'échelle en pleine définition."""
    imgs = [_vers_horizontal(a, sens) for a in apercus]
    res = []
    for A_img, B_img, j, rec in zip(imgs, imgs[1:], jointures, recouvrements_retenus(jointures)):
        LA, LB = _lisse(A_img), _lisse(B_img)
        hB = LB.shape[0]
        if rec < 12:
            res.append([max(0, rec // 2)] * hB)
            continue
        dy = dy_retenu(j)
        cout = np.zeros((hB, rec), dtype=np.float32)
        ya = np.arange(hB) + dy
        ok = (ya >= 0) & (ya < LA.shape[0])
        cout[ok] = np.abs(LA[ya[ok], LA.shape[1] - rec:] - LB[ok, :rec])
        marge = max(2, rec // 10)            # ne pas coller au bord de l'une des pages
        cout[:, :marge] += 1e3; cout[:, -marge:] += 1e3
        # programmation dynamique : chemin de coût minimal, un pas de côté au plus par ligne
        cumul = cout.copy()
        for y in range(1, hB):
            prec = cumul[y - 1]
            gauche = np.concatenate(([np.inf], prec[:-1]))
            droite = np.concatenate((prec[1:], [np.inf]))
            cumul[y] += np.minimum(np.minimum(gauche, prec), droite)
        x = int(np.argmin(cumul[-1]))
        chemin = [x]
        for y in range(hB - 2, -1, -1):
            lo, hi = max(0, x - 1), min(rec, x + 2)
            x = lo + int(np.argmin(cumul[y, lo:hi]))
            chemin.append(x)
        res.append(chemin[::-1])
    return res


def masque_couture(couture: list[int], largeur: int, hauteur: int) -> np.ndarray:
    """Masque (0/255) de la partie de droite, en repère horizontal : visible à droite de la couture."""
    c = np.asarray(couture, dtype=np.float32)[:hauteur]
    if len(c) < hauteur:
        c = np.concatenate((c, np.full(hauteur - len(c), c[-1] if len(c) else 0)))
    return np.where(np.arange(largeur)[None, :] >= c[:, None], 255, 0).astype(np.uint8)


def _a_l_echelle(j: Jointure, e: float) -> Jointure:
    """Raccord reporté en pleine définition, à partir des valeurs exactes quand on les a."""
    rec = j.rx if (j.rx and (j.fiable or j.score >= 0.5)) else j.recouvrement
    dy = j.ry if (j.rx and (j.fiable or j.score >= 0.5)) else j.dy
    return Jointure(round(rec * e), round(dy * e), j.score, j.points, j.angle, j.echelle,
                    sans_detail=j.sans_detail)


def echelles_parties(jointures: list[Jointure]) -> list[float]:
    """Comme angles_parties, pour la taille : un papier qui a un peu bougé entre deux scans (0,5 %)
    décale sinon la couture de plusieurs dixièmes de millimètre d'un bord à l'autre."""
    cumul = [1.0]
    for j in jointures:
        cumul.append(cumul[-1] * (j.echelle if j.points >= POINTS_MIN else 1.0))
    moy = float(np.exp(np.mean(np.log(cumul))))
    return [round(c / moy, 5) for c in cumul]
