"""Assemblage des œuvres scannées en plusieurs parties (leporellos, grands formats).

Un scanner ne déforme pas l'image : entre deux parties voisines, il n'y a qu'un décalage à trouver
dans la zone commune. On le cherche par corrélation de phase sur les aperçus (≈ 200 dpi, rapide),
puis on le reporte en pleine définition. Les parties sont raccordées avec un fondu sur la jointure.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

CHEVAUCHEMENT_MAX = 0.6   # fraction de la plus petite largeur
SCORE_MIN = 0.6           # en dessous, le raccord n'est pas fiable
FOND = (250, 250, 248)


@dataclass
class Jointure:
    recouvrement: int   # largeur commune, en px de l'image de travail
    dy: int             # décalage vertical de la partie suivante
    score: float        # ressemblance dans la zone commune (0 à 1)

    @property
    def fiable(self) -> bool:
        return self.score >= SCORE_MIN


def _gris(img: Image.Image) -> np.ndarray:
    # Les contours plutôt que les couleurs : plus robuste aux petites différences d'exposition
    g = img.convert("L").filter(ImageFilter.GaussianBlur(1)).filter(ImageFilter.FIND_EDGES)
    return np.asarray(g, dtype=np.float32)


def _lisse(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L").filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float32)


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean(); b = b - b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 1e-6 else 0.0


def _bande(a: np.ndarray, h: int) -> np.ndarray:
    out = np.zeros((h, a.shape[1]), dtype=np.float32)
    out[: min(h, a.shape[0])] = a[:h]
    return out


def trouver_jointure(gauche: Image.Image, droite: Image.Image) -> Jointure:
    """Décalage de `droite` par rapport à `gauche` (même résolution, posées de gauche à droite)."""
    A, B = _gris(gauche), _gris(droite)
    LA, LB = _lisse(gauche), _lisse(droite)   # pour juger la ressemblance
    S = int(min(A.shape[1], B.shape[1]) * CHEVAUCHEMENT_MAX)
    H = max(A.shape[0], B.shape[0])
    a = _bande(A[:, -S:], H)
    b = _bande(B[:, :S], H)
    fen = np.outer(np.hanning(H), np.hanning(S)).astype(np.float32)
    Fa, Fb = np.fft.rfft2(a * fen), np.fft.rfft2(b * fen)
    r = Fa * np.conj(Fb)
    r /= np.abs(r) + 1e-6
    corr = np.fft.irfft2(r, s=(H, S))
    # Plusieurs pics candidats, vérifiés un par un dans l'image réelle
    meilleurs = np.argsort(corr.ravel())[::-1][:8]
    best = Jointure(0, 0, -1.0)
    for idx in meilleurs:
        dy, dx = np.unravel_index(idx, corr.shape)
        dy = dy - H if dy > H // 2 else dy
        recouvrement = S - int(dx)          # le pic se trouve à S - recouvrement
        if recouvrement < 10:
            continue
        # zone commune : A[:, -rec:] et B[:, :rec], B décalé de dy
        ya0, yb0 = max(0, dy), max(0, -dy)
        h = min(A.shape[0] - ya0, B.shape[0] - yb0)
        if h < 20:
            continue
        sc = _ncc(LA[ya0:ya0 + h, -recouvrement:], LB[yb0:yb0 + h, :recouvrement])
        if sc > best.score:
            best = Jointure(int(recouvrement), int(dy), round(sc, 3))
    return best


def positions(tailles: list[tuple[int, int]], jointures: list[Jointure]) -> list[tuple[int, int]]:
    """Coin haut-gauche de chaque partie dans l'image assemblée."""
    pos = [(0, 0)]
    for (w, _), j in zip(tailles, jointures):
        x, y = pos[-1]
        rec = j.recouvrement if j.fiable else 0   # raccord douteux : côte à côte, sans chevauchement
        dy = j.dy if j.fiable else 0
        pos.append((x + w - rec, y + dy))
    y_min = min(y for _, y in pos)
    return [(x, y - y_min) for x, y in pos]


def composer(parties: list[Image.Image], pos: list[tuple[int, int]], recouvrements: list[int]) -> Image.Image:
    """Colle les parties, avec un fondu linéaire sur chaque zone commune."""
    W = max(x + p.width for p, (x, _) in zip(parties, pos))
    H = max(y + p.height for p, (_, y) in zip(parties, pos))
    toile = Image.new("RGB", (W, H), FOND)
    for i, (p, xy) in enumerate(zip(parties, pos)):
        rec = recouvrements[i - 1] if i > 0 else 0
        if rec > 0:
            rampe = np.ones(p.width, dtype=np.float32) * 255
            rampe[:rec] = np.linspace(0, 255, rec)
            masque = Image.fromarray(np.tile(rampe.astype(np.uint8), (p.height, 1)), "L")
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
              sens: str = "droite") -> Image.Image:
    """Assemble en pleine définition. `echelles[i]` = taille réelle / taille de l'aperçu de la partie i."""
    imgs = [_vers_horizontal(im, sens) for im in images]
    js = [Jointure(round(j.recouvrement * echelles[i + 1]), round(j.dy * echelles[i + 1]), j.score)
          for i, j in enumerate(jointures)]
    pos = positions([im.size for im in imgs], js)
    rec = [j.recouvrement if j.fiable else 0 for j in js]
    out = composer(imgs, pos, rec)
    return out.transpose(Image.Transpose.TRANSPOSE) if sens == "bas" else out
