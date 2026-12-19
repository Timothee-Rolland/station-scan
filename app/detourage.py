"""Détourage : le contour exact du papier sur un scan à fond noir (capot ouvert ou feuille noire).

Le bord d'une feuille n'est ni droit ni parallèle : il ondule, fait une pointe à chaque pli, et la
peinture le touche souvent. Un recadrage droit mange donc du dessin d'un côté et laisse du noir de
l'autre. Ici chaque côté est suivi colonne par colonne, sur le scan brut, puis nettoyé :
  - seul le fond noir du scanner est enlevé : une peinture presque noire et la couverture d'un carnet
    restent ;
  - devant une main ou une manche, le bord suit la ligne nette du papier posé dessus.

Un contour tient en quatre courbes (en px du scan brut) : pas de masque pleine page en mémoire.
Sans fond noir (capot blanc), ou si un côté n'est pas sûr, `contour` renvoie None : l'appelant
garde alors le cadrage rectangulaire."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger("station")

SEUIL = 24          # fond noir du scanner : 3 à 8, poussières et bruit jusqu'à 20
TEINTE = 12         # écart entre couleurs au-delà duquel un pixel sombre est de la peinture
REDUIT = 4          # première passe sur une image 4 fois plus petite
IGNORE = 12         # px au bord du scan (liseré clair du capteur)
BORD_RETRAIT_PX = 2.5     # le bord de l'image est pris à cette distance à l'intérieur du papier
BORD_FONDU_PX = 5.0       # largeur de l'adouci semi-transparent, centré sur ce bord
BORD_COULEUR_PX = 5.0     # plus près du bord, la couleur est reprise à cette distance dans le papier :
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
    mains: dict | None = None      # par côté : (début, fin, netteté du bord derrière la main), en px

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


def _clair(px: np.ndarray) -> np.ndarray:
    m = px.max(-1)      # une peinture presque noire garde une teinte ; le fond du scanner est neutre
    return (m > SEUIL) | ((m > 15) & (m - px.min(-1) >= TEINTE))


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
    # les doigts inclinés à côté de la partie collée dépassent tous vers le dehors : ils ne comptent pas
    # contre la droite du bord, seuls les points en retrait la contredisent
    retrait = part / max(0.01, 1 - float((r[libre] < d[libre] - 12 / k).mean()))
    if (part < 0.55 and (part < 0.4 or retrait < 0.85)) or np.median(d[x]) < 40 / k or d[x].min() < 20 / k or d[x].max() > v.shape[0] - 80 / k:
        return False
    g = v.max(-1)
    lire = lambda y: g[np.clip(np.rint(y).astype(int), 0, len(g) - 1), x].astype(np.float32)
    avant = np.median([lire(d[x] * q) for q in (0.3, 0.5, 0.7)], axis=0)
    apres = np.median([lire(d[x] + q / k) for q in (20, 35, 50)], axis=0)
    papier = apres > 95                           # la main peut aussi dépasser au-dessus ou au-dessous du papier
    return papier.sum() > 0.05 * len(r) and float((avant < 0.75 * apres)[papier].mean()) > 0.8


def _grossier(petit: np.ndarray, cote: str, k: float):
    """Bord approché (px de l'image réduite) : (courbe, part sûre, dépasse de la vitre ?)."""
    v = _vue(petit, cote)
    h = v.shape[0] * 7 // 10          # une petite feuille peut finir au-delà du milieu du scan
    e = max(1, round(IGNORE / k))
    r = _premier(_clair(v[e:h]), max(3, round(24 / k)))
    vus = ~np.isnan(r)
    if vus.sum() < 0.2 * len(r):
        return None, 0.0, False
    main = (r[vus] <= max(1, 8 / k)).mean() > 0.4
    if main and not _main_devant(v[e:h], r, k):
        return None, 1.0, True
    colle = r <= max(1, 8 / k)      # une main posée contre la vitre : elle ne doit pas attirer la droite
    r += e
    droite, _ = _droite_robuste(np.where(colle, np.nan, r) if colle.mean() > 0.05 else r, 40 / k)
    sur = np.abs(r - droite) < 70 / k
    if sur.sum() < 10:
        return None, 0.0, False
    # bosse vers le dehors : un doigt, même large d'un pouce (les plis font ± 20 px)
    ecart = np.where(sur, r - droite, np.nan)
    bosse = ecart < _combler(_mediane(ecart, round(3000 / k), 16)) - 25 / k
    doigts = bosse | (r < droite - 70 / k)
    sur &= ~bosse
    sure = sur | doigts
    if main:           # au bord de la main les points glissent vers elle ; derrière, le bord suit la pente
        sur &= ~_dilater(colle, round(160 / k)) | (np.abs(r - droite) < 12 / k)
        c = _combler(_mediane(np.where(sur, r - droite, np.nan), round(120 / k), 2)) + droite
    else:
        c = _combler(_mediane(np.where(sur, r, np.nan), round(120 / k), 2))
    return c, float(sure[vus].mean()), False


BLOC = 8            # px : le bord est mesuré sur des moyennes de 8 colonnes (poussières et grain effacés)
DEHORS, DEDANS = 300, 420     # px étudiés de part et d'autre de la ligne du bord
SAILLIE = 75        # px : au-delà, ce qui dépasse de la ligne du bord est une main, pas du papier


def _plages(masque: np.ndarray) -> list[tuple[int, int]]:
    d = np.diff(np.concatenate([[0], masque.astype(np.int8), [0]]))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def _bande_moyenne(v: np.ndarray, ligne: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray, int]:
    """Bande du scan le long d'un côté, moyennée par blocs : (blocs × profondeur × 3, ligne de départ de
    chaque bloc, px par bloc)."""
    H, W = v.shape[:2]
    b = max(1, round(BLOC / k))
    n = W // b
    haut, prof = round(DEHORS / k), round((DEHORS + DEDANS) / k)
    y0 = np.rint(ligne[np.minimum(np.arange(n) * b + b // 2, W - 1)]).astype(np.int32) - haut
    out = np.empty((n, prof, 3), np.float32)
    bord = max(1, round(IGNORE / k))
    for i in range(0, n, 64):
        j = min(n, i + 64)
        lig = np.repeat(y0[i:j], b)[:, None] + np.arange(prof)[None]
        z = v[np.clip(lig, 0, H - 1), np.arange(i * b, j * b)[:, None]]
        z[(lig < bord) | (lig >= H)] = 0           # liseré clair du capteur
        out[i:j] = z.reshape(j - i, b, prof, 3).mean(1)
    cote = -(-(IGNORE + 4) // max(1, round(b * k)))      # même liseré sur les côtés
    out[:cote] = 0; out[n - cote:] = 0
    return out, y0, b


def _contraste(Z: np.ndarray, m: int) -> np.ndarray:
    """Écart de couleur entre les `m` px au-dedans et les `m` px au-dehors de chaque ligne (1 : franc)."""
    import cv2
    C = np.cumsum(np.pad(cv2.blur(Z, (1, 5)), ((0, 0), (1, 0), (0, 0))), axis=1)
    D = np.zeros(Z.shape[:2], np.float32)
    n = Z.shape[1]
    y = np.arange(m, n - m)
    D[:, y] = np.abs((C[:, y + m] - C[:, y]) - (C[:, y] - C[:, y - m])).max(-1) / m
    return np.minimum(D, 50) / 50 + D / 800          # la 2e part départage : le sommet, pas le plateau


# Devant une main, quand le bord est connu des deux côtés (couverture du carnet de part et d'autre) :
# la première ligne nette venue du dehors l'emporte sur une ligne plus franche plus loin dedans
# (la couverture sombre contre la main est moins contrastée que le papier blanc contre la couverture),
# et le bord ne s'écarte guère de la droite qui relie les deux bords connus.
MAIN_PREMIERE_LIGNE = 1.6    # poids d'une ligne nette déjà passée (0,6 avant : le papier gagnait)
MAIN_PENTE_MARGE = 0.05      # écart permis au milieu de la main, par bloc de distance (moins : coupe les plis)
MAIN_COUVERTURE = 0.4        # bonus d'une ligne peau teintée → matière sombre et neutre (couverture)
MAIN_APRES_COUVERTURE = 0.8  # malus d'un bord pris au-delà d'une couverture déjà passée
MAIN_CREUX = 41              # blocs : un creux plus court vers le dedans est comblé (la couverture continue)


def _derriere_la_main(Z, D, e, y0, a: int, z: int, fond: float, k: float, b: int) -> tuple[np.ndarray, float]:
    """Bord du papier devant une main, blocs [a, z) : une main est lisse, le papier posé dessus fait une
    ligne nette. Le chemin suit la première ligne nette venue du dehors, d'un bord connu à l'autre.
    Renvoie le bord (px depuis le haut de la bande) et sa netteté moyenne."""
    n, P = Z.shape[:2]
    Y = e + y0
    i = np.arange(a, z)
    g, d = np.arange(max(0, a - 190), a), np.arange(z, min(n, z + 190))
    g, d = g[np.isfinite(Y[g])], d[np.isfinite(Y[d])]
    def prolonge(q):
        c = np.polyfit(q, Y[q], 1) if len(q) > 40 else (np.polyfit(np.arange(n), y0, 1)[0], 0)
        pres = q[:8] if q[0] >= z else q[-8:]
        return np.median(Y[pres]) + c[0] * (i - np.median(pres))
    loin_g, loin_d = i - a + 1, z - i
    deux_bords = len(g) >= 4 and len(d) >= 4
    if deux_bords:
        ya, yb = float(np.median(Y[g[-6:]])), float(np.median(Y[d[:6]]))
        prevu = ya + (yb - ya) * loin_g / (z - a + 1)
        loin = np.minimum(loin_g, loin_d)
    elif len(g) >= 4:
        prevu, loin = prolonge(g), loin_g
    elif len(d) >= 4:
        prevu, loin = prolonge(d), loin_d
    else:
        prevu, loin = y0[i] + DEHORS / k, np.full(z - a, 999)
    prevu = prevu - y0[i]
    marge = np.minimum(60 / k, 6 / k + MAIN_PENTE_MARGE * loin * b)
    S = D[a:z]
    vif = Z[a:z].max(-1)
    teinte = vif - Z[a:z].min(-1)
    m6 = max(1, round(6 / k))
    y = np.arange(m6, P - m6)
    ct, cv = (np.cumsum(np.pad(q, ((0, 0), (1, 0))), axis=1) for q in (teinte, vif))
    t_dehors, t_dedans = (ct[:, y] - ct[:, y - m6]) / m6, (ct[:, y + m6] - ct[:, y]) / m6
    v_dedans = (cv[:, y + m6] - cv[:, y]) / m6
    couv = np.zeros_like(S)      # peau teintée au-dehors, matière sombre et neutre au-dedans
    couv[:, y] = (np.clip((t_dehors - t_dedans - 1) / 4, 0, 1) * np.clip(S[:, y] / 0.1, 0, 1)
                  * ((v_dedans > 22) & (v_dedans < 100) & (t_dedans < 12)))
    S = S + MAIN_COUVERTURE * couv
    pas10 = max(1, round(10 / k))
    lignes = np.arange(P, dtype=np.float32)[None]
    hors = np.abs(lignes - prevu[:, None]) > marge[:, None]
    dehors = np.maximum.accumulate(np.where(hors, 0, S), axis=1)
    avant = np.pad(dehors, ((0, 0), (pas10, 0)))[:, :P]
    cout = -(S - (MAIN_PREMIERE_LIGNE if deux_bords else 0.6) * np.maximum(0, avant - 0.2)) + 0.004 * k * np.abs(lignes - prevu[:, None])
    passee = np.maximum.accumulate(np.where(hors, 0, couv), axis=1)
    cout += MAIN_APRES_COUVERTURE * np.pad(passee, ((0, 0), (pas10, 0)))[:, :P]
    cout[hors] = 9
    pas = max(1, round(3 / k))
    cumul, choix = cout[0].copy(), np.zeros((z - a, P), np.int16)
    for t in range(1, z - a):
        q = np.stack([np.pad(cumul, pas, constant_values=1e9)[pas + s:pas + s + P] + 0.05 * k * abs(s)
                      for s in range(-pas, pas + 1)])
        m = q.argmin(0)
        choix[t] = m - pas
        cumul = cout[t] + q[m, np.arange(P)]
    y = int(cumul.argmin())
    out = np.empty(z - a, np.float32)
    for t in range(z - a - 1, -1, -1):
        out[t] = y
        y = min(P - 1, max(0, y + int(choix[t, y])))
    net = float(S[np.arange(z - a), out.astype(int)].mean())
    if z - a > 8:                # creux court vers le dedans : la couverture continue
        import cv2
        u = (out - prevu).astype(np.float32)
        o = cv2.morphologyEx(np.pad(u, MAIN_CREUX, mode="edge")[None], cv2.MORPH_OPEN,
                             np.ones((1, MAIN_CREUX), np.uint8))[0, MAIN_CREUX:-MAIN_CREUX]
        out = np.where(u - o > 6 / k, o + prevu, out).astype(np.float32)
    # entre la main et le papier, une ombre noire : le bord est après elle
    G = Z[a:z].max(-1)
    ombre = G < fond + 10
    for t in range(z - a):
        j = int(out[t]) + max(1, round(2 / k))
        f = j
        while f < P - 1 and f - j < 40 / k and ombre[t, f]:
            f += 1
        if f > j and f - j < 40 / k:
            out[t] = f
    return out, net


def _apres_le_jour(g: np.ndarray, r: np.ndarray, seuil: float, t: int, k: float) -> np.ndarray:
    """Par bloc, une main sombre commence à la ligne r : le bord de la première matière après le jour noir qui
    sépare cette main de la feuille (NaN s'il n'y a pas de jour)."""
    res = np.full(len(r), np.nan, np.float32)
    trou = max(1, round(3 / k))
    fin = g.shape[1] - t - trou
    for i in np.flatnonzero(np.nan_to_num(r, nan=1e6) < fin):
        noir = np.convolve(g[i, int(r[i]):fin + trou] < seuil, np.ones(trou), "valid") > trou - 0.5
        if noir.any():
            j = int(r[i]) + int(noir.argmax())
            res[i] = j + _premier(g[i, j:, None] > seuil, t)[0]
    return res


def _suivre(img: np.ndarray, cote: str, courbe: np.ndarray, k: float):
    """Bord exact d'un côté (px de l'image, côté en haut) à partir de la courbe approchée : la première
    matière venue du dehors. Tout ce qui n'est pas le fond noir du scanner est gardé : papier, peinture
    presque noire, couverture du carnet. Seule une main est écartée. Renvoie (bord, mains), chaque main
    étant (début, fin, netteté du bord derrière elle)."""
    import cv2
    v = _vue(img, cote)
    W = v.shape[1]
    ligne, _ = _droite_robuste(courbe[::max(1, round(16 / k))], 40 / k)
    ligne = np.interp(np.arange(W), np.arange(len(ligne)) * max(1, round(16 / k)), ligne)
    Z, y0, b = _bande_moyenne(v, ligne, k)
    n, P = Z.shape[:2]
    g = Z.max(-1)
    fond = float(np.percentile(g[:, round(60 / k):round(220 / k)][g[:, round(60 / k):round(220 / k)] > 0.5], 10)) \
        if (g[:, round(60 / k):round(220 / k)] > 0.5).any() else 3.0
    fond = min(fond, 12.0)
    seuil = max(14.0, fond + 9)
    t = max(3, round(16 / k))
    r = _premier((g > seuil).T, t)
    # le papier blanc éclaire un peu le fond autour de lui (halo en pente douce) : le bord est un vrai saut
    m = max(1, round(4 / k))
    C = np.cumsum(np.pad(g, ((0, 0), (1, 0))), axis=1)
    saut = np.zeros_like(g)
    y = np.arange(m, P - m)
    saut[:, y] = (C[:, y + m] - 2 * C[:, y] + C[:, y - m]) / m
    for i in np.flatnonzero(np.isfinite(r)):
        y = max(0, int(r[i]) - m)
        net = np.flatnonzero(saut[i, y:y + round(60 / k)] >= 8)
        if len(net):                                 # sommet de ce premier saut
            j = y + int(net[0])
            r[i] = j + int(saut[i, j:j + 2 * m].argmax())
    e = r.copy()
    haut = DEHORS / k
    # les mains : ce qui dépasse loin du bord, avec leurs flancs
    main = np.nan_to_num(r, nan=1e6) < haut - SAILLIE / k
    sombres = []                                    # mains loin de la vitre, très sombres mais brunes
    q = max(1, round(40 / k / b))
    if np.isfinite(np.where(main, np.nan, r)).sum() > 10:
        med = _combler(_mediane(np.where(main, np.nan, r), max(5, round(2400 / k / b)), 8))
        for a, z in _plages(np.nan_to_num(r, nan=1e6) < med - 10 / k):
            if not 100 / k < (z - a) * b < 2500 / k or (med[a:z] - r[a:z]).max() < 20 / k:
                continue
            c = np.median(np.concatenate([Z[i, int(r[i]) + 1:max(int(r[i]) + 2, int(med[i]) - 1)]
                                          for i in range(a, z)]), axis=0)
            if c[1] != np.median(c) or not 12 < c.max() < 45 or abs(float(c[2] - c[0])) < max(7, 0.45 * c.max()):
                continue
            apres = _apres_le_jour(g[a:z], r[a:z], seuil, t, k)
            if (np.abs(apres - med[a:z]) < 60 / k).mean() > 0.85:
                r[a:z] = e[a:z] = _combler(apres)
                main[a:z] = False
                sombres.append((a, z))
    for _ in range(2):                              # petite saillie à flancs raides et couleur de peau
        libre = np.where(main, np.nan, r)
        if np.isfinite(libre).sum() < 10:
            break
        med = _combler(_mediane(libre, max(5, round(2400 / k / b)), 8))
        for a, z in _plages(np.nan_to_num(libre, nan=1e6) < med - 10 / k):
            x = np.arange(a, z)
            zone = [Z[i, int(r[i]) + 1:max(int(r[i]) + 2, int(med[i]) - 1)] for i in x]
            c = np.median(np.concatenate(zone), axis=0)
            peau = (c.max() > 30 and c[1] == np.median(c) and abs(float(c[2] - c[0])) > 16
                    and (med[x] - r[x]).max() > 20 / k and z - a > 2)
            if peau and z - a < 2500 / k / b:
                main[a:z] = True
    libre = np.where(main, np.nan, r)                # poussière ou fibre collée à la vitre, au-dehors
    if np.isfinite(libre).sum() > 10:
        med = _combler(_mediane(libre, max(5, round(900 / k / b)), 4))
        for a, z in _plages(np.nan_to_num(libre, nan=1e6) < med - 8 / k):
            if (z - a) * b < 250 / k and a > 0 and z < n and r[a - 1] - r[a] > 5 / k and r[z] - r[z - 1] > 5 / k:
                r[a:z] = e[a:z] = np.nan
    for a, z in _plages(main):
        for sens in (-1, 1):                        # le flanc de la main : pente raide
            i = a - 1 if sens < 0 else z
            while 0 <= i < n and 0 <= i + sens * q < n and (
                    np.isnan(r[i]) or np.isnan(r[i + sens * q]) or abs(r[i + sens * q] - r[i]) > 5 / k):
                main[i] = True
                i += sens
            bout = slice(max(0, i - q + 1), i + 1) if sens < 0 else slice(i, min(n, i + q))
            main[bout] = True
    for a, z in _plages(~main):                     # petit jour entre deux doigts
        if 0 < a and z < n and (z - a) * b < 200 / k:
            main[a:z] = True
    r2 = _premier((g > max(seuil, 20.0)).T, t)          # halo gris devant un bord : ce n'est pas une main
    for a, z in _plages(main):
        if (z - a) * b > 250 / k or a == 0 or z == n or not (r2[a:z] >= haut - SAILLIE / k).all():
            continue
        zone = np.concatenate([Z[i, max(0, int(haut - SAILLIE / k)):max(1, int(r2[i]) - round(12 / k))]
                               for i in range(a, z) if np.isfinite(r2[i])] or [np.zeros((0, 3), np.float32)])
        if len(zone) < 10:
            continue
        c = np.percentile(zone, 90, axis=0)
        bord = np.interp(np.arange(a, z), [a - 1, z], [np.nanmedian(r[max(0, a - 6):a]), np.nanmedian(r[z:z + 6])])
        if 10 < c.max() < 20 and c.max() - c.min() < 5 and (np.abs(r2[a:z] - bord) < 25 / k).all() and np.mean([
                22 < float(g[i, int(q) + round(2 / k):int(q) + round(8 / k) + 1].mean()) < 100
                for i, q in [(i, r2[i]) for i in range(a, z)] + [(i, r[i]) for i in (a - 2, z + 1) if 0 <= i < n and np.isfinite(r[i])]]) >= 0.75:
            main[a:z] = False
            r[a:z] = e[a:z] = r2[a:z]
    e[main] = np.nan
    D = _contraste(Z, max(2, round(6 / k)))
    mains = [(a * b, z * b, 1.0) for a, z in sombres]
    for a, z in _plages(main):
        e[a:z], net = _derriere_la_main(Z, D, e, y0, a, z, fond, k, b)
        mains.append((a * b, z * b, round(net, 2)))
    # demi-hauteur entre le fond et la matière, sous le pixel (la couverture compte : 60 au plus)
    vus = np.flatnonzero(np.isfinite(e) & ~main)
    for i in vus:
        y = int(e[i])
        p, f = g[i], float(np.median(g[i, max(0, y - round(14 / k)):max(1, y - round(5 / k))]))
        mi = (f + min(60.0, float(np.median(p[y + max(1, round(4 / k)):y + max(2, round(12 / k))])))) / 2
        j = max(1, y - max(1, round(3 / k)))
        fin = min(P - 1, y + round(14 / k) + 2)
        while j < fin and p[j] < mi:
            j += 1
        e[i] = j - min(1.0, (p[j] - mi) / max(1.0, p[j] - p[j - 1])) if p[j] >= mi else y
    Y = e + y0
    Y = _mediane(_combler(Y), 5, 1)
    Y = cv2.GaussianBlur(Y[None], (0, 0), 1)[0]
    return np.interp(np.arange(W), np.arange(n) * b + (b - 1) / 2, Y).astype(np.float32), mains


def _bouts_d_equerre(cotes: dict, W: int, H: int) -> None:
    """Une main posée sur le bout de la feuille tire ce bord vers elle. Le bout est d'équerre avec le haut
    et le bas : il est ramené sur la droite d'équerre où tombent le plus de ses points."""
    pentes = []
    for c in ("haut", "bas"):
        if c in cotes:
            d, _ = _droite_robuste(cotes[c][::16], 40)
            pentes.append((-1 if c == "bas" else 1) * float(d[-1] - d[0]) / (16 * (len(d) - 1)))
    for c in ("gauche", "droite"):
        if c not in cotes or not pentes:
            continue
        v, y = cotes[c], np.arange(H, dtype=np.float32)
        a = float(np.median(cotes["haut"])) if "haut" in cotes else 0
        z = H - float(np.median(cotes["bas"])) if "bas" in cotes else H
        s = float(np.mean(pentes)) * (-1 if c == "gauche" else 1)
        t = v - s * y
        u = t[int(max(0, a)):int(max(a + 1, z))]
        n, bords = np.histogram(u, bins=np.arange(u.min() - 12, u.max() + 25, 12))
        if len(n) < 2 or n.max() < 0.15 * len(u):
            continue
        i = int((n[1:] + n[:-1]).argmax())
        m = float(np.median(u[(u >= bords[i]) & (u <= bords[i + 2])]))
        loin = np.abs(t - m) > 60
        cotes[c] = np.where(loin, m + s * y, v).astype(np.float32)


# La toile d'une couverture de carnet se fond dans le noir du scanner sur 6 à 9 px. Son bord est l'endroit où
# elle tombe à un niveau de gris fixe (la règle de _suivre, qui dépend de la clarté locale, ajoutait des
# vagues et rognait quelques px). Le long d'une couverture, et là seulement, la découpe passe sur cette ligne.
COUV_NIVEAU = 20.0       # gris : fond 3 à 12, toile 35 à 60
COUV_COIN = 320          # px : longueur du bord, depuis le coin, traitée avec l'arrondi
COUV_FOND = 17.0         # gris : fond plus clair que cela devant une main, le bord ne se mesure pas
COUV_MIN = 900           # px : couverture plus courte que cela : on n'y touche pas
COUV_POUSSIERE = 41      # px : une bosse plus étroite, le long d'un côté, est une poussière collée au bord
COUV_PLI = 25            # px : un creux plus étroit, le long d'un côté, est un pli sombre de la toile
COUV_PLI_COIN = 121      # px : disque qui ferme les plis sombres de l'arrondi
COUV_CREUX = 8           # px : profondeur comblée au plus, dans l'arrondi, là où il est en creux
COUV_ECART = 14          # px : au plus en dehors du bord suivi (au-delà : reflet, doigt)
COUV_DROIT = 6           # px : le bout du carnet est droit ; un bord suivi plus loin que cela est une main ou une encoche
COUV_PEAU = 10           # écart entre couleurs au-delà duquel ce qui touche la toile au-dehors est une main


def _gauss(v: np.ndarray, s: float) -> np.ndarray:
    """Lissage qui prolonge la pente aux deux bouts (pas de plat au bord)."""
    import cv2
    n = min(int(3 * s), len(v) - 1)
    z = np.concatenate([2 * v[0] - v[n:0:-1], v, 2 * v[-1] - v[-2:-n - 2:-1]])
    return cv2.GaussianBlur(z[None].astype(np.float32), (0, 0), s)[0, n:n + len(v)]


def _couverture(v: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Par bloc de 8 px le long d'un côté : y a-t-il une matière sombre et neutre juste au-dedans du bord ?"""
    n = len(q) // 8
    x = np.arange(n) * 8 + 4
    y = np.rint(q[x]).astype(int)
    lig = np.clip(y[:, None] + np.arange(2, 8)[None], 0, v.shape[0] - 1)
    col = np.clip(x[:, None, None] + np.arange(-3, 4)[None, None], 0, v.shape[1] - 1)
    p = v[lig[:, :, None], col].astype(np.float32).mean((1, 2))
    g = p.max(-1)
    return (g > 20) & (g < 90) & (g - p.min(-1) < 10) & (y > IGNORE)


def _gris(z: np.ndarray) -> np.ndarray:
    import cv2
    return cv2.GaussianBlur(np.ascontiguousarray(z).astype(np.float32).mean(-1), (0, 0), 1.5)


def _bord_de_toile(v: np.ndarray, q: np.ndarray, a: int, z: int) -> tuple[np.ndarray, np.ndarray]:
    """Bord réel de la toile entre a et z, sur la vue d'un côté : de la toile vers le noir, la ligne où le
    gris passe sous COUV_NIVEAU (au dixième de px). Poussières collées et plis sombres effacés.
    Rend aussi le gris du liseré sombre juste dehors."""
    import cv2
    x = np.arange(a, z)
    ref = np.rint(q[a:z]).astype(int)
    dehors, dedans = COUV_ECART + 4, 8
    y0, y1 = max(0, int(ref.min()) - dehors - 6), min(v.shape[0], int(ref.max()) + dedans + 8)
    g = _gris(v[y0:y1, a:z])
    lig = np.clip(ref[None] - y0 + np.arange(-dehors, dedans)[:, None], 0, g.shape[0] - 1)
    b = g[lig, np.arange(z - a)[None]]
    fond = _mediane(cv2.blur(b[:dehors + 2], (9, 3)).min(0), 101, 4)      # le liseré noir contre la toile
    seuil = np.maximum(COUV_NIVEAU, fond + 6)
    sous = b < seuil
    k = dehors + 3 - sous[dehors + 3::-1].argmax(0)         # dernier px sombre avant la toile
    k = np.where(sous[:dehors + 4].any(0), k, dehors).astype(int)
    i = np.arange(z - a)
    d = b[k + 1, i] - b[k, i]
    r = (ref - dehors + k + np.clip((seuil - b[k, i]) / np.maximum(d, 0.5), 0, 1)).astype(np.float32)
    r = np.maximum(r, q[a:z] - COUV_ECART)
    pente = np.polyval(np.polyfit(x, r, 1), x)
    u = (r - pente)[None].astype(np.float32)
    u = cv2.morphologyEx(u, cv2.MORPH_CLOSE, np.ones((1, COUV_POUSSIERE), np.uint8))
    u = cv2.morphologyEx(u, cv2.MORPH_OPEN, np.ones((1, COUV_PLI), np.uint8))
    return _gauss(u[0], 4) + pente.astype(np.float32), fond


def _premier_passage(m: np.ndarray) -> np.ndarray:
    """Par colonne, la première ligne où m monte à 0,5 (NaN si aucune)."""
    ok = m >= 0.5
    j = ok.argmax(0)
    i = np.arange(m.shape[1])
    h = np.maximum(j - 1, 0)
    r = np.where(j > 0, j - (m[j, i] - 0.5) / np.maximum(m[j, i] - m[h, i], 1e-3), 0).astype(np.float32)
    r[~ok.any(0)] = np.nan
    return r


def _dresser_bout(v: np.ndarray, q: np.ndarray, a0: float, z0: float) -> list[tuple[int, int]]:
    """Le bout du carnet (petit côté de la couverture) est droit d'un coin à l'autre. Là où le bord suivi s'en
    écarte (main posée contre la toile, encoche), il est ramené sur ce bord droit, en rejoignant en douceur le
    bord suivi de part et d'autre. `q` est modifié sur place ; renvoie les passages repris, [] si ce côté n'est
    pas une couverture."""
    a, z = int(a0) + COUV_COIN - 60, int(z0) - COUV_COIN + 60
    if z - a < COUV_MIN:
        return []
    x = np.arange(len(q) // 8) * 8 + 4
    sur = _couverture(v, q) & (x >= a) & (x < z)
    if sur.sum() < 0.4 * (z - a) / 8:
        return []
    d, _ = _droite_robuste(np.where(sur, q[x], np.nan), COUV_DROIT)
    ecart = q[x] - d
    for tol in (2 * COUV_DROIT, COUV_DROIT, COUV_DROIT):          # puis une très légère courbure
        bon = sur & (np.abs(ecart) < tol)
        if bon.sum() < 0.3 * (z - a) / 8 or np.ptp(x[bon]) < 0.5 * (z - a):
            return []
        P = np.polyfit(x[bon] - a, q[x[bon]], 2)
        ecart = q[x] - np.polyval(P, x - a)
    y = np.arange(len(q))
    droit = np.polyval(P, y - a).astype(np.float32)
    if _couverture(v, droit)[(x >= a) & (x < z)].mean() < 0.7:     # la toile doit y être presque partout
        return []
    ecart = q - droit
    faux = (np.abs(ecart) > COUV_DROIT) & (y >= a) & (y < z)
    faux = _dilater(faux, 40)
    # vers les coins, la toile s'arrondit vers le dedans : seul ce qui dépasse au-dehors est repris
    coin = ((y < a) & (y >= a0)) | ((y >= z) & (y <= z0))
    faux |= coin & _dilater(coin & (ecart < -COUV_DROIT), 40)
    if not faux.any() or faux[a:z].mean() > 0.6:
        return []
    bon = np.flatnonzero(~faux & (y >= a) & (y < z))
    q[faux] = droit[faux] + np.interp(y[faux], bon, _gauss(ecart[bon], 8))
    return _plages(faux)


def _combler_bout(q: np.ndarray, m: int) -> None:
    """Là où la couverture finit contre les pages (bloc de bord m), ses plis sombres creusent des encoches dans
    l'arrondi : une encoche plus étroite que COUV_PLI_COIN est comblée, jamais rien n'est rogné."""
    import cv2
    a, z = max(0, m - 400), min(len(q), m + 600)
    if z - a < 4 * COUV_PLI_COIN:
        return
    u = q[a:z].astype(np.float32)
    o = cv2.morphologyEx(u[None], cv2.MORPH_OPEN, np.ones((1, COUV_PLI_COIN), np.uint8))[0]
    creux = _dilater(u - o > COUV_DROIT, 20)
    bord = COUV_PLI_COIN
    creux[:bord] = creux[-bord:] = False
    for d, f in _plages(creux):
        d, f = max(0, d - 10), min(len(u), f + 10)
        corde = np.interp(np.arange(d, f), [d, f - 1], [u[d], u[f - 1]])
        u[d:f] = np.minimum(u[d:f], np.maximum(corde, o[d:f]))
    q[a:z] = u


def _bouts_colles(img: np.ndarray, cotes: dict) -> dict:
    """Petits côtés non vus parce que la couverture va jusqu'au bord de la vitre : son bord est pris là."""
    if "haut" not in cotes or "bas" not in cotes:
        return {}
    H = img.shape[0]
    a, z = int(np.median(cotes["haut"])) + COUV_COIN, H - int(np.median(cotes["bas"])) - COUV_COIN
    res = {}
    for c in ("gauche", "droite"):
        if c not in cotes and z - a > COUV_MIN:
            toile = _couverture(_vue(img, c), np.full(H, IGNORE + 8, np.float32))
            if toile[a // 8:z // 8].mean() > 0.6:
                res[c] = np.full(H, IGNORE, np.float32)
    return res


def _sans_la_main(bgr: np.ndarray, m: np.ndarray, hors: np.ndarray) -> np.ndarray:
    """Retire de la matière `m` ce qui est teinté et touche la toile par le dehors : une main. La toile,
    neutre, la sépare toujours du dessin."""
    import cv2
    c = cv2.GaussianBlur(np.ascontiguousarray(bgr).astype(np.float32), (0, 0), 1.5)
    peau = (c.max(-1) - c.min(-1) >= COUV_PEAU).astype(np.uint8)
    _, lab = cv2.connectedComponents(peau)
    dehors = np.unique(lab[(hors < -COUV_DROIT) & (peau > 0)])
    main = np.isin(lab, dehors[dehors > 0]).astype(np.uint8)
    return m & (cv2.dilate(main, np.ones((3, 3), np.uint8)) == 0)


def _coin_de_toile(img: np.ndarray, qh: np.ndarray, qg: np.ndarray, h: str, g: str, main: bool = False):
    """Bord réel d'un coin de couverture : les deux courbes (haut ou bas, gauche ou droite) sur les premiers
    px, comptées depuis le coin du scan. None si ce n'est pas un coin net. `main` : une main touche ce coin."""
    import cv2
    vue = img[::-1 if h == "bas" else 1, ::-1 if g == "droite" else 1]
    n = int(np.median(qg)) + COUV_COIN, int(np.median(qh)) + COUV_COIN          # largeur, hauteur du carré
    if min(n) < COUV_COIN or n[0] > len(qh) or n[1] > len(qg):
        return None
    qh, qg = qh[:n[0]], qg[:n[1]]
    z = _gris(vue[:n[1], :n[0]])
    X, Y = np.arange(n[0])[None], np.arange(n[1])[:, None]
    hors = np.minimum(Y - qh[None], X - qg[:, None])                            # < 0 : en dehors du bord suivi
    fond = z[(hors < -30) & (X > IGNORE) & (Y > IGNORE)]
    m = z >= max(COUV_NIVEAU, (float(np.median(fond)) if len(fond) > 500 else 0) + 8)
    if main:
        m = _sans_la_main(vue[:n[1], :n[0]], m, hors)
    m[:, :6], m[:6] = m[:, 6:7], m[6:7]                                         # liseré clair du capteur
    m &= hors > -2 * COUV_ECART
    m |= (Y > n[1] - 20) & (X > n[0] - 20)
    disque = lambda d: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (d, d))
    m = m.astype(np.uint8)
    if main:                                                                    # bord de table, manche : ils ne
        fin = cv2.erode(m, disque(5))                                           # tiennent à la toile que par un fil
        fin[-20:, -20:] = 1
        _, lab = cv2.connectedComponents(fin)
        m &= cv2.dilate((lab == lab[-1, -1]).astype(np.uint8), disque(9))
    _, lab = cv2.connectedComponents(m)
    m = (lab == lab[-1, -1]).astype(np.uint8)
    p = COUV_PLI_COIN
    m = cv2.copyMakeBorder(m, p, p, p, p, cv2.BORDER_REPLICATE)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, disque(9))                          # fil, poussière fine
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, disque(31))                        # les plis d'abord, pour que
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, disque(45))                         # la poussière parte seule
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, disque(p))
    m = m[p:-p, p:-p]                                                           # un coin de carnet est bombé :
    tours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)    # un creux y est un pli sombre
    bombe = cv2.fillPoly(np.zeros_like(m), [cv2.convexHull(np.concatenate(tours))], 1)
    m = np.maximum(m, bombe & cv2.dilate(m, disque(2 * COUV_CREUX + 1)))
    m = cv2.copyMakeBorder(m, 20, 20, 20, 20, cv2.BORDER_REPLICATE)
    m = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 4)[20:-20, 20:-20]
    rh, rg = _premier_passage(m), _premier_passage(m.T)
    for r in (rh, rg):
        bon = np.flatnonzero(np.isfinite(r))
        if len(bon) < COUV_COIN * 0.7:
            return None
        r[:bon[0]] = r[bon[0]]                                                  # hors du carnet
        r[:] = _combler(r)
        if main:
            np.maximum(r, IGNORE, out=r)                                        # toile jusqu'au bord de la vitre
    if main and any(np.abs(r[-60:] - q[-60:]).max() > COUV_ECART for r, q in ((rh, qh), (rg, qg))):
        return None                                                             # main mal séparée de la toile
    return rh, rg


def _epouser_couverture(img: np.ndarray, cotes: dict, mains: dict) -> None:
    """Cale la découpe des couvertures sur le bord réel de la toile. `cotes` : courbes mesurées depuis leur
    propre bord du scan ; modifié sur place."""
    H, W = img.shape[:2]
    mains = {c: list(m) for c, m in mains.items()}
    for c in ("gauche", "droite"):
        if c in cotes and "haut" in cotes and "bas" in cotes:
            mains.setdefault(c, []).extend(_dresser_bout(
                _vue(img, c), cotes[c], float(np.median(cotes["haut"])), H - 1 - float(np.median(cotes["bas"]))))
    brut = {c: v.copy() for c, v in cotes.items()}
    colles = _bouts_colles(img, cotes)
    coins = {(c, f): 0 for c in colles for f in (0, 1)}
    for c, q in brut.items():
        n = len(q)
        autres = ("gauche", "droite") if c in ("haut", "bas") else ("haut", "bas")
        a0, z0 = (float(np.median(brut[o])) if o in brut else IGNORE if o in colles else None for o in autres)
        z0 = None if z0 is None else n - 1 - z0
        v = _vue(img, c)
        m = _mediane(_couverture(v, q).astype(np.float32), 61, 1) > 0.5          # 500 px : poussière, doigt, reflet
        for a, z in _plages(~m):                                                 # court trou dans l'ombre d'une main
            if 0 < a and z < len(m) and (z - a) * 8 < 250 and any(
                    d <= a * 8 and z * 8 <= f for d, f, *_ in mains.get(c) or ()):
                m[a:z] = True
        for a, z in _plages(m):
            a, z = a * 8, min(n, z * 8)
            coin_a = a0 is not None and a < a0 + 780
            coin_z = z0 is not None and z > z0 - 780
            i = int(a0) + COUV_COIN - 60 if coin_a else a
            j = int(z0) - COUV_COIN + 60 if coin_z else z
            if j - i < COUV_MIN or not (coin_a or coin_z):                       # sans coin : de la peinture sombre
                continue
            r = brut[c][i:j]
            t = np.ones(j - i, np.float32)                                       # fondu vers le bord suivi
            rampe = np.linspace(0, 1, 200, dtype=np.float32)
            if not coin_a:
                t[:200] = rampe
            if not coin_z:
                t[-200:] = rampe[::-1]
            reel, fond = _bord_de_toile(v, q, i, j)
            clair = _dilater(fond > COUV_FOND, 40)
            for d, f, *_ in mains.get(c) or ():                                  # contre une main : bord suivi ;
                d, f = max(0, int(d) - i - 20), max(0, int(f) - i + 20)          # main lointaine, fond noir : mesuré
                t[d:f][clair[d:f]] = 0
            t = np.minimum(t, np.clip(_gauss(t, 8) * 2 - 1, 0, 1))
            cotes[c][i:j] = t * (reel - BORD_RETRAIT_PX) + (1 - t) * r
            if coin_a:
                coins[c, 0] = i
            if coin_z:
                coins[c, 1] = j
        if c in ("haut", "bas") and ((c, 0) in coins) != ((c, 1) in coins):      # la couverture finit en route
            plages = [p for p in _plages(m) if (p[1] - p[0]) * 8 >= COUV_MIN]
            if plages:
                _combler_bout(cotes[c], 8 * (plages[-1][1] if (c, 0) in coins else plages[0][0]))
    brut.update(colles)
    for h in ("haut", "bas"):
        for g in ("gauche", "droite"):
            fh, fg = int(g == "droite"), int(h == "bas")
            if (h, fh) not in coins and (g, fg) not in coins:
                continue
            sens = lambda v, f: v[::-1] if f else v
            r = None
            if (h, fh) in coins and (g, fg) in coins:
                main = any((z > len(brut[c]) - 700 if f else a < 700) for c, f in ((h, fh), (g, fg))
                           for a, z, *_ in mains.get(c) or ())
                r = _coin_de_toile(img, sens(brut[h], fh), sens(brut[g], fg), h, g, main)
            for c, f, k in ((h, fh, 0), (g, fg, 1)):
                if (c, f) not in coins or c in colles:
                    continue
                s, b = sens(cotes[c], f), sens(brut[c], f)
                if r is not None:                                                # raccord coin / côté sur 60 px
                    u, l = r[k] - BORD_RETRAIT_PX, len(r[k])
                    t = np.linspace(0, 1, 60, dtype=np.float32)
                    s[:l - 60] = u[:-60]
                    s[l - 60:l] = t * s[l - 60:l] + (1 - t) * u[-60:]
                else:                                                            # coin laissé tel quel
                    d = coins[c, f] if not f else len(b) - coins[c, f]
                    t = np.linspace(0, 1, 200, dtype=np.float32)
                    s[d:d + 200] = t * s[d:d + 200] + (1 - t) * b[d:d + 200]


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
    grossiers = {c: _grossier(petit, c, k) for c in COTES}
    visibles = [c for c in COTES if grossiers[c][0] is not None]
    for c in COTES:
        if c not in visibles and not grossiers[c][2]:
            return None                                   # ni bord trouvé, ni papier jusqu'à la vitre
    if not visibles:
        return None                                       # capot clair : pas de fond noir
    if any(grossiers[c][1] < 0.55 for c in visibles):
        log.info("détourage : bord de la feuille pas sûr (%s)",
                 {c: round(grossiers[c][1], 2) for c in visibles})
        return None

    def agrandir(c, v):
        n = W if c in ("haut", "bas") else H
        return np.interp((np.arange(n) + 0.5) / k - 0.5, np.arange(len(v)), v).astype(np.float32) * k

    cotes = {c: agrandir(c, grossiers[c][0]) for c in visibles}
    _bouts_d_equerre(cotes, W, H)
    mains = {}
    if exact and taille is None:
        for c, v in cotes.items():
            cotes[c], mains[c] = _suivre(img, c, v, 1.0)
        _epouser_couverture(img, cotes, mains)
    else:                                            # sur l'image réduite, reporté au scan complet
        q = W / w
        for c, v in cotes.items():
            m = w if c in ("haut", "bas") else h
            petit_c = np.interp((np.arange(m) + 0.5) * q - 0.5, np.arange(len(v)), v).astype(np.float32) / q
            fin, ms = _suivre(img, c, petit_c, q)
            cotes[c] = np.interp((np.arange(len(v)) + 0.5) / q - 0.5, np.arange(m), fin).astype(np.float32) * q + (q - 1) / 2
            mains[c] = [(a * q, z * q, net) for a, z, net in ms]
    limites = {}
    for c in COTES:
        n, autre = (W, H) if c in ("haut", "bas") else (H, W)
        v = cotes.get(c)
        if v is None:
            v = np.full(n, IGNORE, np.float32)
        limites[c] = v if c in ("haut", "gauche") else autre - 1 - v
    return Contour(**limites, visibles=tuple(visibles), mains=mains)
