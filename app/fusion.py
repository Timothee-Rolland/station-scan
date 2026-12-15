"""Fusion d'une œuvre scannée en plusieurs parties, en pleine définition et sur fond transparent.

Une seule page brute en mémoire à la fois (le Pi n'a que 1 Go). Pour chaque page, dans l'ordre :
  1. son contour exact sur le scan brut (detourage.py) ;
  2. l'écart avec la page précédente, mesuré partout dans la zone commune par des centaines de
     petits blocs recalés au sous-pixel : le papier gondole près des plis, un simple décalage ne
     suffit pas. La page est déformée pour épouser la précédente, et la correction s'éteint en
     s'éloignant du raccord ;
  3. une couture qui passe là où les deux scans se ressemblent le plus, avec un fondu court ;
  4. l'écriture de sa part de l'œuvre, en tranches.
La transparence suit la page (même déformation) et la même couture. libvips met ensuite les tranches
bout à bout dans le PNG, ligne par ligne.

Tout se calcule « à l'horizontale » : pour une œuvre en hauteur (sens « bas »), les axes sont
échangés à la lecture du scan et à l'écriture des tranches."""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np

from . import assemblage, detourage, imaging

log = logging.getLogger("station")

TRANCHE = 1024        # largeur des tranches calculées et écrites
FENETRE = 1500        # largeur maximale de la zone commune étudiée
AMORTI = 2600         # largeur sur laquelle la correction s'éteint
DEMI_BLOC = 64        # blocs recalés de 128 px
PAS = 40
RECHERCHE = 18        # écart maximal cherché à chaque passe fine
RECHERCHE_LARGE = 80  # et à la première, faite sur l'image réduite de moitié
SCORE_BLOC = 0.8
TEINTE_MAX = 12       # correction de teinte maximale entre deux pages (niveaux sur 255)
FONDU = 10            # largeur du fondu à la couture
GRILLE = 8            # finesse de la grille où la correction est gardée
MARGE_Y = 150         # place en haut et en bas pour les pages décalées
COIN = 60             # px écartés près d'un coin ou d'un décrochement du bord
MARCHE_CARNET = 14    # décrochement (px, sur 64 px) entre la couverture du carnet et la feuille
DEBORD = 250          # px lus au-delà du cadre d'une page redressée
REDRESSE_MAX = 150    # redressement maximal d'un bord
PLI_MIN = 0.3         # ressemblance des plis et du grain (vrais raccords : 0,5 à 0,9 ; faux : moins de 0,1)
MARGE_BOITE = 8       # px gardés autour du papier dans le cadre d'une page


def _axes(W0: int, H0: int, cadrage: dict):
    """Passage du cadre de la page (px, axes du centre) au scan brut."""
    _, c, s, We, He = imaging._geometrie(W0, H0, cadrage)
    b = cadrage.get("boite", [0, 0, 1, 1])
    ox, oy = b[0] * We - We / 2, b[1] * He - He / 2
    return np.array([[c, -s, W0 / 2 + c * ox - s * oy], [s, c, H0 / 2 + s * ox + c * oy]])


def cadre_papier(contour: detourage.Contour, taille: tuple[int, int], cadrage: dict) -> dict:
    """Cadrage qui contient tout juste le papier, redressé sur son bord."""
    import math
    W0, H0 = taille
    angles = []
    for cote, signe in (("haut", 1), ("bas", 1), ("gauche", -1), ("droite", -1)):
        p = contour.pente(cote)
        if p is not None:
            n = W0 if cote in ("haut", "bas") else H0
            angles.append((n, signe * math.degrees(math.atan(p))))
    angle = cadrage.get("angle", 0.0)
    if angles:
        n_max = max(n for n, _ in angles)           # les grands côtés sont mesurés plus finement
        angle = round(float(np.mean([a for n, a in angles if n == n_max])), 3)
        if abs(angle) > 30:
            angle = cadrage.get("angle", 0.0)
    cad = {"quarts": cadrage.get("quarts", 0), "angle": angle, "boite": [0.0, 0.0, 1.0, 1.0]}
    _, c, s, We, He = imaging._geometrie(W0, H0, cad)
    p = contour.points()
    dx, dy = p[:, 0] - W0 / 2, p[:, 1] - H0 / 2
    u, v = c * dx + s * dy + We / 2, -s * dx + c * dy + He / 2
    m = MARGE_BOITE
    cad["boite"] = [float(max(0.0, (u.min() - m) / We)), float(max(0.0, (v.min() - m) / He)),
                    float(min(1.0, (u.max() + m) / We)), float(min(1.0, (v.max() + m) / He))]
    return cad


def cadre_page(contour, fichier, cadrage: dict, manuel: bool, sens: str | None = None) -> dict:
    """Cadrage utilisé pour une page : tout le papier détouré ; celui réglé à la main s'il y en a un.
    Sans détourage possible, le cadrage automatique, moins les bandes sombres (capot ouvert)."""
    cad = {k: cadrage.get(k, v) for k, v in imaging.cadrage_vide().items()}
    if manuel:
        return cad
    if contour is not None:
        return cadre_papier(contour, imaging.taille_brute(fichier), cad)
    if sens:
        petit = imaging.extraire([imaging._ouvrir(fichier, cote_min=1600)], cad, fond=(0, 0, 0),
                                 taille_source=imaging.taille_brute(fichier))
        a, b = assemblage.coupes_sombres([petit], sens)[0]
        x0, y0, x1, y1 = cad["boite"]
        if sens == "bas":
            cad["boite"] = [x0 + a * (x1 - x0), y0, x0 + b * (x1 - x0), y1]
        else:
            cad["boite"] = [x0, y0 + a * (y1 - y0), x1, y0 + b * (y1 - y0)]
    return cad


_contours: "OrderedDict[tuple, object]" = OrderedDict()
_verrou_contours = threading.Lock()


def contour_reduit(fichier):
    """Contour du papier lu sur le scan réduit (aperçus, alertes, sens des pages). Gardé en mémoire :
    l'alerte du scan suivant et le calcul des raccords le réutilisent au lieu de le refaire."""
    f = Path(fichier)
    st = f.stat()
    cle = (str(f.resolve()), st.st_mtime_ns, st.st_size)
    with _verrou_contours:
        if cle in _contours:
            _contours.move_to_end(cle)
            return _contours[cle]
    petit = np.asarray(imaging._ouvrir(f, cote_min=2 * imaging.APERCU_PX).convert("RGB"))
    c = detourage.contour(petit, imaging.taille_brute(f), exact=False)
    del petit
    with _verrou_contours:
        _contours[cle] = c
        while len(_contours) > 64:                # quelques centaines de Ko chacun
            _contours.popitem(last=False)
    return c


