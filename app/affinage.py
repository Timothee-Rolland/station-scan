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


MARGE = 80          # papier gardé autour de la coupe pendant la déformation


def _lire(chemin, coupe, sens, marge=0):
    """Page recadrée (repère horizontal), avec `marge` px de plus en haut et en bas quand l'image
    en a : la déformation y puise au lieu d'étirer le bord. Renvoie (image, marge haut, marge bas)."""
    import cv2
    img = cv2.imread(str(chemin), cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    x0, y0, x1, y1 = assemblage._boite_coupe((w, h), coupe, sens)
    if sens == "bas":
        m0, m1 = min(marge, x0), min(marge, w - x1)
        img = np.ascontiguousarray(img[y0:y1, x0 - m0:x1 + m1].transpose(1, 0, 2))
    else:
        m0, m1 = min(marge, y0), min(marge, h - y1)
        img = np.ascontiguousarray(img[y0 - m0:y1 + m1, x0:x1])
    return img, m0, m1


def _ecrire(img, chemin, sens):
    import cv2
    if sens == "bas":
        img = np.ascontiguousarray(img.transpose(1, 0, 2))
    cv2.imwrite(str(chemin), img, [cv2.IMWRITE_TIFF_COMPRESSION, 1])   # sans compression : rapide


def _ajuster(ys, vals):
    """Écart en fonction de la hauteur, robuste aux faux recalages : polynôme de degré 0 à 2 pour
    écarter les mesures aberrantes, puis, avec assez de mesures, courbe par morceaux passant par
    les médianes de tranches (suit les bosses du papier). Renvoie une fonction, ou None."""
    ys, vals = np.asarray(ys, float), np.asarray(vals, float)
    coef, garde = _poly(ys, vals)
    if coef is None:
        return None
    if garde.sum() < 12:
        return lambda y: np.polyval(coef, y)
    yg, vg = ys[garde], vals[garde]
    bords = np.quantile(yg, np.linspace(0, 1, 7))
    cx, cv = [], []
    for a, b in zip(bords, bords[1:]):
        sel = (yg >= a) & (yg <= b)
        if sel.sum() >= 2:
            cx.append(float(np.median(yg[sel]))); cv.append(float(np.median(vg[sel])))
    if len(cx) < 3:
        return lambda y: np.polyval(coef, y)
    return lambda y: np.interp(y, cx, cv)


def _poly(ys, vals):
    garde = np.ones(len(ys), bool)
    coef = None
    for _ in range(3):
        n = int(garde.sum())
        if n < 3:
            return None, garde
        deg = 2 if n >= 15 else (1 if n >= 6 else 0)
        coef = np.polyfit(ys[garde], vals[garde], deg)
        res = np.abs(np.polyval(coef, ys) - vals)
        seuil = max(2.0, 2.5 * float(np.median(res[garde])) * 1.4826)
        nouveau = res <= seuil
        if (nouveau == garde).all():
            break
        garde = nouveau
    return coef, garde


def mesurer(A, ax0, B, ox, oy, rec, xs):
    """Écarts (y, dx, dy) entre B et A le long de la couture d'abscisse xs (repère de B).
    A peut n'être qu'une bande de la page de gauche, commençant à l'abscisse ax0."""
    import cv2
    v, r = VIGNETTE // 2, RECHERCHE
    xs = int(min(max(xs, v), max(v, rec - v)))
    ga = cv2.cvtColor(A, cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(np.ascontiguousarray(B[:, :xs + v + 1]), cv2.COLOR_BGR2GRAY)
    ox -= ax0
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


def deformer(B, fx, fy, xs, m0=0):
    """Déplace le bord gauche de B de (fx(y), fy(y)), amorti à partir de la couture. Les lignes
    sont celles de la page recadrée (B peut avoir m0 lignes de marge en haut). Par bandes de
    512 lignes pour ménager la mémoire ; hors de l'image, du fond clair plutôt qu'un bord étiré."""
    import cv2
    h, w = B.shape[:2]
    larg = min(w, xs + AMORTI)
    xx = np.arange(larg, dtype=np.float32)
    poids = np.where(xx <= xs, 1.0, 0.5 * (1 + np.cos(np.pi * np.clip((xx - xs) / AMORTI, 0, 1)))).astype(np.float32)
    source = B[:, :larg].copy()
    for y0 in range(0, h, 512):
        ys = np.arange(y0, min(h, y0 + 512), dtype=np.float32)
        dx = (np.asarray(fx(ys - m0), np.float32) if fx else np.zeros(len(ys), np.float32))
        dy = (np.asarray(fy(ys - m0), np.float32) if fy else np.zeros(len(ys), np.float32))
        map_x = xx[None, :] - dx[:, None] * poids[None, :]
        map_y = ys[:, None] - dy[:, None] * poids[None, :]
        B[y0:y0 + len(ys), :larg] = cv2.remap(source, map_x, map_y, cv2.INTER_CUBIC,
                                              borderMode=cv2.BORDER_CONSTANT,
                                              borderValue=tuple(int(c) for c in assemblage.FOND[::-1]))
    del source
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
    sorties, bilan = [], []
    v, r = VIGNETTE // 2, RECHERCHE

    def bande_droite(img, i):
        """Ce qui sert de la page i au raccord suivant : sa bande de droite seulement."""
        if i >= len(recs):
            return None, 0
        x0 = max(0, img.shape[1] - recs[i] - v - r - 2)
        return np.ascontiguousarray(img[:, x0:]), x0

    page, _, _ = _lire(chemins[0], coupes[0], sens)
    tailles_h = [page.shape[1::-1]]
    sortie = dossier / "page-1.tif"; _ecrire(page, sortie, sens); sorties.append(sortie)
    A, ax0 = bande_droite(page, 0)
    del page
    for i in range(1, len(chemins)):
        etape(f"Ajustement du raccord {i} sur {len(chemins) - 1}")
        B, m0, m1 = _lire(chemins[i], coupes[i], sens, MARGE)
        hb = B.shape[0] - m0 - m1
        tailles_h.append((B.shape[1], hb))
        pos = assemblage.positions(tailles_h, js[:i])
        ox, oy = pos[i][0] - pos[i - 1][0], pos[i][1] - pos[i - 1][1]
        rec = recs[i - 1]
        xs = float(np.median(coutures[i - 1])) * echelle if coutures else rec / 2
        coeur = B[m0:m0 + hb]
        mesures, xs = mesurer(A, ax0, coeur, ox, oy, rec, xs) if rec > VIGNETTE else ([], int(xs))
        del coeur
        if len(mesures) >= 3:
            ys = [m[0] for m in mesures]
            fx, fy = _ajuster(ys, [m[1] for m in mesures]), _ajuster(ys, [m[2] for m in mesures])
            if fx or fy:
                B = deformer(B, fx, fy, xs, m0)
        bilan.append({"raccord": i, "mesures": len(mesures)})
        B = np.ascontiguousarray(B[m0:m0 + hb])
        sortie = dossier / f"page-{i + 1}.tif"; _ecrire(B, sortie, sens); sorties.append(sortie)
        A, ax0 = bande_droite(B, i)
        del B
    tailles = [(h, w) if sens == "bas" else (w, h) for (w, h) in tailles_h]
    return sorties, tailles, bilan
