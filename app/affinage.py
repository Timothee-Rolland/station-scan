"""Affinage des raccords en pleine définition, une paire de pages à la fois (Pi 1 Go).

Le raccord trouvé sur les aperçus est juste à 1 pixel d'aperçu près, soit ~6 px à 600 dpi, et le
papier se déforme un peu près des plis. Ici on mesure, le long de la couture et en pleine
définition, l'écart restant entre les deux pages (une trentaine de vignettes recalées par
corrélation), on le modélise en fonction de la hauteur (polynôme robuste de degré 0 à 2), puis on
déforme le bord gauche de la page de droite pour qu'il épouse la page de gauche. La correction
s'amortit sur 3000 px : le reste de la page, et donc le raccord suivant, ne bouge pas.

Chaque page sort recadrée (bandes sombres coupées) dans un TIFF temporaire, prête à être
assemblée par libvips sans autre transformation."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import assemblage

VIGNETTE = 220      # côté des vignettes recalées (px pleine définition)
RECHERCHE = 60      # écart maximal cherché autour de la position attendue
AMORTI = 3000       # largeur sur laquelle la correction s'éteint


def _lire(chemin, coupe, sens):
    import cv2
    img = cv2.imread(str(chemin), cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    x0, y0, x1, y1 = assemblage._boite_coupe((w, h), coupe, sens)
    img = np.ascontiguousarray(img[y0:y1, x0:x1])
    return np.ascontiguousarray(img.transpose(1, 0, 2)) if sens == "bas" else img


def _ecrire(img, chemin, sens):
    import cv2
    if sens == "bas":
        img = np.ascontiguousarray(img.transpose(1, 0, 2))
    cv2.imwrite(str(chemin), img, [cv2.IMWRITE_TIFF_COMPRESSION, 1])   # sans compression : rapide


def _ajuster(ys, vals):
    """Polynôme robuste de l'écart en fonction de la hauteur (None si trop peu de mesures)."""
    ys, vals = np.asarray(ys, float), np.asarray(vals, float)
    garde = np.ones(len(ys), bool)
    coef = None
    for _ in range(3):
        n = int(garde.sum())
        if n < 3:
            return None
        deg = 2 if n >= 15 else (1 if n >= 6 else 0)
        coef = np.polyfit(ys[garde], vals[garde], deg)
        res = np.abs(np.polyval(coef, ys) - vals)
        seuil = max(2.0, 2.5 * float(np.median(res[garde])) * 1.4826)
        nouveau = res <= seuil
        if (nouveau == garde).all():
            break
        garde = nouveau
    return coef


def mesurer(A, B, ox, oy, rec, xs):
    """Écarts (y, dx, dy) entre B et A le long de la couture d'abscisse xs (repère de B)."""
    import cv2
    ga = cv2.cvtColor(A, cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(B, cv2.COLOR_BGR2GRAY)
    v, r = VIGNETTE // 2, RECHERCHE
    xs = int(min(max(xs, v), max(v, rec - v)))
    mesures = []
    for y in np.linspace(v + r, gb.shape[0] - v - r, 30).astype(int):
        t = gb[y - v:y + v, xs - v:xs + v]
        if t.shape != (2 * v, 2 * v) or t.std() < 6:      # papier blanc : rien à recaler
            continue
        ya, xa = y + oy, xs + ox
        zone = ga[ya - v - r:ya + v + r, xa - v - r:xa + v + r]
        if zone.shape != (2 * (v + r), 2 * (v + r)):
            continue
        res = cv2.matchTemplate(zone, t, cv2.TM_CCOEFF_NORMED)
        _, score, _, (fx, fy) = cv2.minMaxLoc(res)
        if score >= 0.7:
            mesures.append((int(y), fx - r, fy - r))
    return mesures, xs


def deformer(B, cx, cy, xs):
    """Déplace le bord gauche de B de (cx(y), cy(y)), amorti à partir de la couture."""
    import cv2
    h, w = B.shape[:2]
    larg = min(w, xs + AMORTI)
    ys = np.arange(h, dtype=np.float32)
    dx = np.polyval(cx, ys).astype(np.float32) if cx is not None else np.zeros(h, np.float32)
    dy = np.polyval(cy, ys).astype(np.float32) if cy is not None else np.zeros(h, np.float32)
    xx = np.arange(larg, dtype=np.float32)
    poids = np.where(xx <= xs, 1.0, 0.5 * (1 + np.cos(np.pi * np.clip((xx - xs) / AMORTI, 0, 1)))).astype(np.float32)
    map_x = xx[None, :] - dx[:, None] * poids[None, :]
    map_y = ys[:, None] - dy[:, None] * poids[None, :]
    B[:, :larg] = cv2.remap(B[:, :larg].copy(), map_x, map_y, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return B


def affiner(chemins, jointures, echelle: float, sens: str, coupes, coutures, dossier: Path,
            etape=lambda texte: None):
    """Écrit dans `dossier` les pages recadrées et ajustées ; renvoie (chemins, tailles, bilan)."""
    try:
        import cv2  # noqa: F401
    except ImportError:
        return None
    dossier.mkdir(parents=True, exist_ok=True)
    coupes = coupes or [(0.0, 1.0)] * len(chemins)
    js = [assemblage._a_l_echelle(j, echelle) for j in jointures]
    recs = assemblage.recouvrements_retenus(js)
    sorties, tailles, bilan = [], [], []
    A = _lire(chemins[0], coupes[0], sens)
    tailles_h = [A.shape[1::-1]]
    sortie = dossier / "page-1.tif"; _ecrire(A, sortie, sens); sorties.append(sortie)
    for i in range(1, len(chemins)):
        etape(f"Ajustement du raccord {i} sur {len(chemins) - 1}")
        B = _lire(chemins[i], coupes[i], sens)
        tailles_h.append(B.shape[1::-1])
        pos = assemblage.positions(tailles_h, js[:i])
        ox, oy = pos[i][0] - pos[i - 1][0], pos[i][1] - pos[i - 1][1]
        rec = recs[i - 1]
        xs = float(np.median(coutures[i - 1])) * echelle if coutures else rec / 2
        mesures, xs = mesurer(A, B, ox, oy, rec, xs) if rec > VIGNETTE else ([], int(xs))
        cx = cy = None
        if len(mesures) >= 3:
            ys = [m[0] for m in mesures]
            cx, cy = _ajuster(ys, [m[1] for m in mesures]), _ajuster(ys, [m[2] for m in mesures])
            if cx is not None or cy is not None:
                B = deformer(B, cx, cy, xs)
        bilan.append({"raccord": i, "mesures": len(mesures),
                      "dx": [round(float(m[1]), 1) for m in mesures][:3]})
        sortie = dossier / f"page-{i + 1}.tif"; _ecrire(B, sortie, sens); sorties.append(sortie)
        del A
        A = B
    del A
    tailles = [(h, w) if sens == "bas" else (w, h) for (w, h) in tailles_h]
    return sorties, tailles, bilan