def lire_pages(fichiers, sens: str) -> tuple[list[int], list[set]]:
    """Par page : quarts de tour à ajouter si elle est enregistrée couchée, et côtés visibles du papier.
    Une page intérieure dépasse de la vitre dans le sens de l'œuvre : si ses bords visibles sont les deux
    autres, elle est couchée. Le côté où la tourner se décide ensuite au raccord."""
    quarts, vus = [], []
    for f in fichiers:
        c = contour_reduit(f)
        v = set(c.visibles) if c is not None else set()
        long_, court = ({"gauche", "droite"}, {"haut", "bas"}) if sens == "bas" else ({"haut", "bas"}, {"gauche", "droite"})
        quarts.append(1 if court <= v and not (long_ & v) else 0)
        vus.append(v)
    if 0 not in quarts:                           # toutes couchées : c'est le sens de l'œuvre qui est autre
        quarts = [0] * len(quarts)
    return quarts, vus


def avertissements(apercus, jointures, vus, sens: str) -> list[str]:
    """Erreurs de dépôt probables : même scan deux fois, ou deux œuvres dans le même lot."""
    debut, fin = ("haut", "bas") if sens == "bas" else ("gauche", "droite")
    res = []
    for i, j in enumerate(jointures):
        longueur = [a.height if sens == "bas" else a.width for a in apercus[i:i + 2]]
        a, b = (np.asarray(im.convert("L").resize((160, 60)), np.float32) for im in apercus[i:i + 2])
        pareil = abs(longueur[0] - longueur[1]) < 0.03 * max(longueur) and np.corrcoef(a.ravel(), b.ravel())[0, 1] > 0.97
        if pareil or (j.fiable and j.recouvrement > 0.93 * min(longueur)):
            res.append(f"Les parties {i + 1} et {i + 2} montrent la même chose : le même scan a sans doute "
                       "été déposé deux fois. Supprimez-en une.")
        elif not j.fiable and (fin in vus[i] or debut in vus[i + 1]):
            ou = f"la partie {i + 1} montre la fin du papier" if fin in vus[i] else f"la partie {i + 2} montre le début du papier"
            res.append(f"Les parties {i + 1} et {i + 2} ne se raccordent pas, et {ou} : ce sont peut-être deux œuvres différentes.")
    return res


def apercu(fichier: Path, cadrage: dict, manuel: bool, sens: str, ref: float | None = None):
    """Aperçu d'une page pour chercher les raccords : papier détouré sur fond clair. `ref` : réduction
    commune à toutes les pages. Renvoie (image, cadrage de la page, réduction)."""
    from PIL import Image
    W0, H0 = imaging.taille_brute(fichier)
    petit = imaging._ouvrir(fichier, cote_min=2 * imaging.APERCU_PX).convert("RGB")
    a = np.asarray(petit)
    contour = contour_reduit(fichier)
    cad = cadre_page(contour, fichier, cadrage, manuel, sens)
    if contour is not None:          # hors du papier : fond clair, sans quoi le bord noir sert de repère
        a = a.copy()
        kx, ky = W0 / a.shape[1], H0 / a.shape[0]
        x = (np.arange(a.shape[1], dtype=np.float32) + 0.5) * kx
        for y0 in range(0, a.shape[0], 128):      # par paquets de lignes : rapide sans grand tableau
            ys = (np.arange(y0, min(a.shape[0], y0 + 128), dtype=np.float32) + 0.5) * ky
            X, Y = np.broadcast_to(x, (len(ys), len(x))), np.broadcast_to(ys[:, None], (len(ys), len(x)))
            a[y0:y0 + len(ys)][contour.alpha(X, Y) < 0.5] = assemblage.FOND
        petit = Image.fromarray(a)
    w, h = imaging.taille_finale(W0, H0, cad)
    ref = ref or max(1.0, max(w, h) / imaging.APERCU_PX)
    im = imaging.extraire(petit, cad, fond=assemblage.FOND, taille_source=(W0, H0))
    return (im.convert("RGB").resize((max(1, round(w / ref)), max(1, round(h / ref))), Image.Resampling.LANCZOS),
            cad, ref)


