"""Contrôles faits juste après chaque scan d'une œuvre en plusieurs parties, pendant que la page est encore
sous la main : une main au bord du papier, une page soulevée de la vitre, une zone commune trop courte ou
introuvable avec la partie précédente. Les mesures se font sur les images réduites (quelques secondes sur
le Pi). Rien n'est bloqué : l'appli propose de refaire le scan, Cécile décide."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import assemblage, detourage, fusion, imaging

MAIN_MIN = 300          # px : au-dessous, une poussière ou un reflet
BORD_CACHE = 0.3        # netteté du bord sous laquelle on ne le voit plus derrière la main
SOULEVEE = 1.7          # mm dont le bord s'écarte de sa ligne droite au bout de la page
COMMUN_MIN = 2.0        # cm vus dans les deux scans

NOMS = {"haut": "en haut", "bas": "en bas", "gauche": "à gauche", "droite": "à droite"}


def _mains(c: detourage.Contour) -> dict | None:
    vues = {}
    for cote, plages in (c.mains or {}).items():
        n = len(getattr(c, cote))
        a, z = ((c.gauche.min(), c.droite.max()) if cote in ("haut", "bas") else (c.haut.min(), c.bas.max()))
        for debut, fin, net in plages:
            debut, fin = max(debut, a), min(fin, z)
            if fin - debut >= MAIN_MIN and not (debut < 100 and fin > n - 100):
                vues[cote] = min(net, vues.get(cote, 9))
    if not vues:
        return None
    caches = [c for c, net in vues.items() if net < BORD_CACHE]
    if caches:
        return {"grave": True, "texte": f"Une main cache le bord du papier {' et '.join(NOMS[c] for c in caches)}."}
    return {"grave": False, "texte": f"Une main touche le papier {' et '.join(NOMS[c] for c in vues)}. "
                                     "Elle sera enlevée de l'image ; tenez plutôt la page par le dos."}


def _soulevee(c: detourage.Contour, sens: str, dpi: int) -> float:
    """Écart (mm) entre le bord et sa ligne droite aux deux bouts de la page."""
    cotes = ("gauche", "droite") if sens == "bas" else ("haut", "bas")
    bouts = ("haut", "bas") if sens == "bas" else ("gauche", "droite")
    pire = 0.0
    for cote in cotes:
        if cote not in c.visibles:
            continue
        v = getattr(c, cote)
        x = np.arange(0, len(v), 16)
        corps = x[(x > 0.2 * len(v)) & (x < 0.8 * len(v))]
        p = np.polyfit(corps, v[corps], 1)
        for k, bout in enumerate(bouts):
            if bout in c.visibles:                # début ou fin du papier : coins et couverture du carnet
                continue
            t = x[(x > 0.01 * len(v)) & (x < 0.06 * len(v))] if k == 0 else x[(x > 0.94 * len(v)) & (x < 0.99 * len(v))]
            pire = max(pire, float(np.median(np.abs(v[t] - np.polyval(p, t)))))
    return pire / dpi * 25.4


def apres_scan(fichier: Path, dpi: int, sens: str = "droite", precedent: tuple | None = None,
               cadrage: dict | None = None) -> dict:
    """Ce qu'il faut dire à Cécile sur ce scan : {nom: {ok, grave, texte}}, vide si tout va bien.
    `precedent` : (fichier, cadrage) de la partie d'avant."""
    res = {}
    petit = np.asarray(imaging._ouvrir(Path(fichier), cote_min=2 * imaging.APERCU_PX).convert("RGB"))
    c = detourage.contour(petit, imaging.taille_brute(Path(fichier)))
    vus = set(c.visibles) if c is not None else set()
    if c is not None:
        m = _mains(c)
        if m:
            res["main"] = dict(m, ok=False)
        mm = _soulevee(c, sens, dpi)
        if mm > SOULEVEE:
            res["soulevee"] = {"ok": False, "grave": True, "valeur": round(mm, 1),
                               "texte": "Le bout de la page n'était pas à plat sur la vitre : le dessin y est déformé."}
    del petit
    if precedent:
        f0, cad0 = precedent
        quarts, vus0 = fusion.lire_pages([f0, fichier], sens)
        if any(quarts):                           # une page enregistrée couchée : jugée à l'assemblage
            return res
        a, cad0, ref = fusion.apercu(Path(f0), cad0 or imaging.cadrage_vide(), False, sens)
        b, cad, _ = fusion.apercu(Path(fichier), cadrage or imaging.cadrage_vide(), False, sens, ref)
        j = assemblage.analyser([a, b], sens)[0]
        cm = j.recouvrement * ref / dpi * 2.54
        blanc = None
        if not j.fiable:                          # papier presque blanc : le pli et le grain suffisent souvent
            blanc = fusion.commun_blanc(Path(f0), cad0, Path(fichier), cad, sens,
                                        ("haut" if sens == "bas" else "gauche") in vus0[0])
        if blanc:
            cm = blanc / dpi * 2.54
        lot = [] if blanc else fusion.avertissements([a, b], [j], [vus0[0], vus], sens)
        if lot and "même chose" in lot[0]:
            texte = "C'est le même scan que la partie précédente."
        elif lot:
            texte = "Cette partie ne suit pas la précédente : c'est peut-être une autre œuvre."
        elif not j.fiable and not blanc:
            texte = ("Je ne retrouve pas la fin de la partie précédente dans ce scan. "
                     "Il faut que les deux montrent 3 à 5 cm en commun.")
        elif cm < COMMUN_MIN:
            texte = (f"Seulement {cm:.1f} cm en commun avec la partie précédente.".replace(".", ",", 1)
                     + " Il en faut 3 à 5 pour un beau raccord.")
        else:
            texte = None
        if texte:
            res["raccord"] = {"ok": False, "grave": True, "valeur": round(cm, 1), "texte": texte}
    return res
