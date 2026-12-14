import importlib
import os
import time

import pytest


@pytest.fixture()
def client(tmp_path):
    os.environ.update(STATION_DATA=str(tmp_path), STATION_SCANNER="simulation", STATION_SIM_DELAY="0")
    from app import config, db, main
    importlib.reload(config); importlib.reload(db); importlib.reload(main)
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c


def attendre(client, oid):
    for _ in range(100):
        o = client.get(f"/api/oeuvres/{oid}").json()
        if all(p["etat"] != "scan" for p in o["parties"]):
            return o
        time.sleep(0.1)
    raise AssertionError("scan trop long")



def valider(client, oid, delai=120):
    """L'enregistrement tourne en tâche de fond : on suit l'œuvre jusqu'à ce qu'il soit fini."""
    import time
    r = client.post(f"/api/oeuvres/{oid}/valider")
    assert r.status_code == 200, r.text
    fin = time.time() + delai
    while time.time() < fin:
        o = client.get(f"/api/oeuvres/{oid}").json()
        if o["etat"] == "validee":
            return o
        if o.get("enregistrement") and o["enregistrement"]["etat"] == "erreur":
            raise AssertionError(o["enregistrement"]["message"])
        time.sleep(0.2)
    raise AssertionError("enregistrement trop long")