class Page:
    """Un scan brut en mémoire, avec son contour et sa place dans l'œuvre."""

    def __init__(self, fichier, cadrage: dict | None = None, angle: float = 0.0, sens: str = "droite"):
        import cv2
        self.img = cv2.imread(str(fichier), cv2.IMREAD_COLOR)        # orientation EXIF comprise
        if self.img is None:
            raise ValueError(f"image illisible : {Path(fichier).name}")
        self.contour = detourage.contour(self.img)
        self.sens = sens
        self.angle = angle
        self.cadrer(cadrage or imaging.cadrage_vide())
        self.correction = None

    @property
    def taille_brute(self) -> tuple[int, int]:
        return self.img.shape[1], self.img.shape[0]

    def cadrer(self, cadrage: dict) -> None:
        self.cadrage = cadrage
        W0, H0 = self.taille_brute
        self.largeur, self.hauteur = imaging.taille_finale(W0, H0, cadrage)     # repère de l'image
        self.taille = ((self.hauteur, self.largeur) if self.sens == "bas"       # repère horizontal
                       else (self.largeur, self.hauteur))
        M = _axes(W0, H0, cadrage)
        # rotation d'ajustement autour du centre de la page (comme assemblage.tourner_partie)
        a = np.radians(self.angle)
        ca, sa, cx, cy = np.cos(a), np.sin(a), self.largeur / 2, self.hauteur / 2
        R = np.array([[ca, sa, cx - ca * cx - sa * cy], [-sa, ca, cy + sa * cx - ca * cy], [0, 0, 1]])
        self.M = np.vstack([M, [0, 0, 1]]) @ R
        self.droit = None

    def bords(self) -> dict:
        """Bords haut et bas de la bande dans le repère horizontal : {"haut": (X, Y), "bas": (X, Y)},
        sans les coins ni les côtés non vus."""
        if self.contour is None:
            return {}
        Mi = np.linalg.inv(self.M)
        w, h = self.taille
        res, fins = {}, []
        for c in self.contour.visibles:
            e = getattr(self.contour, c)
            s = np.arange(0, len(e), 8, dtype=np.float64)
            x, y = (s, e[::8].astype(np.float64)) if c in ("haut", "bas") else (e[::8].astype(np.float64), s)
            u, v = (Mi @ np.stack([x + 0.5, y + 0.5, np.ones_like(x)]))[:2] - 0.5
            X, Y = (v, u) if self.sens == "bas" else (u, v)
            if np.ptp(X) > 0.5 * w:
                o = np.argsort(X, kind="stable")
                res["haut" if np.median(Y) < h / 2 else "bas"] = (X[o], Y[o])
            else:
                fins.append((X, Y))
        a, z = 0.0, float(w)
        for X, Y in fins:                             # un bout de la bande : s'arrêter avant les coins
            m = X[(Y > 0.1 * h) & (Y < 0.9 * h)]
            if len(m) and np.median(X) < w / 2:
                a = max(a, float(m.max()) + COIN)
            elif len(m):
                z = min(z, float(m.min()) - COIN)
        res = {c: (X[(X >= a) & (X <= z)], Y[(X >= a) & (X <= z)]) for c, (X, Y) in res.items()}
        return {c: v for c, v in res.items() if len(v[0]) > 100}

    def _feuille(self, bords: dict) -> tuple[float, float]:
        """Partie de la bande où l'on voit la feuille elle-même : après le décrochement de la couverture
        du carnet et des premiers feuillets, s'il y en a un."""
        w = self.taille[0]
        a, z = 0.0, float(w)
        for X, Y in bords.values():
            saut = np.abs(Y[8:] - Y[:-8])
            for i in np.flatnonzero(saut > MARCHE_CARNET):
                x = float(X[i + 4])
                if 0.08 * w < x < 0.92 * w:
                    a, z = (max(a, x + COIN), z) if x < 0.75 * w and self.debut else (a, z)
        return a, z

    def redresser(self, debut: bool = False) -> float:
        """Un leporello est droit. Au scan, les bouts de page se soulèvent de la vitre (l'image y rétrécit)
        et les volets pivotent un peu à chaque pli : les bords y ondulent de 10 à 60 px. La page est
        tournée pour que ses bords soient horizontaux, puis chaque colonne est étirée en douceur pour les
        rendre droits, le dessin avec eux. Rien n'est coupé. Renvoie le plus grand déplacement (px)."""
        import cv2
        self.droit, self.debut = None, debut
        b = self.bords()
        if len(b) < 2:
            return 0.0
        h = self.taille[1]
        if np.median(b["haut"][1]) < -100 or np.median(b["bas"][1]) > h + 100:
            return 0.0                                # cadre resserré à la main : il fait foi
        if not debut:
            pentes = []
            for X, Y in b.values():
                m = (X > 0.12 * self.taille[0]) & (X < 0.88 * self.taille[0])
                pentes.append(np.polyfit(X[m], Y[m], 1)[0])
            p = float(np.mean(pentes))
            if abs(p) < 0.03:
                self.angle += float(np.degrees(p)) * (1 if self.sens == "bas" else -1)
                self.cadrer(self.cadrage)
                b = self.bords()
        a, z = self._feuille(b)
        xs = np.arange(0, self.taille[0], 8, dtype=np.float64)
        ecarts, cibles = [], []
        for c in ("haut", "bas"):
            X, Y = b[c]
            m = (X >= a) & (X <= z)
            if m.sum() < 100:
                return 0.0
            y = np.interp(xs, X[m], Y[m]).astype(np.float32)
            y = cv2.GaussianBlur(cv2.medianBlur(y[None], 5), (0, 0), 4, borderType=cv2.BORDER_REPLICATE)[0]
            dans = (xs >= a) & (xs <= z)
            cible = float(np.median(y[dans]))
            e = y - cible
            if np.median(np.abs(e[dans])) > 40:       # pas une bande droite : on n'y touche pas
                return 0.0
            e *= np.where(xs < a, 0.5 + 0.5 * np.cos(np.pi * np.clip((a - xs) / AMORTI, 0, 1)), 1)
            ecarts.append(np.clip(e, -REDRESSE_MAX, REDRESSE_MAX)); cibles.append(cible)
        self.droit = (cibles[0], cibles[1], np.float32(ecarts))
        return float(np.abs(ecarts).max())

    def _redresse(self, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
        """Hauteur, dans la page telle que scannée, du point (X, Y) de la page redressée."""
        yh, yb, e = self.droit
        xs = np.arange(e.shape[1], dtype=np.float32) * 8
        t = np.clip((Y - yh) / max(1.0, yb - yh), 0, 1)
        eh, eb = (np.interp(X.ravel(), xs, v).reshape(X.shape).astype(np.float32) for v in e)
        return Y + (1 - t) * eh + t * eb

    def lire(self, u: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Couleur (BVR) et opacité (0 à 255) aux points (u, v), en px dans le cadre de la page."""
        import cv2
        M = self.M
        x = (M[0, 0] * (u + 0.5) + M[0, 1] * (v + 0.5) + M[0, 2] - 0.5).astype(np.float32)
        y = (M[1, 0] * (u + 0.5) + M[1, 1] * (v + 0.5) + M[1, 2] - 0.5).astype(np.float32)
        # page redressée : son contour suffit, le cadre droit couperait le papier qui ondule
        mu, mv = (DEBORD, 0) if self.sens == "bas" else (0, DEBORD)
        mu, mv = (mu, mv) if self.droit is not None else (0, 0)
        dedans = ((u >= -0.5 - mu) & (u <= self.largeur - 0.5 + mu)
                  & (v >= -0.5 - mv) & (v <= self.hauteur - 0.5 + mv))
        if self.contour is not None:
            a = self.contour.alpha(x, y) * dedans
            x, y = self.contour.rentrer(x, y)
        else:
            W0, H0 = self.taille_brute
            a = (dedans & (x > -1) & (x < W0) & (y > -1) & (y < H0)).astype(np.float32)
        px = cv2.remap(self.img, x, y, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REPLICATE)
        return px, np.rint(a * 255).astype(np.uint8)

    def ecrire_brut(self, fichier: Path) -> Path:
        """La page seule, détourée, dans son sens de lecture : RVBA sans compression, écrite par bandes
        pour ne pas doubler la mémoire du scan (voir lire_brut)."""
        import cv2
        fichier = fichier.with_name(f"{fichier.name}-{self.largeur}x{self.hauteur}.rvba")
        fichier.parent.mkdir(parents=True, exist_ok=True)
        with open(fichier, "wb") as f:
            for y0 in range(0, self.hauteur, 128):
                u, v = np.meshgrid(np.arange(self.largeur, dtype=np.float32),
                                   np.arange(y0, min(self.hauteur, y0 + 128), dtype=np.float32))
                px, a = self.lire(u, v)
                px[a == 0] = 0
                px = cv2.cvtColor(px, cv2.COLOR_BGR2RGBA)
                px[..., 3] = a
                f.write(px.data)
        return fichier

    def limites(self) -> tuple[int, int]:
        """Étendue du papier dans le sens de l'œuvre (repère horizontal)."""
        w, h = self.taille
        X, Y = np.meshgrid(np.arange(0, w, 4, dtype=np.float32),
                           np.linspace(0.15 * h, 0.85 * h, 60, dtype=np.float32))
        _, a = self.lire(*((Y, X) if self.sens == "bas" else (X, Y)))
        ok = np.flatnonzero((a > 250).mean(0) > 0.97)
        return (int(ok[0]) * 4, int(ok[-1]) * 4) if len(ok) else (0, w)

    def bande(self, x0: int, x1: int, pos, haut: int, hauteur: int, corrige: bool = True):
        """Colonnes [x0, x1) de l'œuvre vues dans cette page posée en `pos`, correction comprise."""
        import cv2
        px = np.empty((hauteur, x1 - x0, 3), np.uint8)
        al = np.empty((hauteur, x1 - x0), np.uint8)
        for xa in range(x0, x1, 512):
            xb = min(x1, xa + 512)
            gx, gy = np.meshgrid(np.arange(xa, xb, dtype=np.float32), np.arange(hauteur, dtype=np.float32))
            X, Y = gx - pos[0], gy + haut - pos[1]
            poids = None
            if corrige and self.correction is not None:
                a, z, champ, teinte = self.correction
                t = np.clip((np.arange(xa, xb) - z) / AMORTI, 0, 1)
                poids = (0.5 + 0.5 * np.cos(np.pi * t)).astype(np.float32)
                if not poids.any():
                    poids = None
            if poids is not None:
                mx = (np.clip(gx, a, z - 1) - a + 0.5) / GRILLE - 0.5
                my = (gy + 0.5) / GRILLE - 0.5
                d = cv2.remap(champ, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                X -= d[..., 0] * poids; Y -= d[..., 1] * poids
            if self.droit is not None:
                Y = self._redresse(X, Y)
            c, k = self.lire(*((Y, X) if self.sens == "bas" else (X, Y)))
            if poids is not None and teinte is not None:
                g = cv2.remap(teinte, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                c = np.clip(np.rint(c + g * poids[None, :, None]), 0, 255).astype(np.uint8)
            px[:, xa - x0:xb - x0] = c
            al[:, xa - x0:xb - x0] = k
        return px, al


def lire_brut(fichier: Path):
    """Image libvips d'un fichier RVBA sans compression (taille dans le nom), lue au fil de l'eau."""
    import pyvips
    w, h = map(int, fichier.stem.rsplit("-", 1)[1].split("x"))
    return pyvips.Image.rawload(str(fichier), w, h, 4).copy(interpretation="srgb")


def reduire_partie(brut: Path, cote: int):
    """Version réduite (Pillow) d'une page seule, sur fond blanc."""
    return _reduire(lire_brut(brut).flatten(background=[255, 255, 255]), cote)


# ---------- mesure de l'écart entre deux pages ----------

def _a_hauteur(avant: Page, page: Page, pos, p) -> tuple[float, float]:
    """Place de `page` ajustée pour que ses bords, redressés, tombent en face de ceux de la page d'avant."""
    if avant.droit is None or page.droit is None:
        return p
    (h0, b0, _), (h1, b1, _) = avant.droit, page.droit
    if abs((b0 - h0) - (b1 - h1)) > 60:
        return p
    return p[0], pos[1] + (h0 + b0 - h1 - b1) / 2


def _relief(px, al) -> tuple[np.ndarray, np.ndarray]:
    """Plis, grain et taches du papier, sans la teinte : image réduite au quart et zone valable."""
    import cv2
    h, w = px.shape[0] // 4 * 4, px.shape[1] // 4 * 4
    reduire = lambda im: cv2.resize(im[:h, :w], (w // 4, h // 4), interpolation=cv2.INTER_AREA)
    m = cv2.erode((al > 250).astype(np.float32), np.ones((25, 25), np.uint8))
    g, m = reduire(_gris(px).astype(np.float32)), (reduire(m) > 0.99).astype(np.float32)
    flou = lambda im: cv2.GaussianBlur(im, (0, 0), 8)
    return np.clip((g - flou(g * m) / np.maximum(flou(m), 1e-3)) * m, -12, 12), m


def _accorder_blanc(A, ka, B, kb) -> tuple[int, int] | None:
    """Raccord d'une zone presque blanche, que le dessin ne donne pas : le pli et le grain du papier s'y
    voient dans les deux scans. `A` : fin d'une page, `B` : début de la suivante, déjà à la même hauteur.
    Renvoie (largeur commune, décalage en hauteur) en px, ou None."""
    (a, ma), (b, mb) = _relief(A, ka), _relief(B, kb)
    for im in (a, ma):
        im[:, -24:] = 0
    for im in (b, mb):
        im[:, :24] = 0              # liseré d'ombre au bout du scan : il se prendrait pour un pli
    h, n, t = a.shape[0], min(a.shape[1], b.shape[1]), 12
    res = []
    for l in range(30, n):
        x, mx = a[t:h - t, a.shape[1] - l:], ma[t:h - t, a.shape[1] - l:]
        for dy in range(-t, t + 1, 2):
            y, my = b[t + dy:h - t + dy, :l], mb[t + dy:h - t + dy, :l]
            if (mx * my).sum() < 0.3 * l * h:
                continue
            c = float((x * y).sum() / np.sqrt(((x * my) ** 2).sum() * ((y * mx) ** 2).sum() + 1e-6))
            res.append((c * min(1.0, (l / 60) ** 0.25), c, l, dy))
    if not res:
        return None
    _, c, l, dy = max(res)
    return (4 * l, -4 * dy) if c >= PLI_MIN else None


def commun_blanc(avant: Path, cad0: dict, fichier: Path, cad: dict, sens: str, debut: bool) -> int | None:
    """Largeur (px) vue dans les deux scans d'après le papier seul, quand le dessin ne la donne pas. Une
    seule page en mémoire à la fois. `debut` : `avant` est la première partie."""
    P = Page(avant, cad0, 0.0, sens)
    P.redresser(debut=debut)
    H = P.taille[1] + 100
    _, d = P.limites()
    A = P.bande(max(0, d - FENETRE), d, (0.0, 0.0), -50, H)
    P.img = None
    Q = Page(fichier, cad, 0.0, sens)
    Q.redresser()
    g, _ = Q.limites()
    B = Q.bande(g, g + FENETRE, (0.0, _a_hauteur(P, Q, (0.0, 0.0), (0.0, 0.0))[1]), -50, H)
    trouve = _accorder_blanc(*A, *B)
    return trouve[0] if trouve else None


def _gris(px):
    import cv2
    return cv2.GaussianBlur(cv2.cvtColor(px, cv2.COLOR_BGR2GRAY), (0, 0), 1)


def _blocs(A, ka, B, kb, demi: int, rech: int, pas: int) -> np.ndarray:
    """Écarts (x, y, dx, dy, score) : ce que montre B en (x, y) se trouve dans A en (x+dx, y+dy)."""
    import cv2
    h, w = A.shape
    m = demi + rech
    res = []
    pas_x = max(pas, (w - 2 * m) // 12)
    sommet = lambda a, b, c: 0.0 if (a - 2 * b + c) == 0 else float(0.5 * (a - c) / (a - 2 * b + c))
    for y in range(m, h - m, pas):
        for x in range(m, w - m + 1, pas_x):
            t = B[y - demi:y + demi, x - demi:x + demi]
            if (kb[y - demi:y + demi:8, x - demi:x + demi:8].min() < 250
                    or ka[y - demi:y + demi:8, x - demi:x + demi:8].min() < 128 or t.std() < 7):
                continue
            c = cv2.matchTemplate(A[y - m:y + m, x - m:x + m], t, cv2.TM_CCOEFF_NORMED)
            _, q, _, (fx, fy) = cv2.minMaxLoc(c)
            if q < SCORE_BLOC or fx in (0, 2 * rech) or fy in (0, 2 * rech):
                continue
            res.append((x, y, fx + sommet(*c[fy, fx - 1:fx + 2]) - rech,
                        fy + sommet(*c[fy - 1:fy + 2, fx]) - rech, q))
    pts = np.array(res, np.float32).reshape(-1, 5)
    for _ in range(2):              # faux recalages : en désaccord avec leurs voisins
        garde = np.ones(len(pts), bool)
        for j, p in enumerate(pts):
            v = pts[(np.abs(pts[:, 1] - p[1]) < 260 * demi / 64) & (np.abs(pts[:, 0] - p[0]) < 200 * demi / 64)]
            if len(v) >= 4 and np.hypot(*(p[2:4] - np.median(v[:, 2:4], axis=0))) > 3.5:
                garde[j] = False
        pts = pts[garde]
    return pts


def _bords_communs(ka, kb) -> list[tuple[int, float]]:
    """Le même bord de feuille vu dans les deux pages : écart en hauteur, en haut puis en bas."""
    res = []
    for retour in (False, True):
        a, b = (ka[::-1], kb[::-1]) if retour else (ka, kb)
        ma, mb = a > 127, b > 127
        ok = ma.any(0) & mb.any(0) & ~ma[0] & ~mb[0]
        if ok.mean() < 0.5:
            continue
        ya, yb = ma.argmax(0)[ok].astype(float), mb.argmax(0)[ok].astype(float)
        d = float(np.median(ya - yb))
        y = float(np.median(yb)) + DEMI_BLOC
        if abs(d) <= RECHERCHE_LARGE:
            res.append((int(ka.shape[0] - 1 - y), -d) if retour else (int(y), d))
    return res


def _champ(pts: np.ndarray, forme: tuple[int, int]) -> np.ndarray:
    """Écart en tout point de la zone (grille au 1/8) : moyenne locale des blocs, de plus en plus
    large là où il n'y en a pas."""
    import cv2
    h, w = (forme[0] + GRILLE - 1) // GRILLE, (forme[1] + GRILLE - 1) // GRILLE
    N, D = np.zeros((h, w, 2), np.float32), np.zeros((h, w), np.float32)
    for x, y, dx, dy, q in pts:
        N[int(y) // GRILLE, int(x) // GRILLE] += (dx * q, dy * q)
        D[int(y) // GRILLE, int(x) // GRILLE] += q
    num, den = 0, 0
    for sg, p in ((7, 1.0), (18, 0.03), (60, 0.0008), (200, 1e-6)):
        f = p * sg * sg
        num = num + f * cv2.GaussianBlur(N, (0, 0), sg, borderType=cv2.BORDER_CONSTANT)
        den = den + f * cv2.GaussianBlur(D, (0, 0), sg, borderType=cv2.BORDER_CONSTANT)
    return (num / np.maximum(den, 1e-12)[..., None]).astype(np.float32)


def ajuster(A, ka, page: Page, pos, a: int, z: int, haut: int) -> tuple[tuple, dict]:
    """Cale `page` sur la bande A de la page précédente, colonnes [a, z) de l'œuvre. Règle
    page.correction et renvoie la position corrigée de la page et un bilan."""
    import cv2
    H = A.shape[0]
    bilan = {"blocs": 0, "ecart": None}
    ga = _gris(A)
    # 1. décalage d'ensemble, cherché large sur l'image réduite de moitié
    B, kb = page.bande(a, z, pos, haut, H, corrige=False)
    moitie = lambda im: cv2.resize(im, (im.shape[1] // 2, im.shape[0] // 2), interpolation=cv2.INTER_AREA)
    pts = _blocs(moitie(ga), moitie(ka), moitie(_gris(B)), moitie(kb), 32, RECHERCHE_LARGE // 2, 32)
    if len(pts) >= 6:
        d = 2 * np.median(pts[:, 2:4], axis=0)
    else:
        bords = _bords_communs(ka, kb)
        d = np.array([0.0, np.mean([v for _, v in bords]) if bords else 0.0])
    pos = (pos[0] + float(d[0]), pos[1] + float(d[1]))
    bilan["decalage"] = [round(float(v), 1) for v in d]
    # 2. champ de petites corrections, affiné en trois passes. Le départ vient de la recherche large : les
    # zones très décalées (haut et bas des pages soulevées) seraient sinon hors de portée des passes fines
    champ = np.zeros(((H + GRILLE - 1) // GRILLE, (z - a + GRILLE - 1) // GRILLE, 2), np.float32)
    if len(pts) >= 6:
        pts[:, :4] *= 2
        pts[:, 2:4] -= d.astype(np.float32)
        champ = _champ(pts, (H, z - a))
    for _ in range(3):
        page.correction = (a, z, champ, None)
        B, kb = page.bande(a, z, pos, haut, H)
        pts = _blocs(ga, ka, _gris(B), kb, DEMI_BLOC, RECHERCHE, PAS)
        # loin de tout motif, le bord de la feuille cale la hauteur
        mx = float(np.median(pts[:, 2])) if len(pts) >= 3 else 0.0
        for y, dy in _bords_communs(ka, kb):
            y = min(max(y, 0), H - 1)
            if abs(dy) <= 2 * RECHERCHE and (np.abs(pts[:, 1] - y) < 400).sum() < 4:
                pts = np.vstack([pts, np.float32([[x, y, mx, dy, 1] for x in np.linspace(0, z - a - 1, 6)])])
        if not len(pts):
            break
        bilan["blocs"] = len(pts)
        bilan["ecart"] = round(float(np.median(np.hypot(pts[:, 2], pts[:, 3]))), 2)   # avant cette passe
        champ = champ + _champ(pts, (H, z - a))
    champ = cv2.GaussianBlur(champ, (0, 0), 1.5)
    # 3. petite différence de teinte entre les deux scans, ramenée sur la page précédente
    page.correction = (a, z, champ, None)
    B, kb = page.bande(a, z, pos, haut, H)
    taille = (champ.shape[1], champ.shape[0])
    ok = ((ka > 250) & (kb > 250)).astype(np.float32)
    flou = lambda m: cv2.GaussianBlur(cv2.resize(m, taille, interpolation=cv2.INTER_AREA), (0, 0), 25,
                                      borderType=cv2.BORDER_CONSTANT)
    n = np.maximum(flou(ok), 1e-3)
    teinte = np.dstack([flou((A[..., c].astype(np.float32) - B[..., c]) * ok) / n for c in range(3)])
    page.correction = (a, z, champ, np.clip(teinte, -TEINTE_MAX, TEINTE_MAX).astype(np.float32))
    return pos, bilan


def couture(A, ka, B, kb) -> np.ndarray:
    """Abscisse de la couture à chaque ligne : le chemin où les deux pages se ressemblent le plus,
    en évitant de longer ou couper les contours."""
    import cv2
    h, w = ka.shape
    petit = (max(8, w // 2), h // 2)
    r = lambda im: cv2.resize(im, petit, interpolation=cv2.INTER_AREA)
    a, b = cv2.GaussianBlur(r(A), (0, 0), 1), cv2.GaussianBlur(r(B), (0, 0), 1)
    d = cv2.absdiff(a, b).max(2).astype(np.float32)
    g = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    contours = np.hypot(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
    d = (d + 0.12 * np.minimum(contours, 120)) ** 1.3 + 1.5
    pa, pb = r(ka), r(kb)
    d[((pa > 127) != (pb > 127))] = 4000          # une seule des deux pages a du papier ici
    n, m = d.shape
    choix = np.zeros((n, m), np.int8)
    cumul = d[0].copy()
    inf = np.float32([1e12])
    for y in range(1, n):
        q = np.stack([np.concatenate((inf, cumul[:-1])) + 0.5, cumul, np.concatenate((cumul[1:], inf)) + 0.5])
        k = q.argmin(0)
        choix[y] = k - 1
        cumul = d[y] + np.take_along_axis(q, k[None], 0)[0]
    x = int(cumul.argmin())
    xs = np.empty(n, np.float32)
    for y in range(n - 1, -1, -1):
        xs[y] = x
        x = min(m - 1, max(0, x + int(choix[y, x])))
    return np.interp(np.arange(h), np.arange(n) * 2 + 0.5, xs * w / m + 0.5).astype(np.float32)


def _meler(A, ka, B, kb, xs) -> tuple[np.ndarray, np.ndarray]:
    """A à gauche de la couture, B à droite, fondu court ; le papier des deux pages est gardé."""
    w = ka.shape[1]
    t = np.clip((np.arange(w, dtype=np.float32)[None] - xs[:, None]) / FONDU + 0.5, 0, 1)
    # une page seule là où l'autre n'a pas de papier (bords haut et bas un peu décalés) : prise telle
    # quelle, sans encoche transparente au ras de la couture
    pa, pb = ka * (0.999 * (1 - t) + 0.001), kb * (0.999 * t + 0.001)
    k = pa + pb
    px = np.empty_like(A)
    for c in range(3):                            # pondéré par l'opacité : pas de noir au bord du papier
        px[..., c] = np.rint((A[..., c] * pa + B[..., c] * pb) / np.maximum(k, 1e-3))
    return px, np.maximum(ka, kb)


def controler(A, ka, B, kb, xs) -> dict:
    """Décalage du dessin de part et d'autre de la couture, mesuré après coup : médiane, pire et
    ligne du pire (px). Vide si rien n'est mesurable (papier nu)."""
    import cv2
    h, w = ka.shape
    n, r, mesures = 48, 8, []
    if w < 2 * n or h < 2 * (n + r):
        return {}
    ga, gb = cv2.cvtColor(A, cv2.COLOR_BGR2GRAY), cv2.cvtColor(B, cv2.COLOR_BGR2GRAY)
    for y in range(n + r, h - n - r, n):
        x = int(np.clip(xs[y], n + r, w - n - r)) if w >= 2 * (n + r) else 0
        if not x or ka[y - n:y + n, x - n:x + n].min() < 255 or kb[y - n - r:y + n + r, x - n - r:x + n + r].min() < 255:
            continue
        t = ga[y - n:y + n, x - n:x + n]
        if t.std() < 6:
            continue
        c = cv2.matchTemplate(gb[y - n - r:y + n + r, x - n - r:x + n + r], t, cv2.TM_CCOEFF_NORMED)
        _, q, _, (u, v) = cv2.minMaxLoc(c)
        if q > 0.85 and 0 < u < 2 * r and 0 < v < 2 * r:
            mesures.append((float(np.hypot(u + _sommet(c[v, u - 1:u + 2]) - r, v + _sommet(c[v - 1:v + 2, u]) - r)), y))
    if not mesures:
        return {}
    pire = max(mesures)
    return {"saut": round(float(np.median([m for m, _ in mesures])), 2), "saut_max": round(pire[0], 2), "saut_y": pire[1]}


def _sommet(c) -> float:
    """Position du maximum, à mieux qu'un pixel, de trois valeurs autour d'un pic."""
    d = float(c[0] - 2 * c[1] + c[2])
    return 0.0 if d > -1e-9 else max(-0.5, min(0.5, 0.5 * float(c[0] - c[2]) / d))


# ---------- assemblage ----------

class _Tranches:
    """Tranches de l'œuvre écrites au fur et à mesure, sans compression, et boîte du papier."""

    def __init__(self, dossier: Path, sens: str):
        self.dossier, self.sens = dossier, sens
        self.fichiers: list[Path] = []
        self.x = None
        self.boite = [10**9, 10**9, -1, -1]

    def ajouter(self, px, al):
        if not px.shape[1]:
            return
        if self.x is None:
            self.x = 0
        lig, col = np.flatnonzero(al.any(1)), np.flatnonzero(al.any(0))
        if len(lig):
            b = self.boite
            b[0], b[1] = min(b[0], self.x + int(col[0])), min(b[1], int(lig[0]))
            b[2], b[3] = max(b[2], self.x + int(col[-1]) + 1), max(b[3], int(lig[-1]) + 1)
        px[al == 0] = 0
        t = np.dstack([px[..., ::-1], al])
        if self.sens == "bas":
            t = t.transpose(1, 0, 2)
        f = self.dossier / f"tranche-{len(self.fichiers):04d}-{t.shape[1]}x{t.shape[0]}.rvba"
        with open(f, "wb") as s:
            s.write(np.ascontiguousarray(t).data)
        self.fichiers.append(f)
        self.x += px.shape[1]


def fusionner(fichiers, cadres, angles, jointures, sens: str, dossier: Path,
              etape=lambda texte: None, sur_page=None):
    """Fusionne les scans bruts. `cadres` et `angles` : cadrage et rotation de chaque page ;
    `jointures` : raccords trouvés sur les aperçus, déjà à l'échelle de la pleine définition.
    `sur_page(i, brut)` reçoit chaque page seule (fichier RVBA temporaire), une fois le scan libéré.
    Renvoie (tranches, boîte du papier, bilan des raccords)."""
    dossier.mkdir(parents=True, exist_ok=True)
    tailles = []
    for f, cad in zip(fichiers, cadres):
        w, h = imaging.taille_finale(*imaging.taille_brute(f), cad)
        tailles.append((h, w) if sens == "bas" else (w, h))
    pos = [(float(x), float(y)) for x, y in assemblage.positions(tailles, jointures)]
    haut = -MARGE_Y
    H = int(max(y + h for (_, y), (_, h) in zip(pos, tailles))) + 2 * MARGE_Y
    tr, bilans = _Tranches(dossier, sens), []
    debut = -40
    n = len(fichiers)
    bande = None                                  # (x0, couleur, opacité, fin du papier) de la page d'avant
    for i in range(n):
        etape(f"Page {i + 1} sur {n}")
        page = Page(fichiers[i], cadres[i], angles[i], sens)
        page.redresser(debut=i == 0)
        if i:                                     # les bords redressés donnent déjà la hauteur
            avant = pos[i]
            pos[i] = _a_hauteur(precedente, page, pos[i - 1], pos[i])
            for j in range(i + 1, n):
                pos[j] = (pos[j][0], pos[j][1] + pos[i][1] - avant[1])
        g, d = page.limites()
        if bande is not None:
            x0, pa, ka, fin = bande
            if not jointures[i - 1].fiable:
                q = min(FENETRE, fin - x0, d - g)
                B, KB = page.bande(g, g + q, (0.0, pos[i][1]), haut, H)
                trouve = _accorder_blanc(pa[:, fin - q - x0:fin - x0], ka[:, fin - q - x0:fin - x0], B, KB)
                del B, KB
                if trouve:
                    dx, dy = fin - trouve[0] - g - pos[i][0], trouve[1]
                    for j in range(i, n):
                        pos[j] = (pos[j][0] + dx, pos[j][1] + (dy if j == i else 0))
            a, z = int(pos[i][0]) + g, min(fin, x0 + pa.shape[1])
            marge = min(90, max(2, (z - a) // 10))
            a, z = max(x0, a + marge), z - marge
            z = min(z, a + FENETRE)
            if z - a < 24:                        # pages presque bout à bout : coupe nette
                milieu = int(min(max((a + z) // 2, x0), x0 + pa.shape[1]))
                tr.ajouter(pa[:, :milieu - x0].copy(), ka[:, :milieu - x0].copy())
                debut = milieu
                bilans.append({"raccord": i, "blocs": 0, "ecart": None})
            else:
                A, KA = np.ascontiguousarray(pa[:, a - x0:z - x0]), np.ascontiguousarray(ka[:, a - x0:z - x0])
                avant = pos[i]
                pos[i], b = ajuster(A, KA, page, pos[i], a, z, haut)
                dx, dy = pos[i][0] - avant[0], pos[i][1] - avant[1]
                for j in range(i + 1, n):
                    pos[j] = (pos[j][0] + dx, pos[j][1] + dy)
                B, KB = page.bande(a, z, pos[i], haut, H)
                xs = couture(A, KA, B, KB)
                b.update(controler(A, KA, B, KB, xs))
                px, k = _meler(A, KA, B, KB, xs)
                tr.ajouter(pa[:, :a - x0].copy(), ka[:, :a - x0].copy())
                b["x"], b["l"] = tr.x, z - a
                tr.ajouter(px, k)
                debut = z
                bilans.append(dict(b, raccord=i))
                del A, KA, B, KB, px, k
            del pa, ka
            bande = None
        # la part de cette page seule, puis la bande gardée pour le raccord suivant
        bout = int(pos[i][0]) + page.taille[0] + 40 if i == n - 1 else max(debut, int(pos[i + 1][0]))
        if i < n - 1 and not jointures[i].fiable:  # place incertaine : garder de quoi la chercher
            bout = max(debut, min(bout, int(pos[i][0]) + d - FENETRE))
        for xa in range(debut, bout, TRANCHE):
            tr.ajouter(*page.bande(xa, min(bout, xa + TRANCHE), pos[i], haut, H))
        if i < n - 1:
            fin = int(pos[i][0]) + d
            x1 = max(bout + 8, min(fin, bout + FENETRE + 400))
            bande = (bout, *page.bande(bout, x1, pos[i], haut, H), fin)
            debut = bout
        brut = page.ecrire_brut(dossier / f"page-{i}") if sur_page else None
        page.img = page.contour = page.correction = None      # ne garder que la hauteur de ses bords
        precedente = page
        del page
        if brut:
            sur_page(i, brut)
            brut.unlink()
    for b in bilans:                              # positions dans l'image finale
        if "x" in b:
            b["x"] -= tr.boite[0]
        if "saut_y" in b:
            b["saut_y"] -= tr.boite[1]
    return tr.fichiers, tuple(tr.boite), bilans


def _toile(tranches, boite, sens: str):
    import pyvips
    pyvips.cache_set_max_mem(32 * 1024 * 1024)
    pyvips.cache_set_max_files(len(tranches) + 20)
    ims = [lire_brut(t) for t in tranches]
    toile = ims[0]
    for t in ims[1:]:
        toile = toile.join(t, "vertical" if sens == "bas" else "horizontal")
    x0, y0, x1, y1 = boite if sens != "bas" else (boite[1], boite[0], boite[3], boite[2])
    return toile.crop(x0, y0, x1 - x0, y1 - y0)


def ecrire(tranches, boite, sens: str, png: Path, dpi: int) -> tuple[int, int]:
    """Met les tranches bout à bout dans le PNG transparent, en pleine définition. Renvoie sa taille."""
    return ecrire_image(_toile(tranches, boite, sens), png, dpi)


def reduite_tranches(tranches, boite, sens: str, cote: int):
    """Même chose que reduite(png), mais lue directement dans les tranches non compressées (bien plus
    rapide que de décompresser tout le PNG sur le Pi), quelques lignes à la fois : lecture de fichier
    ordinaire, sans projection en mémoire, donc une mémoire bornée à quelques dizaines de Mo."""
    import cv2
    from PIL import Image
    tailles = [tuple(map(int, Path(t).stem.rsplit("-", 1)[1].split("x"))) for t in tranches]
    x0, y0, x1, y1 = boite if sens != "bas" else (boite[1], boite[0], boite[3], boite[2])
    W, H = x1 - x0, y1 - y0
    cote_a_cote = sens != "bas"
    debuts, acc = [], 0
    for w, h in tailles:
        debuts.append(acc)
        acc += w if cote_a_cote else h

    def lignes(a: int, z: int) -> np.ndarray:
        """Lignes [a, z) de l'image recadrée, RVBA."""
        out = np.zeros((z - a, W, 4), np.uint8)
        for t, (w, h), d in zip(tranches, tailles, debuts):
            if cote_a_cote:
                gx0, gx1, ya, yz = d, d + w, a + y0, z + y0
            else:
                gx0, gx1, ya, yz = 0, w, max(a + y0, d), min(z + y0, d + h)
            cx0, cx1 = max(gx0, x0), min(gx1, x1)
            if cx0 >= cx1 or ya >= yz:
                continue
            ly = ya - (0 if cote_a_cote else d)            # ligne dans le fichier de la tranche
            with open(t, "rb") as f:
                f.seek(ly * w * 4)
                b = np.fromfile(f, np.uint8, (yz - ya) * w * 4).reshape(yz - ya, w, 4)
            out[ya - y0 - a:yz - y0 - a, cx0 - x0:cx1 - x0] = b[:, cx0 - gx0:cx1 - gx0]
        return out

    k = max(1, max(W, H) // cote)
    w, h = W // k, H // k
    res = np.empty((h, w, 4), np.uint8)
    pas = max(1, 32 // k)
    for y in range(0, h, pas):
        n = min(pas, h - y)
        b = lignes(y * k, (y + n) * k)[:, :w * k]
        a = cv2.merge([b[..., 3]] * 3)        # pondéré par l'opacité : pas de noir au bord du papier
        b = cv2.merge([cv2.multiply(b[..., :3], a, scale=1 / 255), b[..., 3]])
        res[y:y + n] = cv2.resize(b, (w, n), interpolation=cv2.INTER_AREA).reshape(n, w, 4)
    a = res[..., 3:].astype(np.float32)
    res[..., :3] = np.clip(np.rint(res[..., :3] * (255 / np.maximum(a, 1))), 0, 255)
    return Image.fromarray(res)


def detourer(fichier: Path, cadrage: dict, manuel: bool, png: Path, dpi: int):
    """Œuvre en un seul scan : PNG détouré. None si le bord de la feuille n'est
    pas sûr (capot blanc…) : l'appelant garde le cadrage rectangulaire."""
    page = Page(fichier, cadrage)
    if page.contour is None:
        return None
    page.cadrer(cadre_page(page.contour, fichier, cadrage, manuel))
    brut = page.ecrire_brut(png.with_name(f".{png.stem}"))
    del page                                      # le scan n'est plus utile : on rend sa mémoire
    try:
        im = lire_brut(brut)
        x, y, w, h = im[3].find_trim(threshold=0.5, background=[0])
        return ecrire_image(im.crop(x, y, w, h), png, dpi)
    finally:
        brut.unlink()


def _un_seul_fil(im):
    """Chaque fil de calcul de libvips garde ses propres lignes : sur 70 000 px de large, plusieurs
    centaines de Mo pour rien, la compression étant de toute façon faite par un seul."""
    import pyvips
    im = im.copy()
    if max(im.width, im.height) > 20000:
        im.set_type(pyvips.GValue.gint_type, "vips-concurrency", 1)
    return im


def ecrire_image(im, png: Path, dpi: int) -> tuple[int, int]:
    """PNG maître, à partir d'une image libvips RVBA (tranches sans compression)."""
    import pyvips
    res = dpi / 25.4
    im = _un_seul_fil(im.copy(interpretation="srgb", xres=res, yres=res))
    W, H = im.width, im.height
    tmp = str(png) + ".tmp.png"
    im.pngsave(tmp, compression=3, filter="paeth")   # sans perte ; 2 fois plus rapide que 6/sub, pas plus gros
    Path(tmp).replace(png)
    return W, H


def _reduire(im, cote: int):
    """Image libvips → Pillow, réduite par blocs entiers (grand côté entre `cote` et 2 × `cote`), par
    bandes : libvips garderait sinon des centaines de lignes de 76 000 px en mémoire."""
    import cv2
    import pyvips
    from PIL import Image
    k = max(1, max(im.width, im.height) // cote)
    w, h = im.width // k, im.height // k
    out = np.empty((h, w, im.bands), np.uint8)
    pas = max(1, 128 // k)
    lecture = pyvips.Region.new(im)
    for y in range(0, h, pas):
        n = min(pas, h - y)
        b = np.frombuffer(lecture.fetch(0, y * k, w * k, n * k), np.uint8).reshape(n * k, w * k, im.bands)
        if im.bands == 4:         # pondéré par l'opacité : pas de noir au bord du papier
            a = cv2.merge([b[..., 3]] * 3)
            b = cv2.merge([cv2.multiply(b[..., :3], a, scale=1 / 255), b[..., 3]])
        out[y:y + n] = cv2.resize(b, (w, n), interpolation=cv2.INTER_AREA).reshape(n, w, im.bands)
    if im.bands == 4:
        a = out[..., 3:].astype(np.float32)
        out[..., :3] = np.clip(np.rint(out[..., :3] * (255 / np.maximum(a, 1))), 0, 255)
    return Image.fromarray(out)


def reduite(png: Path, cote: int):
    """Version réduite (Pillow, RVBA) d'un PNG maître, lue ligne par ligne."""
    import pyvips
    return _reduire(pyvips.Image.new_from_file(str(png), access="sequential"), cote)
