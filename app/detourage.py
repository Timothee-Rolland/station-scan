"""Détourage : le contour exact du papier sur un scan à fond noir (capot ouvert ou feuille noire).

Le bord d'une feuille n'est ni droit ni parallèle : il ondule, fait une pointe à chaque pli, et la
peinture le touche souvent. Un recadrage droit mange donc du dessin d'un côté et laisse du noir de
l'autre. Ici chaque côté est suivi colonne par colonne, sur le scan brut, puis nettoyé :
  - doigts qui tiennent la feuille, poussières : colonnes ignorées, bord interpolé ;
  - peinture presque noire au ras du bord : encoche rebouchée si ce n'est pas du fond ;
  - couverture noire d'un carnet autour de la feuille : exclue, coins arrondis suivis.

Un contour tient en quatre courbes (en px du scan brut) : pas de masque pleine page en mémoire.
Sans fond noir (capot blanc), ou si un côté n'est pas sûr, `contour` renvoie None : l'appelant
garde alors le cadrage rectangulaire."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger("station")

SEUIL = 24          # fond noir du scanner : 3 à 8, poussières et bruit jusqu'à 20
LUMIERE_COUVERTURE = 62  # une couverture noire scannée : 40 à 55 ; une peinture brun-gris : 65 et plus
TEINTE_COUVERTURE = 7  # écart de couleur d'une couverture noire (une peinture sombre est teintée)
TEINTE = 12         # écart entre couleurs au-delà duquel un pixel sombre est de la peinture
REDUIT = 4          # première passe sur une image 4 fois plus petite
IGNORE = 12         # px au bord du scan (liseré clair du capteur)
BORD_RETRAIT_PX = 1.0     # le bord de l'image est pris à cette distance à l'intérieur du papier
BORD_FONDU_PX = 5.0       # largeur de l'adouci semi-transparent, centré sur ce bord
BORD_COULEUR_PX = 4.0     # plus près du bord, la couleur est reprise à cette distance dans le papier :
                          # jamais de noir du scanner dans l'adouci
COTES = ("haut", "bas", "gauche", "droite")


@dataclass
class Contour:
    """Bords du papier : haut[x], bas[x], gauche[y], droite[y] ; `visibles` : côtés où le bord de la
    feuille est sur le scan (les autres dépassent de la vitre)."""
    haut: np.ndarray
    bas: np.ndarray
    gauche: np.ndarray
    droite: np.ndarray
    visibles: tuple
    couverture: bool = False

    def alpha(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """Opacité (0 à 1) aux points (x, y) du scan brut : adoucie au bord de la feuille, en pente
        douce (aucun effet là où le papier dépasse de la vitre, le raccord s'en charge)."""
        xi = np.clip(np.rint(x), 0, len(self.haut) - 1).astype(np.int32)
        yi = np.clip(np.rint(y), 0, len(self.gauche) - 1).astype(np.int32)
        d = np.minimum(y - self.haut[xi], self.bas[xi] - y)
        np.minimum(d, x - self.gauche[yi], out=d)
        np.minimum(d, self.droite[yi] - x, out=d)
        u = np.clip((d - BORD_RETRAIT_PX) / BORD_FONDU_PX + 0.5, 0, 1)
        return (u * u * (3 - 2 * u)).astype(np.float32)

    def rentrer(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Où lire la couleur du point (x, y) : sur place dans le papier, ou juste à l'intérieur du
        bord pour les points de l'adouci."""
        m = BORD_COULEUR_PX
        xi = np.clip(np.rint(x), 0, len(self.haut) - 1).astype(np.int32)
        ry = np.clip(y, self.haut[xi] + m, self.bas[xi] - m)
        yi = np.clip(np.rint(ry), 0, len(self.gauche) - 1).astype(np.int32)
        rx = np.clip(x, self.gauche[yi] + m, self.droite[yi] - m)
        return rx.astype(np.float32), ry.astype(np.float32)

    def points(self, pas: int = 40) -> np.ndarray:
        """Points du pourtour (x, y), pour en tirer la boîte du papier dans un autre repère."""
        W, H = len(self.haut), len(self.gauche)
        xs, ys = np.arange(0, W, pas), np.arange(0, H, pas)
        p = np.concatenate([np.stack([xs, self.haut[xs]], 1), np.stack([xs, self.bas[xs]], 1),
                            np.stack([self.gauche[ys], ys], 1), np.stack([self.droite[ys], ys], 1)])
        d = np.minimum.reduce([p[:, 1] - np.interp(p[:, 0], np.arange(W), self.haut),
                               np.interp(p[:, 0], np.arange(W), self.bas) - p[:, 1],
                               p[:, 0] - np.interp(p[:, 1], np.arange(H), self.gauche),
                               np.interp(p[:, 1], np.arange(H), self.droite) - p[:, 0]])
        return p[d > -2]

    def pente(self, cote: str) -> float | None:
        """Pente moyenne d'un côté visible (px par px), None sinon."""
        if cote not in self.visibles:
            return None
        v = getattr(self, cote)
        a, b = ((self.gauche.min(), self.droite.max()) if cote in ("haut", "bas")
                else (self.haut.min(), self.bas.max()))
        i = np.arange(int(max(0, a) + 0.05 * (b - a)), int(min(len(v), b) - 0.05 * (b - a)), 20)
        return float(np.polyfit(i, v[i], 1)[0]) if len(i) > 10 else None


def _vue(img: np.ndarray, cote: str) -> np.ndarray:
    """Le scan retourné pour que le côté voulu soit en haut (simple vue, sans copie)."""
    return {"haut": img, "bas": img[::-1], "gauche": img.transpose(1, 0, 2),
            "droite": img[:, ::-1].transpose(1, 0, 2)}[cote]


def _clair(px: np.ndarray, strict: bool) -> np.ndarray:
    m = px.max(-1)
    if not strict:      # une peinture presque noire garde une teinte ; le fond du scanner est neutre
        return (m > SEUIL) | ((m > 15) & (m - px.min(-1) >= TEINTE))
    return (m > 95) | (m.astype(np.int16) - px.min(-1) > 38)     # ni fond, ni couverture noire


def _premier(clair: np.ndarray, n: int) -> np.ndarray:
    """Par colonne, première ligne où `n` px d'affilée sont clairs (à 1/10 près) ; NaN si aucune."""
    c = np.cumsum(np.vstack([np.zeros((1, clair.shape[1]), np.int32), clair.astype(np.int32)]), axis=0,
                  dtype=np.int32)
    ok = (c[n:] - c[:-n]) >= max(1, n - max(0, n // 10))
    r = ok.argmax(0).astype(np.float32)
    r[~ok.any(0)] = np.nan
    return r


def _mediane(v: np.ndarray, k: int, pas: int = 4) -> np.ndarray:
    """Médiane glissante qui ignore les trous."""
    k = min(k | 1, (len(v) - 1) | 1)
    z = np.pad(v, k // 2, mode="edge")
    f = np.lib.stride_tricks.sliding_window_view(z, k)[:, ::max(1, min(pas, k // 6))]
    out = np.empty(len(v), np.float32)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for i in range(0, len(v), 1024):
            out[i:i + 1024] = np.nanmedian(f[i:i + 1024], axis=1)
    return out


def _combler(v: np.ndarray) -> np.ndarray:
    k = np.flatnonzero(~np.isnan(v))
    return np.interp(np.arange(len(v)), k, v[k]).astype(np.float32) if len(k) else v


def _dilater(masque: np.ndarray, n: int) -> np.ndarray:
    return np.convolve(masque.astype(np.float32), np.ones(2 * n + 1), "same") > 0.5


def _droite_robuste(v: np.ndarray, tol: float) -> tuple[np.ndarray, float]:
    """Droite qui passe par le plus de points ; et la part de points qui la suivent."""
    xs = np.flatnonzero(~np.isnan(v))
    ys = v[xs]
    rng = np.random.default_rng(1)
    ecart_min = 0.25 * (xs[-1] - xs[0])
    meilleur, P = -1, (0.0, float(np.median(ys)))
    for i, j in rng.integers(0, len(xs), (500, 2)):
        if abs(int(xs[i]) - int(xs[j])) < ecart_min:
            continue
        p = (ys[j] - ys[i]) / (xs[j] - xs[i])
        if abs(p) > 0.4:
            continue
        n = int((np.abs(ys - (ys[i] + p * (xs - xs[i]))) < tol).sum())
        if n > meilleur:
            meilleur, P = n, (p, ys[i] - p * xs[i])
    return np.polyval(P, np.arange(len(v))).astype(np.float32), max(0, meilleur) / len(xs)


def _main_devant(v: np.ndarray, r: np.ndarray, k: float) -> bool:
    """Le côté touche la vitre sur une bonne part, mais à cause d'une main et non du papier : le reste du
    bord dessine une ligne droite, et ce qui la dépasse est nettement plus sombre que le papier."""
    colle = r <= max(1, 8 / k)
    libre = np.flatnonzero(~np.isnan(r) & ~colle & (r < 400 / k))
    if len(libre) < 0.15 * len(r) or len(libre) < 20:
        return False
    d, part = _droite_robuste(np.where(np.isin(np.arange(len(r)), libre), r, np.nan), 12 / k)
    x = np.flatnonzero(colle)
    if part < 0.55 or np.median(d[x]) < 40 / k or d[x].min() < 20 / k or d[x].max() > v.shape[0] - 80 / k:
        return False
    g = v.max(-1)
    lire = lambda y: g[np.clip(np.rint(y).astype(int), 0, len(g) - 1), x].astype(np.float32)
    avant = np.median([lire(d[x] * q) for q in (0.3, 0.5, 0.7)], axis=0)
    apres = np.median([lire(d[x] + q / k) for q in (20, 35, 50)], axis=0)
    papier = apres > 95                           # la main peut aussi dépasser au-dessus ou au-dessous du papier
    return papier.sum() > 0.05 * len(r) and float((avant < 0.75 * apres)[papier].mean()) > 0.8


def _grossier(petit: np.ndarray, cote: str, strict: bool, k: float, mains=None):
    """Bord approché (px de l'image réduite) : (courbe, part sûre, dépasse de la vitre ?, doigts).
    `mains` : doigts déjà repérés par le premier passage (le passage strict confond peinture et doigts)."""
    v = _vue(petit, cote)
    h = v.shape[0] * 7 // 10          # une petite feuille peut finir au-delà du milieu du scan
    e = max(1, round(IGNORE / k))
    r = _premier(_clair(v[e:h], strict), max(3, round(24 / k)))
    vus = ~np.isnan(r)
    if vus.sum() < 0.2 * len(r):
        return None, 0.0, False, None
    main = (r[vus] <= max(1, 8 / k)).mean() > 0.4
    if main and not _main_devant(v[e:h], r, k):
        return None, 1.0, True, None
    colle = r <= max(1, 8 / k)      # une main posée contre la vitre : elle ne doit pas attirer la droite
    r += e
    droite, _ = _droite_robuste(np.where(colle, np.nan, r) if colle.mean() > 0.05 else r, 40 / k)
    sur = np.abs(r - droite) < 70 / k
    if sur.sum() < 10:
        return None, 0.0, False, None
    # bosse vers le dehors : un doigt, même large d'un pouce (les plis font ± 20 px)
    if mains is None:
        ecart = np.where(sur, r - droite, np.nan)
        bosse = ecart < _combler(_mediane(ecart, round(3000 / k), 16)) - 25 / k
        doigts = bosse | (r < droite - 70 / k)
    else:
        doigts = bosse = mains
    sur &= ~bosse
    sure = sur | doigts
    if main:           # au bord de la main les points glissent vers elle ; derrière, le bord suit la pente
        sur &= ~_dilater(colle, round(160 / k)) | (np.abs(r - droite) < 12 / k)
        c = _combler(_mediane(np.where(sur, r - droite, np.nan), round(120 / k), 2)) + droite
    else:
        c = _combler(_mediane(np.where(sur, r, np.nan), round(120 / k), 2))
    return c, float(sure[vus].mean()), False, doigts


def _fin(img: np.ndarray, cote: str, courbe: np.ndarray, strict: bool, bouts, doigts: np.ndarray) -> np.ndarray:
    """Bord exact, sous le pixel, autour de la courbe approchée (px du scan brut, côté en haut)."""
    import cv2
    v = _vue(img, cote)
    H, W = v.shape[:2]
    R = 85
    c = R                                        # indice de la courbe dans les profils
    ii = np.arange(-R, 61)
    y0 = np.rint(courbe).astype(np.int32)
    lig = y0[:, None] + ii[None]
    Z = v[np.clip(lig, 0, H - 1), np.arange(W)[:, None]]     # un profil de ~150 px par colonne
    Z[lig < IGNORE] = 0
    g = Z.max(-1)
    doigt = cv2.dilate(doigts.astype(np.uint8)[None], np.ones((1, 121), np.uint8))[0] > 0
    if strict:
        clair = _clair(Z, True) | ((g > 40) & (g - Z.min(-1) >= 14))
        seuil = np.full(W, 95, np.float32)
    else:
        dehors = np.median(g[:, 5:30], axis=1)               # 80 à 55 px au-dehors : noir, sauf doigts
        doigt = cv2.dilate(((dehors > 30) | doigts).astype(np.uint8)[None], np.ones((1, 121), np.uint8))[0] > 0
        dedans = np.max([np.median(g[:, c + a:c + a + 16], axis=1) for a in (2, 14, 28)], axis=0)
        seuil = np.maximum(SEUIL - 4, 0.42 * dedans).astype(np.float32)
        clair = g > seuil[:, None]
        clair |= (dedans < 90)[:, None] & (g > 15) & (g - Z.min(-1) >= TEINTE)
    # de l'intérieur vers le dehors : départ à 30 px dans le papier (6 px clairs d'affilée), arrêt à
    # 3 px sombres d'affilée
    n = clair.shape[1]
    idx = np.arange(n)
    six = np.zeros_like(clair)
    six[:, :n - 5] = np.logical_and.reduce([clair[:, a:n - 5 + a] for a in range(6)])
    six[:, :c + 30] = False
    depart = np.where(six.any(1), six.argmax(1), -1)
    noir3 = np.zeros_like(clair)
    noir3[:, 3:] = ~(clair[:, 2:-1] | clair[:, 1:-2] | clair[:, :-3])
    noir3 &= idx[None] <= depart[:, None]
    k = n - 1 - noir3[:, ::-1].argmax(1)
    bon = noir3.any(1) & (depart >= 0) & (k < c + 30)
    k = np.where(bon, k, 4)
    x = np.arange(W)
    if not strict:
        # bande de peinture sombre entre du papier clair et le fond : le bord est plus loin
        noir2 = np.zeros_like(clair)
        noir2[:, 2:] = (g[:, 1:-1] <= 30) & (g[:, :-2] <= 30)
        noir2 &= idx[None] <= k[:, None]
        k2 = n - 1 - noir2[:, ::-1].argmax(1)
        loin = bon & noir2.any(1) & (k - k2 >= 5)
        # … sauf si elle est gris neutre : c'est un liseré de couverture ou d'ombre, à enlever
        cumul = np.cumsum(np.pad((g - Z.min(-1)).astype(np.float32), ((0, 0), (1, 0))), axis=1)
        teinte = (cumul[x, k] - cumul[x, np.minimum(k2 + 1, k)]) / np.maximum(k - k2 - 1, 1)
        teinte = _combler(_mediane(np.where(loin, teinte, np.nan), 61, 2))
        loin &= ~(teinte <= TEINTE_COUVERTURE)
        k = np.where(loin, k2, k)
        seuil = np.where(loin, 30, seuil)
    a, b = g[x, k].astype(np.float32), g[x, k - 1].astype(np.float32)
    sous = np.where(a > b, np.clip((a - seuil) / np.maximum(a - b, 1), 0, 1), 0)
    o = (y0 - R + k - sous).astype(np.float32)
    o[~bon | doigt] = np.nan
    if strict:                                   # le bord prévu fait foi là où la peinture est sombre
        o[np.abs(o - courbe) > 14] = np.nan

    gauche, droite = bouts                       # bouts visibles de la feuille : coins arrondis suivis
    coin = np.zeros(W, bool)
    for a0, b0 in ((gauche, gauche + 350) if gauche is not None else (0, 0),
                   (droite - 350, droite) if droite is not None else (0, 0)):
        a0, b0 = int(max(0, a0)), int(min(W, b0))
        if b0 - a0 < 20:
            continue
        coin[a0:b0] = True
        haut = max(IGNORE, int(y0[a0:b0].min()) - 60)
        coupe = v[haut:haut + 520, a0:b0]
        m = coupe.max(-1)
        r = _premier(_clair(coupe, strict) | (strict & (m > 40) & (m - coupe.min(-1) >= 14)), 24) + haut
        proche = (r > o[a0:b0] + 6) | np.isnan(o[a0:b0])
        o[a0:b0] = np.where(proche & ~doigt[a0:b0] & (r - y0[a0:b0] < 400), r, o[a0:b0])
    if np.isnan(o).all():
        return courbe.astype(np.float32)

    noyau = lambda t: np.ones((1, t), np.uint8)
    ferme = lambda m, t: -cv2.morphologyEx(np.pad(-m, 900, mode="reflect" if W > 900 else "edge")[None],
                                           cv2.MORPH_CLOSE, noyau(t))[0, 900:-900]
    if strict:
        brut = _combler(_mediane(o, 15, 1))      # marches des feuillets gardées telles quelles
        f = ferme(brut, 521)
        m = np.where(~coin & (brut - f >= 3), f, brut).astype(np.float32)
        m = np.where(coin, m, _remplir(m, ferme(brut, 721), v, doigt, True))
    else:
        tendance = _combler(_mediane(o, 401, 8))
        o = np.where(coin | (np.abs(o - tendance) < 9), o, np.nan)
        m = _combler(_mediane(o, 25, 1))
        m = np.where(coin, m, _remplir(m, ferme(m, 801), v, doigt, False)).astype(np.float32)
        m = _mediane(m, 41, 2)
    return cv2.GaussianBlur(m[None].astype(np.float32), (0, 0), 4)[0]


def _sous_la_main(v: np.ndarray, m: np.ndarray, doigt: np.ndarray) -> np.ndarray:
    """Là où une main est posée derrière le carnet, le bord est prolongé à l'aveugle (courbe `m`). La bande
    noire de la couverture reste pourtant visible entre la main et le papier : le bord est juste après."""
    import cv2
    H, W = v.shape[:2]
    large = cv2.dilate(doigt.astype(np.uint8)[None], np.ones((1, 301), np.uint8))[0] > 0
    X = np.flatnonzero(large)
    if len(X) < 100:
        return m
    prof = np.arange(-150, 262)
    lig = np.rint(m).astype(np.int32)[X, None] + prof[None]
    Z = cv2.blur(v[np.clip(lig, 0, H - 1), X[:, None]], (3, 9))
    Z[lig < IGNORE] = 0
    g, t = Z.max(-1).astype(np.int16), (Z.max(-1) - Z.min(-1)).astype(np.int16)
    bande = ((g >= 22) & (g < 90) & (t <= 11)).astype(np.int32)
    papier = ((g > 95) | (t >= 14)).astype(np.int32)
    cb, cp = (np.cumsum(np.pad(q, ((0, 0), (1, 0))), axis=1) for q in (bande, papier))
    i = np.arange(14, len(prof) - 14)             # i : 14 px de bande avant, 14 px de papier après
    main = (t >= 14) & (g > 40)                   # et de la peau dans les 110 px avant (la bande est étroite)
    cm = np.cumsum(np.pad(main.astype(np.int32), ((0, 0), (1, 0))), axis=1)
    ok = ((cb[:, i] - cb[:, i - 14] >= 11) & (cp[:, i + 14] - cp[:, i] >= 12) & (bande[:, i] == 0)
          & (cm[:, i - 14] - cm[:, np.maximum(i - 110, 0)] >= 6))
    y = np.where(ok.any(1), m[X] + prof[i[ok.argmax(1)]], np.nan).astype(np.float32)
    if np.isfinite(y).mean() < 0.3:
        return m
    trace = np.full(W, np.nan, np.float32)
    trace[X] = y
    lisse = _mediane(trace, 161, 4)
    trace = np.where(np.abs(trace - lisse) < 12, trace, np.nan)
    sortie = m.copy()
    n, zones = cv2.connectedComponents(large.astype(np.uint8)[None])
    for z in range(1, n):                         # une main à la fois
        q = np.flatnonzero(zones[0] == z)
        a, b = q[0], q[-1] + 1
        t = trace[a:b]
        vus = np.flatnonzero(np.isfinite(t))
        if len(vus) < 0.5 * len(t):
            continue
        t = _mediane(_combler(t), 25, 1)
        # la trace rejoint le bord connu de part et d'autre ; sinon c'est un dessin sombre
        if (a > 400 and abs(np.median(t[:40]) - m[a]) > 15) or (b < W - 400 and abs(np.median(t[-40:]) - m[b - 1]) > 15):
            continue
        droit = t[max(0, 400 - a):min(len(t), W - 400 - a)]      # hors des coins arrondis : pas d'encoche
        if np.abs(np.diff(droit[::40])).max(initial=0) > 10:
            continue
        sortie[a:b] = t
    return sortie


def _eplucher(v: np.ndarray, m: np.ndarray) -> np.ndarray:
    """Fin liseré de couverture resté au ras du bord : sombre et gris neutre, devant du papier clair ou
    de la peinture teintée. Le bord avance d'autant (22 px au plus)."""
    import cv2
    H, W = v.shape[:2]
    prof = np.arange(0, 36)
    lig = np.clip(np.ceil(m).astype(np.int32)[:, None] + prof[None], 0, H - 1)
    Z = cv2.blur(v[lig, np.arange(W)[:, None]], (1, 41))      # moyenne le long du bord : efface les fils
    g, t = Z.max(-1).astype(np.int16), (Z.max(-1) - Z.min(-1)).astype(np.int16)
    n = np.cumprod((g < 85) & (t <= 9), axis=1).sum(1)
    dedans = np.minimum(n[:, None] + np.arange(4, 12)[None], len(prof) - 1)
    x = np.arange(W)[:, None]
    vrai = (n >= 2) & (n <= 22) & ((np.median(g[x, dedans], 1) > 95) | (np.median(t[x, dedans], 1) >= 14))
    n = _combler(_mediane(np.where(vrai, n, np.where(n < 2, 0, np.nan)), 61, 2))
    return m + cv2.GaussianBlur(np.nan_to_num(n)[None].astype(np.float32), (0, 0), 6)[0]


def _remplir(m, f, v, doigt, couverture):
    """Encoche (bord `m` en retrait de son enveloppe `f`) rebouchée seulement si c'est de la
    peinture sombre : pas de vraie marche de clarté au bord trouvé, et plus clair que le fond."""
    import cv2
    ok = np.zeros(len(m), np.uint8)
    for X in np.flatnonzero((m - f > 4) & ~doigt):
        x0, x1 = max(0, X - 8), X + 9
        y = int(m[X])
        zone = v[max(0, int(f[X]) + 2):y - 1, x0:x1].reshape(-1, 3)
        dedans, dehors = v[y + 3:y + 10, x0:x1], v[max(0, y - 5):y - 1, x0:x1]
        if not len(zone) or not dedans.size or not dehors.size:
            continue
        if np.median(dehors.max(-1)) < 0.6 * np.median(dedans.max(-1)):
            continue
        q = zone.max(-1).astype(np.int16)
        ok[X] = (np.median(q) > 15 and np.percentile(q, 25) > 11
                 and (not couverture or np.median(q - zone.min(-1)) > 12))
    ok = cv2.morphologyEx(ok[None], cv2.MORPH_OPEN, np.ones((1, 25), np.uint8))
    ok = cv2.morphologyEx(ok, cv2.MORPH_CLOSE, np.ones((1, 61), np.uint8))[0] > 0
    return np.where(ok, np.minimum(m, f), m).astype(np.float32)


def _bande_peinte(v: np.ndarray, dehors: np.ndarray, dedans: np.ndarray) -> np.ndarray:
    """Par colonne : la bande que la passe « couverture » retirerait (entre le bord large et le bord
    strict) est-elle de la peinture ? Elle est alors sombre et nettement teintée ; une couverture reste grise, la tranche des autres pages est claire."""
    H, W = v.shape[:2]
    prof = np.arange(0, 40)
    lig = np.clip(np.rint(dehors).astype(np.int32)[:, None] + 2 + prof[None], 0, H - 1)
    Z = v[lig, np.arange(W)[:, None]].astype(np.int16)
    dans = prof[None] < (dedans - dehors - 3)[:, None]
    g = np.where(dans, Z.max(-1), np.nan)
    t = np.where(dans, Z.max(-1) - Z.min(-1), np.nan)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        gm, tm = np.nanmedian(g, 1), np.nanmedian(t, 1)
    peinte = np.where(dans.sum(1) >= 3, (tm >= TEINTE + 2) & (gm > 25) & (gm < 120), np.nan)
    return _combler(_mediane(peinte, 61, 2)) > 0.5


def _peinture_au_bord(v: np.ndarray, courbe: np.ndarray, doigts: np.ndarray) -> np.ndarray:
    """Une peinture sombre (brun, gris) qui touche le bord : le seuil relatif au papier blanc voisin la
    prend pour le fond et le bord y fait une encoche. Le fond du scanner reste presque noir (≤ 10),
    la peinture bien au-dessus : là où le bord recule derrière la ligne du papier et où tout l'écart
    est de la matière, le bord revient sur la matière."""
    H, W = v.shape[:2]
    if W < 1000:
        return courbe
    base = _combler(_mediane(courbe, 3001, 64))          # ligne du papier, au-dessus des encoches
    recul = courbe - base
    if recul.max() < 6:
        return courbe
    ii = np.arange(-90, 4)
    lig = np.rint(base)[:, None] + ii[None]
    g = v[np.clip(lig, 0, H - 1).astype(np.int32), np.arange(W)[:, None]].max(-1).astype(np.float32)
    fond = np.median(g[:, :20], axis=1)                  # 90 à 70 px au-dehors de la ligne
    seuil = np.maximum(SEUIL + 6, fond + 25)
    mat = g > seuil[:, None]
    n = len(ii)
    quatre = np.zeros_like(mat)
    quatre[:, :n - 3] = mat[:, :-3] & mat[:, 1:-2] & mat[:, 2:-1] & mat[:, 3:]
    debut = np.where(quatre.any(1), quatre.argmax(1), n).astype(np.float32)   # premier px de matière
    # demi-hauteur entre fond et matière pour le sous-pixel
    j = np.clip(debut.astype(int), 1, n - 1)
    a, b = g[np.arange(W), j - 1], g[np.arange(W), j]
    mi = (fond + np.minimum(b, 80)) / 2
    neuf = lig[:, 0] + debut - np.clip((b - mi) / np.maximum(b - a, 1), 0, 1)
    # toute la bande entre ce début et l'ancien bord doit être de la matière
    k = np.clip(np.rint(courbe - lig[:, 0]).astype(int), 0, n - 1)
    cum = np.cumsum(np.c_[np.zeros(W), ~mat], axis=1)
    trou = cum[np.arange(W), k] - cum[np.arange(W), np.minimum(j, k)]
    ok = (debut < n) & (trou <= 1) & (neuf < courbe - 3) & (neuf > base - 6) & (fond < 20)
    ok &= ~np.convolve(doigts.astype(np.float32), np.ones(241), "same").astype(bool)
    ok = np.convolve(ok.astype(np.float32), np.ones(31) / 31, "same") > 0.6    # pas de colonnes isolées
    return np.where(ok, np.minimum(courbe, neuf + 0.5), courbe).astype(np.float32)


def contour(img: np.ndarray, taille: tuple[int, int] | None = None, exact: bool = True) -> Contour | None:
    """Contour du papier sur un scan (tableau H×L×3, ordre des couleurs indifférent).

    `taille` : (largeur, hauteur) du scan complet quand `img` est une version réduite ; le contour
    est toujours rendu en px du scan complet. `exact=False` : première passe seulement (aperçus)."""
    try:
        import cv2
    except ImportError:
        return None
    h, w = img.shape[:2]
    W, H = taille or (w, h)
    e = max(1.0, max(W, H) / 10000) * REDUIT if max(W, H) > 2400 else 1.0
    petit = img if W / w >= e else cv2.resize(img, (max(1, round(W / e)), max(1, round(H / e))),
                                              interpolation=cv2.INTER_AREA)
    k = W / petit.shape[1]
    grossiers = {c: _grossier(petit, c, False, k) for c in COTES}
    visibles = [c for c in COTES if grossiers[c][0] is not None]
    for c in COTES:
        if c not in visibles and not grossiers[c][2]:
            return None                                   # ni bord trouvé, ni papier jusqu'à la vitre
    if not visibles:
        return None                                       # capot clair : pas de fond noir
    # couverture noire d'un carnet : une bande gris neutre, de largeur presque constante, entre le fond
    # et le papier. Sa largeur est mesurée là où elle est nette et prolongée ailleurs : une peinture très
    # sombre forme la même bande, mais teintée ou bien plus large.
    couvertures = {}
    for c in visibles:
        simple, strict = grossiers[c], _grossier(petit, c, True, k, grossiers[c][3])
        if strict[0] is None:
            continue
        ecart = (strict[0] - simple[0]) * k
        bande = np.flatnonzero((ecart > 15) & (ecart < 110) & ~simple[3])
        milieu = np.rint((strict[0] + simple[0]) / 2).astype(int)[bande]
        px = _vue(petit, c)[np.clip(milieu, 0, None), bande].astype(np.int16)
        gris = (px.max(-1) - px.min(-1)) <= TEINTE_COUVERTURE
        neutre = bande[gris]
        if len(neutre) < 0.03 * len(ecart):
            continue
        if np.median(px.max(-1)[gris]) > LUMIERE_COUVERTURE:
            continue                    # brun-gris plus clair que le noir d'une couverture : de la peinture
        largeur = np.where(np.abs(ecart) <= 15, np.maximum(ecart, 0), np.nan)
        largeur[neutre] = ecart[neutre]
        largeur[simple[3]] = np.nan
        couvertures[c] = _combler(_mediane(largeur, round(700 / k), 4))
    if any(grossiers[c][1] < 0.55 for c in visibles):
        log.info("détourage : bord de la feuille pas sûr (%s)",
                 {c: round(grossiers[c][1], 2) for c in visibles})
        return None

    def agrandir(c, v):
        n = W if c in ("haut", "bas") else H
        return np.interp((np.arange(n) + 0.5) / k - 0.5, np.arange(len(v)), v).astype(np.float32) * k

    cotes = {c: agrandir(c, grossiers[c][0]) for c in visibles}
    if exact and taille is None:
        milieu = {c: float(np.median(v)) for c, v in cotes.items()}
        def bouts(c):
            a, b = ("gauche", "droite") if c in ("haut", "bas") else ("haut", "bas")
            n = W if c in ("haut", "bas") else H
            return (milieu.get(a), n - 1 - milieu[b] if b in milieu else None)
        def doigts(c):
            d = grossiers[c][3]
            n = W if c in ("haut", "bas") else H
            return d[np.clip((np.arange(n) / k).astype(int), 0, len(d) - 1)]
        calcul = lambda c, v, strict: _fin(img, c, v, strict, bouts(c), doigts(c))
    else:
        calcul = lambda c, v, strict: v + k / 2
    fins = {c: calcul(c, v, False) for c, v in cotes.items()}
    for c, largeur in couvertures.items():
        l = agrandir(c, largeur / k)
        strict = calcul(c, cotes[c] + l, True)
        large = l > 8
        if exact and taille is None:
            large &= ~_bande_peinte(_vue(img, c), fins[c], strict)
        part = cv2.GaussianBlur(large.astype(np.float32)[None], (0, 0), 25)[0]
        fins[c] = fins[c] * (1 - part) + strict * part
    if exact and taille is None:                 # peinture sombre au ras du bord (hors couverture)
        fins = {c: v if c in couvertures else _peinture_au_bord(_vue(img, c), v, doigts(c))
                for c, v in fins.items()}
    if couvertures and exact and taille is None:
        fins = {c: _eplucher(_vue(img, c), _sous_la_main(_vue(img, c), v, doigts(c))) for c, v in fins.items()}
    cotes = fins
    limites = {}
    for c in COTES:
        n, autre = (W, H) if c in ("haut", "bas") else (H, W)
        v = cotes.get(c)
        if v is None:
            v = np.full(n, IGNORE, np.float32)
        limites[c] = v if c in ("haut", "gauche") else autre - 1 - v
    return Contour(**limites, visibles=tuple(visibles), couverture=bool(couvertures))