def test_parcours_simple(client):
    ref = client.get("/api/referentiel").json()
    acry = next(t for t in ref["techniques"] if t["nom"] == "Acrylique")
    s = client.post("/api/series", json={"nom": "Vives"}).json()
    o = client.post("/api/oeuvres", json={"format": "a3", "serie_id": s["id"], "annee": 2024,
                                          "techniques": [acry["id"]], "titre": "Essai"}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner")
    o = attendre(client, o["id"])
    assert o["etat"] == "verification"
    p = o["parties"][0]
    assert p["etat"] == "pret" and set(p["controles"]) == {"nettete", "lumiere", "bords"}
    assert client.get(p["apercu"]).status_code == 200
    v = valider(client, o['id'])
    assert v["code"] == "A-VIV-24-001" and v["largeur_cm"] > 5
    assert client.get("/api/catalogue").json()[0]["code"] == "A-VIV-24-001"
    assert client.get(f"/media/web/A-VIV-24-001-480.webp").status_code == 200
    # La série retient les techniques pour la suivante
    serie = client.get("/api/referentiel").json()["series"][0]
    assert serie["techniques"] == [acry["id"]]


def test_leporello_et_refaire(client):
    o = client.post("/api/oeuvres", json={"format": "plusieurs"}).json()
    for _ in range(3):
        client.post(f"/api/oeuvres/{o['id']}/scanner")
        attendre(client, o["id"])
    client.post(f"/api/oeuvres/{o['id']}/scanner?refaire=2")
    o = attendre(client, o["id"])
    assert [p["numero"] for p in o["parties"]] == [1, 2, 3]
    v = valider(client, o['id'])
    assert v["code"] == "X-XX-001"


def test_reprise_et_annulation(client):
    o = client.post("/api/oeuvres", json={"format": "petit"}).json()
    assert client.get("/api/en-cours").json()["id"] == o["id"]
    client.post(f"/api/oeuvres/{o['id']}/annuler")
    assert client.get("/api/en-cours").json() is None


def test_chemin_media_protege(client):
    assert client.get("/media/../../etc/passwd").status_code == 404


def test_zoom_pleine_definition(client):
    o = client.post("/api/oeuvres", json={"format": "a3"}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner")
    o = attendre(client, o["id"])
    pid = o["parties"][0]["id"]
    r = client.get(f"/api/parties/{pid}/zone?x0=0.25&y0=0.25&x1=0.5&y1=0.5&largeur=400")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    valider(client, o['id'])
    assert client.get(f"/api/parties/{pid}/zone?x0=0&y0=0&x1=1&y1=1").status_code == 200


def test_metadonnees_dans_les_fichiers(client, tmp_path):
    from PIL import Image
    ref = client.get("/api/referentiel").json()
    encre = next(t for t in ref["techniques"] if t["nom"] == "Encre")
    s = client.post("/api/series", json={"nom": "Vives"}).json()
    o = client.post("/api/oeuvres", json={"format": "a3", "serie_id": s["id"], "annee": 1998, "vers": True,
                                          "techniques": [encre["id"]], "titre": "Marée & vent"}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner"); attendre(client, o["id"])
    code = valider(client, o['id'])["code"]
    dossier = tmp_path / "archives" / "Vives" / f"Marée & vent - vers 1998 ({code})"
    assert (dossier / "Fiche.txt").read_text().startswith("Marée & vent")
    for f in (dossier / f"Marée & vent - vers 1998 ({code}).jpg", tmp_path / "web" / f"{code}-800.webp"):
        with Image.open(f) as im:
            exif = im.getexif()
            utf8 = lambda v: v.encode("latin-1").decode("utf-8")  # EXIF écrit en UTF-8
            assert utf8(exif[0x013B]) == "Cécile Rolland-Haas"
            assert "Marée & vent" in utf8(exif[0x010E]) and code in exif[0x010E]
            brut = im.info.get("xmp", b"")
            brut = brut.decode() if isinstance(brut, bytes) else brut
            assert im.info.get("icc_profile")
            assert "AOSourceInvNo" in brut and "Marée &amp; vent" in brut and "vers 1998" in brut


def test_depot_d_un_vrai_fichier(client, tmp_path):
    from PIL import Image
    src = tmp_path / "vrai.jpg"
    fond = Image.new("RGB", (3000, 4000), (250, 250, 248))
    fond.paste(Image.new("RGB", (2000, 2500), (120, 60, 40)), (300, 300))
    fond.save(src, dpi=(300, 300))
    o = client.post("/api/oeuvres", json={"format": "a3"}).json()
    with open(src, "rb") as f:
        r = client.post(f"/api/oeuvres/{o['id']}/fichier", files={"fichier": ("vrai.jpg", f, "image/jpeg")})
    assert r.status_code == 200
    o = attendre(client, o["id"])
    p = o["parties"][0]
    assert p["dpi"] == 300 and abs(p["largeur_px"] - 2000) < 30
    assert client.post(f"/api/oeuvres/{o['id']}/fichier",
                       files={"fichier": ("x.gif", b"GIF", "image/gif")}).status_code == 422


def _oeuvre_peinte(w, h, graine=1):
    import random
    from PIL import Image, ImageDraw
    random.seed(graine)
    im = Image.new("RGB", (w, h), (235, 222, 200)); d = ImageDraw.Draw(im)
    for _ in range(int(w * h / 4000)):
        x, y, r = random.randint(0, w), random.randint(0, h), random.randint(4, 60)
        d.ellipse((x, y, x + r, y + r), fill=tuple(random.randint(0, 255) for _ in range(3)))
    return im


def _deposer(client, oid, img, tmp_path, nom="s.jpg", refaire=None):
    chemin = tmp_path / nom
    img.save(chemin, dpi=(300, 300), quality=95)
    url = f"/api/oeuvres/{oid}/fichier" + (f"?refaire={refaire}" if refaire else "")
    with open(chemin, "rb") as f:
        assert client.post(url, files={"fichier": (nom, f, "image/jpeg")}).status_code == 200
    return attendre(client, oid)


def test_redressement_et_cadrage_manuel(client, tmp_path):
    from PIL import Image
    vitre = Image.new("RGB", (3508, 4960), (246, 246, 242))
    oeuvre = _oeuvre_peinte(1800, 2400).rotate(-3, expand=True, fillcolor=(246, 246, 242))
    vitre.paste(oeuvre, (500, 600))
    o = client.post("/api/oeuvres", json={"format": "a3"}).json()
    o = _deposer(client, o["id"], vitre, tmp_path)
    p = o["parties"][0]
    assert abs(p["cadrage"]["angle"] - 3) < 0.3
    assert abs(p["largeur_px"] - 1800) < 40 and abs(p["hauteur_px"] - 2400) < 40
    assert p["entier"] and client.get(p["entier"]).status_code == 200
    # cadrage à la main : moitié gauche, un quart de tour
    r = client.put(f"/api/parties/{p['id']}/cadrage",
                   json={"quarts": 1, "angle": 0, "boite": [0, 0, 0.5, 1]}).json()
    q = r["parties"][0]
    assert q["cadrage"]["quarts"] == 1 and q["largeur_px"] == 2480 and q["hauteur_px"] == 3508
    # retour à l'automatique
    r = client.put(f"/api/parties/{p['id']}/cadrage?auto=true").json()
    assert abs(r["parties"][0]["cadrage"]["angle"] - 3) < 0.3


def test_assemblage_leporello(client, tmp_path):
    from PIL import Image
    grand = _oeuvre_peinte(3000, 1100, graine=5)
    morceaux = [grand.crop((0, 0, 1200, 1100)), grand.crop((900, 0, 2100, 1100)), grand.crop((1850, 0, 3000, 1100))]
    o = client.post("/api/oeuvres", json={"format": "plusieurs"}).json()
    for i, m in enumerate(morceaux):
        vitre = Image.new("RGB", (m.width + 200, m.height + 200), (246, 246, 242))
        vitre.paste(m, (100, 100))
        o = _deposer(client, o["id"], vitre, tmp_path, f"p{i}.jpg")
    o = client.post(f"/api/oeuvres/{o['id']}/assembler").json()
    asm = o["assemblage"]
    assert asm["fiable"], asm
    v = valider(client, o['id'])
    lib = f"Sans titre ({v['code']})"
    arch = tmp_path / "archives" / "Sans série" / lib
    with Image.open(arch / f"{lib}.jpg") as im:
        assert abs(im.width - 3000) < 15, im.size
    assert (arch / "Scans partiels" / f"{lib} - partie 2.jpg").exists()
    assert (arch / "Versions web" / f"{lib} - 800 px.webp").exists()
    assert (arch / "Versions web" / f"{lib} - partie 2 - 800 px.webp").exists()
    origines = sorted((arch / "Scans d'origine").iterdir())        # fichiers du scanner, intacts
    assert [f.name for f in origines] == [f"{lib} - scan d'origine {i}.jpg" for i in (1, 2, 3)]
    assert origines[0].read_bytes() == (tmp_path / "p0.jpg").read_bytes()
    assert not list((tmp_path / "archives").rglob(".en-cours-*"))
    assert abs(v["largeur_cm"] - 3000 / 300 * 2.54) < 0.3
    # refaire la fusion depuis les scans d'origine : l'ancienne est gardée, le code ne change pas
    import time
    assert [x for x in client.get("/api/catalogue").json() if x["id"] == v["id"]][0]["nb_parties"] == 3
    r = client.post(f"/api/oeuvres/{v['id']}/refaire-fusion")
    assert r.status_code == 200, r.text
    for _ in range(300):
        o = client.get(f"/api/oeuvres/{v['id']}").json()
        if not o["enregistrement"]:
            break
        assert o["enregistrement"]["etat"] != "erreur", o["enregistrement"]
        time.sleep(0.2)
    assert o["code"] == v["code"] and o["etat"] == "validee"
    anciens = list(arch.glob("Fusion précédente du *"))
    assert len(anciens) == 1 and (anciens[0] / f"{lib}.jpg").exists()
    assert (anciens[0] / "Scans partiels" / f"{lib} - partie 2.jpg").exists()
    with Image.open(arch / f"{lib}.jpg") as im:
        assert abs(im.width - 3000) < 15, im.size
    assert (arch / "Fiche.txt").exists() and len(list((arch / "Scans d'origine").iterdir())) == 3
    assert not list((tmp_path / "archives").rglob(".refonte-*"))


def test_papier_blanc_sur_capot_blanc():
    import numpy as np
    from PIL import Image, ImageDraw
    from app import imaging
    rng = np.random.default_rng(1)

    def scan(ombre, teinte=(251, 250, 247)):
        feuille = Image.new("RGB", (1500, 1000), teinte)
        d = ImageDraw.Draw(feuille)
        d.line([(600, 400), (700, 600), (800, 450)], fill=(30, 30, 40), width=4)  # un petit dessin
        if ombre:
            d.rectangle((0, 0, 1499, 999), outline=(226, 226, 222), width=2)
        vitre = Image.new("RGB", (2480, 3508), (246, 246, 242))
        vitre.paste(feuille, (30, 30))  # calée dans le coin
        a = np.asarray(vitre, dtype=np.float32) + rng.normal(0, 1.5, (3508, 2480, 1))
        return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))

    c = imaging.detecter(scan(ombre=True))
    r = imaging.appliquer(scan(ombre=True), c)
    assert "doute" not in c and abs(r.width - 1500) < 30 and abs(r.height - 1000) < 30
    c = imaging.detecter(scan(ombre=False))   # à peine plus claire que le capot : trouvée quand même
    assert "doute" not in c
    c = imaging.detecter(scan(ombre=False, teinte=(246, 246, 242)))  # exactement la couleur du capot
    assert "doute" in c                        # on prévient au lieu de cadrer en silence


def test_abreviations_de_series(client):
    noms = ["In comune", "Vives", "Vivaces", "Les petites mains", "Été"]
    abrevs = [client.post("/api/series", json={"nom": n}).json()["abrev"] for n in noms]
    assert abrevs[0] == "INC" and abrevs[1] == "VIV" and abrevs[3] == "LPM" and abrevs[4] == "ETE"
    assert len(set(abrevs)) == len(abrevs)


def test_correction_apres_validation(client, tmp_path):
    from PIL import Image
    o = client.post("/api/oeuvres", json={"format": "a3", "titre": "Premier titre", "annee": 2020}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner"); attendre(client, o["id"])
    v = valider(client, o['id'])
    original = tmp_path / "archives" / "Sans série" / f"Premier titre - 2020 ({v['code']})" / f"Premier titre - 2020 ({v['code']}).jpg"
    assert original.exists()
    avant = original.read_bytes()
    with Image.open(original) as im:
        pixels_avant = im.tobytes()
    s = client.post("/api/series", json={"nom": "Marées"}).json()
    r = client.put(f"/api/oeuvres/{o['id']}/fiche", json={"titre": "Bon titre", "serie_id": s["id"], "annee": 2021})
    assert r.status_code == 200 and r.json()["code"] == v["code"]          # le code ne bouge pas
    assert not original.parent.exists() and not original.parent.parent.exists()   # dossier déplacé
    lib = f"Bon titre - 2021 ({v['code']})"
    original = tmp_path / "archives" / "Marées" / lib / f"{lib}.jpg"
    assert (original.parent / "Versions web" / f"{lib} - 2000 px.webp").exists()
    assert "Bon titre" in (original.parent / "Fiche.txt").read_text()
    assert (tmp_path / "drive-deplacements.tsv").read_text().strip().endswith(f"Marées/{lib}")
    with Image.open(original) as im:
        assert im.tobytes() == pixels_avant                                  # image intacte
        brut = im.info["xmp"]; brut = brut.decode() if isinstance(brut, bytes) else brut
        assert "Bon titre" in brut and "Marées" in brut and "Premier titre" not in brut
        assert im.info.get("icc_profile")
    assert original.read_bytes() != avant
    with Image.open(tmp_path / "web" / f"{v['code']}-800.webp") as w:
        x = w.info["xmp"]; x = x.decode() if isinstance(x, bytes) else x
        assert "Bon titre" in x
    assert [o["code"] for o in client.get("/api/catalogue?q=bon").json()] == [v["code"]]
    assert client.get("/api/catalogue?q=marees").json()[0]["code"] == v["code"]   # sans accent
    assert client.get("/api/catalogue?q=2021").json()[0]["code"] == v["code"]


def test_extraire_equivaut_a_appliquer():
    """Le recadrage économe en mémoire donne la même image que la rotation complète."""
    import numpy as np
    from PIL import Image, ImageFilter
    from app.imaging import appliquer, extraire, taille_finale
    rng = np.random.default_rng(0)
    img = Image.fromarray((rng.random((600, 900, 3)) * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(6))
    for quarts in range(4):
        for angle in (0, 4.0, -9.5):
            cad = {"quarts": quarts, "angle": angle, "boite": [0.1, 0.15, 0.85, 0.9]}
            ref, ex = appliquer(img, cad), extraire(img, cad, fond=(255, 255, 255))
            tf = taille_finale(*img.size, cad)
            assert abs(ref.width - ex.width) <= 3 and abs(ref.height - ex.height) <= 3
            assert abs(tf[0] - ex.width) <= 1 and abs(tf[1] - ex.height) <= 1
            w, h = min(ref.width, ex.width), min(ref.height, ex.height)
            ecart = np.abs(np.asarray(ref.crop((0, 0, w, h)), float) - np.asarray(ex.crop((0, 0, w, h)), float)).mean()
            assert ecart < 4, (quarts, angle, ecart)


def test_assemblage_economie_memoire(tmp_path):
    """Assemblage depuis les fichiers, une partie à la fois, et réduit s'il est trop grand."""
    import numpy as np
    from PIL import Image
    from app import assemblage
    rng = np.random.default_rng(1)
    for sens in ("droite", "bas"):
        chemins, tailles = [], []
        for i in range(3):
            im = Image.fromarray((rng.random((400, 600, 3)) * 255).astype("uint8"))
            if sens == "bas":
                im = im.transpose(Image.Transpose.TRANSPOSE)
            c = tmp_path / f"{sens}{i}.png"; im.save(c); chemins.append(c); tailles.append(im.size)
        js = [assemblage.Jointure(100, 0, 0.9)] * 2
        plein, f = assemblage.assembler_fichiers(chemins, tailles, js, [1.0] * 3, sens)
        assert f == 1.0
        attendu = (1600, 400) if sens == "droite" else (400, 1600)
        assert plein.size == attendu
        reduit, f = assemblage.assembler_fichiers(chemins, tailles, js, [1.0] * 3, sens, max_pixels=160_000)
        assert abs(f - 0.5) < 0.01 and abs(reduit.width - attendu[0] / 2) <= 2


def test_bandes_sombres_coupees():
    from PIL import Image, ImageDraw
    from app import assemblage
    img = Image.new("RGB", (3000, 1000), (20, 20, 20))
    ImageDraw.Draw(img).rectangle((0, 150, 2999, 849), fill=(230, 225, 215))
    ImageDraw.Draw(img).rectangle((100, 300, 400, 600), fill=(10, 10, 10))   # une forme sombre de l'œuvre
    x0, y0, x1, y1 = assemblage.bords_sombres(img)
    assert (x0, x1) == (0, 3000) and abs(y0 - 150) <= 2 and abs(y1 - 850) <= 2
    assert assemblage.bords_sombres(img.transpose(Image.Transpose.TRANSPOSE), sens="bas")[0] in range(148, 153)


def test_assemblage_pleine_definition_tiff(tmp_path, monkeypatch):
    """Au-delà de la limite du JPEG : TIFF sans perte en pleine définition + JPEG réduit."""
    import numpy as np
    from PIL import Image
    from app import assemblage
    monkeypatch.setattr(assemblage, "JPEG_MAX", 1000)
    rng = np.random.default_rng(2)
    for sens in ("droite", "bas"):
        chemins, tailles = [], []
        for i in range(3):
            im = Image.fromarray((rng.random((400, 600, 3)) * 255).astype("uint8"))
            if sens == "bas":
                im = im.transpose(Image.Transpose.TRANSPOSE)
            c = tmp_path / f"{sens}{i}.jpg"; im.save(c, quality=95); chemins.append(c); tailles.append(im.size)
        js = [assemblage.Jointure(100, 0, 0.9)] * 2
        tif, jpg = tmp_path / f"{sens}.tif", tmp_path / f"{sens}.jpg"
        (W, H), f = assemblage.assembler_pleine_def(chemins, tailles, js, [1.0] * 3, sens, tif, jpg, 600,
                                                    coupes=[(0.0, 1.0), (0.05, 0.95), (0.0, 1.0)])
        long_ = 3 * 600 - 2 * 100
        assert (W if sens == "droite" else H) == long_ and abs(f - 1000 / long_) < 1e-6
        with Image.open(tif) as t:
            assert t.size == (W, H) and round(t.info["dpi"][0]) == 600
        with Image.open(jpg) as j:
            assert max(j.size) == 1000


def test_pages_de_travers_remises_paralleles():
    """Une page posée de 0,6° de travers est remise parallèle aux autres avant le raccord."""
    import numpy as np
    from PIL import Image, ImageFilter
    from app import assemblage as A
    rng = np.random.default_rng(3)
    grand = Image.fromarray((rng.random((900, 3000, 3)) * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(2))
    parties = [grand.crop((0, 0, 1200, 900)),
               grand.crop((900, 0, 2100, 900)).rotate(0.6, resample=Image.Resampling.BICUBIC, fillcolor=A.FOND),
               grand.crop((1800, 0, 3000, 900))]
    angles = A.angles_parties(A.analyser(parties))
    js = A.analyser([A.tourner_partie(p, a) for p, a in zip(parties, angles)])
    assert all(j.fiable and abs(j.angle) < 0.05 and j.score > 0.95 for j in js), js


def test_echelle_et_papier_blanc():
    """Un papier qui a un peu bougé (0,6 %) est remis à la taille des autres ; du papier blanc sans
    détail commun n'est jamais annoncé comme un raccord sûr."""
    import numpy as np
    from PIL import Image, ImageFilter
    from app import assemblage as A
    rng = np.random.default_rng(4)
    grand = Image.fromarray((rng.random((900, 3000, 3)) * 255).astype("uint8")).filter(ImageFilter.GaussianBlur(2))
    milieu = grand.crop((900, 0, 2100, 900))
    milieu = milieu.resize((round(1200 * 1.006), round(900 * 1.006)), Image.Resampling.LANCZOS)
    parties = [grand.crop((0, 0, 1200, 900)), milieu, grand.crop((1800, 0, 3000, 900))]
    js = A.analyser(parties)
    ech = A.echelles_parties(js)
    js2 = A.analyser([A.tourner_partie(p, 0, e) for p, e in zip(parties, ech)])
    assert all(abs(j.echelle - 1) < 0.002 and j.score > 0.95 for j in js2), js2
    blanc = Image.new("RGB", (1200, 900), (245, 244, 240))
    assert not A.trouver_jointure(blanc, blanc.copy()).fiable


def test_affinage_pleine_definition(tmp_path):
    """Un écart de quelques pixels laissé par l'aperçu est mesuré et rattrapé en pleine définition."""
    import cv2
    import numpy as np
    from PIL import Image, ImageFilter
    from app import affinage, assemblage as A
    rng = np.random.default_rng(5)
    grand = Image.fromarray((rng.random((150, 520, 3)) * 255).astype("uint8")).resize((5200, 1500), Image.Resampling.BICUBIC)
    a, b = grand.crop((0, 0, 3000, 1500)), grand.crop((2000, 0, 5200, 1500))   # recouvrement 1000
    ca, cb = tmp_path / "a.png", tmp_path / "b.png"
    a.save(ca); b.save(cb)
    j = A.Jointure(994, 4, 0.9, 100)            # raccord de l'aperçu, faux de 6 px et 4 px
    res = affinage.affiner([ca, cb], [j], 1.0, "droite", None, [[497] * 1500], tmp_path / "t")
    (pa, pb), _, bilan = res
    assert bilan[0]["mesures"] >= 10
    A_, B_ = cv2.imread(str(pa)), cv2.imread(str(pb))
    # après ajustement, B placé selon le raccord de l'aperçu coïncide avec A au niveau de la couture
    zone_b = B_[200:1300, 400:600].astype(float)
    zone_a = A_[204:1304, 3000 - 994 + 400:3000 - 994 + 600].astype(float)
    assert np.abs(zone_a - zone_b).mean() < 6
