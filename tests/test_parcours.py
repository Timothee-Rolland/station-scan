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
    for _ in range(1200):   # jusqu'à 2 min : l'analyse d'après scan est lente sur une petite machine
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
    assert p["etat"] == "pret" and set(p["controles"]) == {"nettete", "lumiere", "bords", "alertes"}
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
    with Image.open(arch / f"{lib}.png") as im:
        assert abs(im.width - 3000) < 15, im.size
    assert not list(arch.glob("*.jpg")) and not (arch / "Scans partiels").exists()      # pas de JPEG
    assert client.get(f"/api/parties/{v['parties'][1]['id']}/zone?x0=0.4&y0=0.4&x1=0.6&y1=0.6").status_code == 200
    assert not (arch / "Versions web").exists()                         # plus de copies web dans les archives
    origines = sorted((arch / "Scans d'origine").iterdir())        # fichiers du scanner, intacts
    assert [f.name for f in origines] == [f"{lib} - scan d'origine {i}.jpg" for i in (1, 2, 3)]
    assert origines[0].read_bytes() == (tmp_path / "p0.jpg").read_bytes()
    assert not list((tmp_path / "archives").rglob(".en-cours-*"))
    assert abs(v["largeur_cm"] - 3000 / 300 * 2.54) < 0.3
    # refaire la fusion depuis les scans d'origine : l'ancienne part à la corbeille, le code ne change pas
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
    assert not list(arch.glob("Fusion précédente du *"))              # l'ancienne : à la corbeille
    anciens = list((tmp_path / "corbeille").glob(f"oeuvre-{v['id']}-*-fusion-du-*"))
    assert len(anciens) == 1 and (anciens[0] / f"{lib}.png").exists()
    with Image.open(arch / f"{lib}.png") as im:
        assert abs(im.width - 3000) < 15, im.size
    assert (arch / "Fiche.txt").exists() and len(list((arch / "Scans d'origine").iterdir())) == 3
    assert not list((tmp_path / "archives").rglob(".refonte-*"))

    # modifier titre, série, date et technique : tout suit, les images ne sont pas retouchées
    from app import main
    def lire(f):
        with Image.open(f) as im:
            return im.convert("RGBA").tobytes(), str(im.info["xmp"]), im.getexif().get_ifd(0x8769)[0x9003]
    web = tmp_path / "web"
    avant = {f.name: lire(f)[0] for f in web.glob(f"{v['code']}-*.webp")}
    maitre = lire(arch / f"{lib}.png")[0]
    s = client.post("/api/series", json={"nom": "Carnets"}).json()
    corps = {"titre": "Bords de Loire", "serie_id": s["id"], "annee": 2022, "techniques": [4]}
    main._enregistrements[v["id"]] = {"etat": "en_cours", "debut": 0, "etape": "x"}
    assert client.put(f"/api/oeuvres/{v['id']}/fiche", json=corps).status_code == 409      # fusion en cours
    main._enregistrements.pop(v["id"])
    with main.db.tx() as c:
        c.execute("UPDATE oeuvres SET validee_le='2024-03-05 10:11:12' WHERE id=?", (v["id"],))
    r = client.put(f"/api/oeuvres/{v['id']}/fiche", json=corps)
    assert r.status_code == 200
    code = r.json()["code"]                     # code provisoire « XX » remplacé, l'année étant connue
    assert code != v["code"] and "-22-" in code
    avant = {f.name.replace(v["code"], code, 1): b for f, b in ((web / n, b) for n, b in avant.items())}
    v = dict(v, code=code)
    ancien_lib, lib = lib, f"Bords de Loire - 2022 ({code})"
    assert not arch.exists()
    arch = tmp_path / "archives" / "Carnets" / lib
    assert not [f for f in arch.rglob("*") if f.name.startswith(ancien_lib)]
    assert [f.read_bytes() for f in sorted((arch / "Scans d'origine").iterdir())] == \
        [(tmp_path / f"p{i}.jpg").read_bytes() for i in range(3)]                        # contenu intact
    assert lire(arch / f"{lib}.png")[0] == maitre
    fichiers = [arch / f"{lib}.png", *web.glob(f"{v['code']}-*.webp")]
    assert len(fichiers) == 1 + 9
    for f in fichiers:
        _, x, date = lire(f)
        assert "Bords de Loire" in x and "Carnets" in x and "Aquarelle" in x and "2022" in x, f
        assert date == "2024:03:05 10:11:12"                                             # date du scan gardée
    assert "partie 2 sur 3" in lire(web / f"{v['code']}-p2-800.webp")[1]
    assert {f.name: lire(f)[0] for f in web.glob(f"{v['code']}-*.webp")} == avant
    # retirer la série : elle ne reste nulle part
    assert client.put(f"/api/oeuvres/{v['id']}/fiche", json=dict(corps, serie_id=None)).status_code == 200
    arch = tmp_path / "archives" / "Sans série" / lib
    assert "Carnets" not in (arch / "Fiche.txt").read_text() + (arch / ".fiche.json").read_text()
    assert "Carnets" not in lire(arch / f"{lib}.png")[1]


def test_premiere_disposition_des_archives(tmp_path):
    from app import rangement
    code = "G-LEP-XX-001"
    for f in (f"{code}.jpg", "fiche.json", f"parties/{code}-p1.jpg", f"parties/{code}-p10.jpg",
              f"web/{code}-2000.webp", f"web/{code}-p10-800.webp"):
        (tmp_path / f).parent.mkdir(exist_ok=True); (tmp_path / f).write_text("x")
    rangement.moderniser(tmp_path, code)
    rangement.renommer(tmp_path, code, "Essai (C)")
    assert sorted(str(f.relative_to(tmp_path)) for f in tmp_path.rglob("*") if f.is_file()) == sorted([
        "Essai (C).jpg", ".fiche.json", "Scans partiels/Essai (C) - partie 1.jpg", "Scans partiels/Essai (C) - partie 10.jpg"])
    assert sorted(rangement.trouver_parties(tmp_path)) == [1, 10]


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


def test_code_provisoire_remplace_quand_l_annee_est_connue(client, tmp_path):
    o = client.post("/api/oeuvres", json={"format": "a3", "titre": "Sans date"}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner"); attendre(client, o["id"])
    v = valider(client, o["id"])
    assert "-XX-" in f"-{v['code']}-"
    r = client.put(f"/api/oeuvres/{o['id']}/fiche", json={"titre": "Avec date", "annee": 2019})
    nouveau = r.json()["code"]
    assert r.status_code == 200 and nouveau != v["code"] and "19" in nouveau
    assert not list((tmp_path / "web").glob(f"{v['code']}-*"))           # versions web renommées
    assert (tmp_path / "web" / f"{nouveau}-800.webp").exists()
    lib = f"Avec date - 2019 ({nouveau})"
    arch = tmp_path / "archives" / "Sans série" / lib
    assert arch.is_dir() and not list(arch.rglob(f"*({v['code']})*"))   # plus aucun fichier à l'ancien code
    import json
    assert json.loads((arch / ".fiche.json").read_text())["codes_precedents"] == [v["code"]]
    # le code provisoire libéré n'est jamais redonné à une autre œuvre
    o2 = client.post("/api/oeuvres", json={"format": "a3", "titre": "Autre sans date"}).json()
    client.post(f"/api/oeuvres/{o2['id']}/scanner"); attendre(client, o2["id"])
    assert valider(client, o2["id"])["code"] != v["code"]
    # une fois l'année connue, le code ne bouge plus
    r = client.put(f"/api/oeuvres/{o['id']}/fiche", json={"titre": "Avec date", "annee": 2018})
    assert r.json()["code"] == nouveau


def test_dossiers_des_archives(client, tmp_path):
    o = client.post("/api/oeuvres", json={"format": "a3", "titre": "Vue", "annee": 2021}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner"); attendre(client, o["id"])
    v = valider(client, o["id"])
    r = client.get("/api/dossiers").json()
    assert [d["nom"] for d in r["dossiers"]] == ["Sans série"] and r["parents"][0]["nom"] == "Archives"
    serie = client.get("/api/dossiers?chemin=" + r["dossiers"][0]["chemin"]).json()
    d = serie["dossiers"][0]
    assert d["oeuvre"] and d["vignette"] and d["nom"] == f"Vue - 2021 ({v['code']})"
    dans = client.get("/api/dossiers", params={"chemin": d["chemin"]}).json()
    assert dans["oeuvre"]["code"] == v["code"] and len(dans["parents"]) == 3
    assert client.get(dans["oeuvre"]["image"]).headers["content-type"] == "image/webp"   # image légère en tête
    fiche = client.get(f"/api/catalogue/{dans['oeuvre']['id']}").json()
    assert fiche["code"] == v["code"] and fiche["dossier"] == d["chemin"] and client.get(fiche["image"]).status_code == 200
    assert client.get("/api/catalogue/99999").status_code == 404
    for adresse in ("/oeuvres", f"/oeuvres/{fiche['id']}-{v['code']}", "/dossiers", "/dossiers/Sans%20s%C3%A9rie/x", "/nouvelle"):
        rep = client.get(adresse)
        assert rep.status_code == 200 and "app.js" in rep.text, adresse      # chaque écran a son adresse
    noms = [f["nom"] for f in dans["fichiers"]]
    assert "Fiche.txt" in noms and not any(n.startswith(".") for n in noms)
    assert {x["nom"] for x in dans["dossiers"]} >= {"Scans d'origine"}
    for f in dans["fichiers"]:
        assert client.get(f["url"]).status_code == 200
        if f["vignette"]:
            assert client.get(f["vignette"]).status_code == 200
    orig = client.get("/api/dossiers", params={"chemin": d["chemin"] + "/Scans d'origine"}).json()["fichiers"][0]
    assert client.get(orig["vignette"]).headers["content-type"] == "image/webp"
    assert client.get("/api/dossiers?chemin=../..").status_code == 404           # pas de sortie des archives
    cache = tmp_path / "archives" / "Sans série" / ".en-cours-x"; cache.mkdir()
    assert client.get("/api/dossiers", params={"chemin": "Sans série/.en-cours-x"}).status_code == 404
    pv = tmp_path / "archives" / "Sans série" / d["nom"] / "Pages"
    pv.mkdir()
    for n in (10, 2, 1):
        (pv / f"x - partie {n} - 800 px.webp").write_bytes(b"")
    noms = [f["nom"] for f in client.get("/api/dossiers", params={"chemin": d["chemin"] + "/Pages"}).json()["fichiers"]]
    assert [n for n in noms if n.startswith("x - ")] == [f"x - partie {n} - 800 px.webp" for n in (1, 2, 10)]
    assert client.get("/api/dossiers/vignette?chemin=../db.sqlite").status_code == 404


def test_reduite_tranches_comme_libvips(tmp_path):
    """Versions web lues dans les tranches : même résultat que par libvips, dans les deux sens."""
    import numpy as np
    from app import fusion
    rng = np.random.default_rng(3)
    for sens in ("droite", "bas"):
        fichiers = []
        for i, n in enumerate((700, 1300, 450)):
            w, h = (n, 900) if sens != "bas" else (900, n)
            px = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
            px[:40, :, 3] = 0; px[px[..., 3] == 0, :3] = 0
            f = tmp_path / f"{sens}-{i}-{w}x{h}.rvba"
            f.write_bytes(px.tobytes()); fichiers.append(f)
        boite = (35, 20, 2410, 870)           # repère horizontal, comme fusionner()
        a = np.asarray(fusion.reduite_tranches(fichiers, boite, sens, 300)).astype(int)
        b = np.asarray(fusion._reduire(fusion._toile(fichiers, boite, sens), 300)).astype(int)
        assert a.shape == b.shape and np.abs(a - b).max() <= 1, (sens, np.abs(a - b).max())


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


def test_bandes_sombres_coupees():
    from PIL import Image, ImageDraw
    from app import assemblage
    img = Image.new("RGB", (3000, 1000), (20, 20, 20))
    ImageDraw.Draw(img).rectangle((0, 150, 2999, 849), fill=(230, 225, 215))
    ImageDraw.Draw(img).rectangle((100, 300, 400, 600), fill=(10, 10, 10))   # une forme sombre de l'œuvre
    x0, y0, x1, y1 = assemblage.bords_sombres(img)
    assert (x0, x1) == (0, 3000) and abs(y0 - 150) <= 2 and abs(y1 - 850) <= 2
    assert assemblage.bords_sombres(img.transpose(Image.Transpose.TRANSPOSE), sens="bas")[0] in range(148, 153)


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


# ---------- détourage et fusion en pleine définition ----------

def _peinture(w, h, graine=5, cases=30):
    """Peinture colorée à grands motifs, avec une large bande presque noire qui touche le bord bas."""
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(graine)
    a = (60 + rng.random((h // cases + 1, w // cases + 1, 3)) * 190).astype("uint8")
    im = np.asarray(Image.fromarray(a).resize((w, h), Image.Resampling.BICUBIC)).copy()
    im[h - 90:, w // 4: w // 2] = (22, 34, 26)         # vert très sombre, jusqu'au ras du papier
    return im


def _sur_capot_ouvert(papier, marge=180, onde=14, doigt=True, gauche=True, droite=True, biais=0.0):
    """Le papier sur le fond noir du scanner, bords haut et bas ondulés, un doigt en bas.
    Renvoie (scan, bord du haut, bord du bas) en px du scan."""
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(9)
    h, w = papier.shape[:2]
    H = h + 2 * marge
    scan = np.clip(rng.normal(5, 1.5, (H, w, 3)), 0, 12).astype("uint8")
    x = np.arange(w)
    haut = marge + onde * np.sin(x / 260) + biais * x
    bas = marge + h - 2 * onde + onde * np.sin(x / 340 + 1) + biais * x
    y = np.arange(H)[:, None]
    dedans = (y >= haut[None]) & (y <= bas[None])
    corps = np.zeros_like(scan); corps[marge - onde:marge - onde + h] = papier[:H - marge + onde]
    if biais or onde:
        corps[:marge - onde] = papier[0]; corps[marge - onde + h:] = papier[-1]
    if doigt:
        d = ((x - w * 0.7) / 130.0) ** 2 + ((y - (bas.mean() + 40)) / 150.0) ** 2 < 1
        scan[d] = (176, 124, 100)
    scan[dedans] = corps[dedans]
    for ouvert, tranche in ((gauche, slice(0, 120)), (droite, slice(w - 120, w))):
        if ouvert:
            scan[:, tranche] = 5
    return Image.fromarray(scan), haut, bas


def test_detourage_bord_ondule_peinture_sombre_et_doigt():
    import numpy as np
    from app import detourage
    scan, haut, bas = _sur_capot_ouvert(_peinture(3600, 2400))
    c = detourage.contour(np.asarray(scan)[..., ::-1])
    assert c is not None and set(c.visibles) == {"haut", "bas", "gauche", "droite"}
    x = np.arange(200, 3400)
    eh, eb = c.haut[x] - haut[x], bas[x] - c.bas[x]
    doigt = np.abs(x - 3600 * 0.7) < 220
    assert np.percentile(np.abs(eh), 99) < 4, np.percentile(np.abs(eh), 99)
    assert np.percentile(np.abs(eb[~doigt]), 99) < 4              # peinture sombre comprise
    sombre = (x > 950) & (x < 1750)
    assert eb[sombre].max() < 4                                    # rien de mangé dans la bande sombre
    assert np.abs(eb[doigt]).max() < 12                            # le doigt ne compte pas comme du papier
    assert abs(np.median(c.gauche[600:2000]) - 120) < 3 and abs(np.median(c.droite[600:2000]) - 3479) < 3


def test_couverture_du_carnet_gardee():
    """Carnet : la couverture gris neutre qui dépasse autour du papier reste ; seul le fond du scanner part."""
    import numpy as np
    from app import detourage
    W, H, l = 4000, 2400, 40
    papier = _peinture(W - 600, 1600)
    papier[:, :12] = papier[:12] = 245
    papier[-300:, 1200:2200] = (40, 62, 44)                # peinture sombre large, au ras du bord bas
    scan = np.full((H, W, 3), 5, np.uint8)
    scan[300 - l:1900 + l, 600 - l:] = 48                 # couverture
    scan[300:1900, 600:] = papier
    c = detourage.contour(scan)
    assert c is not None
    assert np.abs(c.haut[1000:-300] - (300 - l)).max() < 4
    assert np.abs(c.gauche[700:1500] - (600 - l)).max() < 4
    bas = c.bas[1000:-300]
    assert np.abs(bas - (1899 + l)).max() < 4, (bas.min(), bas.max())


def _scan_couverture(vague, rayon=150, l=40):
    """Scan d'un carnet : papier clair, couverture sombre à coin arrondi dont la toile gondole de ± `vague` px."""
    import numpy as np
    W, H, x0, y0, y1 = 4000, 2400, 560, 260, 1940
    X, Y = np.meshgrid(np.arange(W, dtype="float32"), np.arange(H, dtype="float32"))
    ondeX, ondeY = vague * np.sin(X / 45), vague * np.sin(Y / 45)
    dx, dh, db = X - x0 - ondeY, Y - y0 - ondeX, y1 - Y - ondeX
    dy = np.minimum(dh, db)
    coin = (dx < rayon) & (dy < rayon)
    dedans = np.where(coin, np.hypot(rayon - dx, rayon - dy) < rayon, (dx > 0) & (dy > 0))
    scan = np.full((H, W, 3), 5, np.uint8)
    scan[dedans] = 45
    papier = dedans & (dx > l) & (dy > l) & ~(coin & (np.hypot(rayon - dx, rayon - dy) > rayon - l))
    scan[papier] = 240
    return scan, (x0, y0, y1)


def _bord_visible(c, cote):
    """La ligne où la découpe est à moitié transparente, depuis le haut ou la gauche."""
    from app import detourage
    return getattr(c, cote) + detourage.BORD_RETRAIT_PX * (-1 if cote in ("bas", "droite") else 1)


def test_couverture_suivie_au_bord_reel():
    """La découpe d'une couverture passe sur le vrai bord de la toile, sans rien rogner, gondolages compris."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(4)
    c = detourage.contour(scan)
    onde = 4 * np.sin(np.arange(4000) / 45)
    for v, vrai, i in ((_bord_visible(c, "haut"), y0 + onde, np.arange(900, 3400)),
                       (_bord_visible(c, "bas"), y1 - onde, np.arange(900, 3400)),
                       (_bord_visible(c, "gauche"), x0 + onde, np.arange(600, 1600))):
        assert np.abs(v[i] - vrai[i]).max() < 1.8 and abs(np.mean(v[i] - vrai[i])) < 1
    scan, _ = _scan_couverture(0)
    t = np.arange(8, 140)                                   # l'arrondi
    arc = _bord_visible(detourage.contour(scan), "haut")[x0 + t]
    assert np.abs(arc - (y0 + 150 - np.sqrt(150 ** 2 - (150 - t) ** 2))).max() < 3


def test_couverture_poussiere_et_plis():
    """Une poussière collée sous la toile ne fait pas de bosse, un pli sombre de l'arrondi pas de fente."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(0)
    net = detourage.contour(scan)
    sale = scan.copy()
    sale[y1:y1 + 11, 2000:2014] = 40
    for k in (60, 100):                                     # plis en biais, jusqu'au papier
        for i in range(60):
            x, y = x0 + i, y0 + k + i // 2
            zone = sale[y:y + 12, x]
            zone[zone[:, 0] == 45] = 6
    c = detourage.contour(sale)
    assert np.abs(c.bas[1900:2100] - net.bas[1900:2100]).max() < 1
    assert np.abs(c.haut[x0 + 10:x0 + 400] - net.haut[x0 + 10:x0 + 400]).max() < 5
    assert np.abs(c.gauche[y0 + 10:y0 + 400] - net.gauche[y0 + 10:y0 + 400]).max() < 5


def test_couverture_creux_avant_le_coin():
    """Un pli sombre et large juste avant l'arrondi ne creuse pas le bord : un coin de carnet est bombé."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(0)
    net = _bord_visible(detourage.contour(scan), "gauche")
    for i in range(80):                                     # 80 px de long, 5 px de profond
        p = round(5 * np.sin(np.pi * i / 80))
        scan[y0 + 130 + i, x0 - 2:x0 + 4 + p] = 5
    v = _bord_visible(detourage.contour(scan), "gauche")[y0 + 110:y0 + 240]
    assert np.abs(v - net[y0 + 110:y0 + 240]).max() < 2.5


def test_bord_de_papier_pas_lisse():
    """Hors couverture, rien ne change : le bord d'un papier qui ondule est suivi au plus près."""
    import numpy as np
    from app import detourage
    W, H = 4000, 2400
    bord = 300 + 6 * np.sin(np.arange(W) / 80)
    scan = np.full((H, W, 3), 5, np.uint8)
    y = np.arange(H)[:, None]
    scan[(y > bord[None]) & (y < 1900)] = 235
    scan[:, :400] = scan[:, 3600:] = 5
    c = detourage.contour(scan)
    assert np.abs(c.haut[600:3400] - bord[600:3400]).max() < 2.5


def test_halo_gris_devant_la_couverture():
    """Un reflet gris pâle du scanner sous une couverture n'est pas une main : la couverture reste entière."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(0, l=12)
    bande = scan[:, 1500:1590]
    bande[y1 + 1:y1 + 280] = 16
    c = detourage.contour(scan)
    assert not c.mains["bas"]
    assert np.abs(c.bas[1400:1700] - y1).max() < 5


@pytest.mark.parametrize("bas_main", [1250, 1700])
def test_main_contre_la_vitre(bas_main):
    """Une main qui cache le côté droit jusqu'au bord de la vitre : le bord du papier est quand même suivi."""
    import numpy as np
    from app import detourage
    W, H = 3600, 2400
    scan = np.full((H, W, 3), 5, np.uint8)
    scan[700:bas_main, 3000:] = (120, 84, 70)
    papier = _peinture(3200, 1600); papier[:, -150:] = 240
    scan[300:1900, :3200] = papier
    c = detourage.contour(scan)
    assert c is not None and "droite" in c.visibles
    assert np.abs(np.r_[c.droite[400:650], c.droite[1780:1840]] - 3200).max() < 4


def test_main_contre_la_vitre_doigts_inclines():
    """Les doigts dépassent en biais de part et d'autre de la paume collée à la vitre : pas de bande noire au bout."""
    import cv2
    import numpy as np
    from app import detourage
    W, H = 3600, 2400
    scan = np.full((H, W, 3), 5, np.uint8)
    cv2.fillPoly(scan, [np.array([(3150, 540), (W, 820), (W, 1600), (3150, 1835)])], (60, 42, 35))
    papier = _peinture(3200, 1600); papier[:, -150:] = 240
    scan[300:1900, :3200] = papier
    c = detourage.contour(scan)
    assert c is not None and "droite" in c.visibles
    assert np.abs(c.droite[350:1850] - 3200).max() < 6


@pytest.mark.parametrize("milieu", [True, False])
def test_main_sombre_contre_la_couverture(milieu):
    """Une main très sombre, entre la vitre et une couverture toute proche, n'est pas gardée avec elle, et la
    couverture reste entière jusqu'à son coin."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(0)
    scan = scan[:, x0 - 52:].copy()
    a, z = (y0 + 500, y0 + 900) if milieu else (y1 - 480, y1 - 150)
    scan[a:z, :44] = (28, 15, 10)
    c = detourage.contour(scan)
    assert np.abs(c.gauche[a - 100:(z + 100 if milieu else z)] - 52).max() < 8


def test_main_sur_le_coin_de_la_couverture():
    """Une main posée sur l'arrondi du carnet ne remplit pas le coin : la découpe suit la toile."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(0)
    net = detourage.contour(scan)
    avec = scan.copy()
    Y, X = np.mgrid[:scan.shape[0], :scan.shape[1]]
    ombre = 6                                               # un filet noir sépare toujours la main de la toile
    toile = np.zeros(scan.shape[:2], bool)
    toile[ombre:, :] |= scan[:-ombre, :, 0] > 20
    toile[:, :-ombre] |= scan[:, ombre:, 0] > 20
    toile |= scan[..., 0] > 20
    avec[(Y > y1 - 110) & (X > x0 - 200) & (X < x0 + 1200) & ~toile] = (40, 60, 90)
    c = detourage.contour(avec)
    assert np.abs(c.bas[x0 + 15:x0 + 400] - net.bas[x0 + 15:x0 + 400]).max() < 8
    assert np.abs(c.gauche[y1 - 600:y1 - 15] - net.gauche[y1 - 600:y1 - 15]).max() < 8


def test_couverture_jusqu_au_bord_de_la_vitre():
    """Le carnet posé contre le bord de la vitre : son petit côté n'est pas vu, ses coins restent arrondis."""
    import numpy as np
    from app import detourage
    scan, (x0, y0, y1) = _scan_couverture(0)
    net = detourage.contour(scan)
    coupe = x0 + 2
    c = detourage.contour(scan[:, coupe:].copy())
    assert "gauche" not in c.visibles
    for cote in ("haut", "bas"):
        assert np.abs(getattr(c, cote)[40:2500] - getattr(net, cote)[coupe + 40:coupe + 2500]).max() < 4


def test_encoche_au_bout_de_la_couverture():
    """Un pli sombre creuse l'arrondi là où la couverture finit contre les pages : il est comblé."""
    import numpy as np
    from app import detourage
    q = np.full(4000, 260., "float32")
    q[1950:2000], q[2000:] = 270, 310
    net = q.copy()
    q[1900:1950] = 295
    detourage._combler_bout(q, 1900)
    assert np.abs(q - net).max() <= 10


def test_pas_de_detourage_sur_capot_blanc():
    import numpy as np
    from app import detourage
    scan = np.full((1500, 2000, 3), 246, "uint8")
    scan[200:1300, 300:1700] = _peinture(1400, 1100)
    assert detourage.contour(scan) is None


def test_bord_doux_sans_noir_du_scanner():
    """Le bord passe de 0 à 1 en pente douce, et la couleur y vient du papier, jamais du fond noir."""
    import numpy as np
    from app import detourage
    W, H = 400, 300
    c = detourage.Contour(np.full(W, 50., "float32"), np.full(W, 250., "float32"),
                          np.full(H, 40., "float32"), np.full(H, 360., "float32"), detourage.COTES)
    y = np.arange(40, 70, dtype="float32")
    a = c.alpha(np.full_like(y, 200), y)
    assert a[0] == 0 and a[-1] == 1 and (np.diff(a) >= 0).all()
    assert 3 <= ((a > 0) & (a < 1)).sum() <= 6
    _, ry = c.rentrer(np.full_like(y, 200), y)
    assert ry.min() >= 50 + detourage.BORD_COULEUR_PX


def _scans_leporello(tmp_path, sens="droite", deforme=True):
    """Trois scans d'une même peinture, recouvrements différents, papier un peu déformé d'un scan à l'autre."""
    import cv2
    import numpy as np
    from PIL import Image
    grand, _, _ = _sur_capot_ouvert(_peinture(6000, 1500), doigt=False)
    a = np.asarray(grand)
    H = a.shape[0]
    chemins = []
    for i, (x0, x1, dy) in enumerate(((0, 2600, 0), (2000, 4400, 9), (3900, 6000, -6))):
        X, Y = np.meshgrid(np.arange(x1 - x0, dtype="float32"), np.arange(H, dtype="float32"))
        onde = 4 * np.sin(Y / 300 + i) if deforme and i else 0
        s = cv2.remap(a, X + x0 + onde, Y + dy, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        im = Image.fromarray(s)
        if sens == "bas":
            im = im.transpose(Image.Transpose.TRANSPOSE)
        chemins.append(tmp_path / f"{sens}-{i}.png"); im.save(chemins[-1], dpi=(300, 300))
    return chemins, a


@pytest.mark.parametrize("sens", ["droite", "bas"])
def test_fusion_detouree(tmp_path, sens):
    """Raccords déformés rattrapés, fond transparent, aucun trou."""
    import numpy as np
    from PIL import Image
    from app import assemblage as A, fusion
    chemins, vrai = _scans_leporello(tmp_path, sens)
    apercus, cadres, ref = [], [], None
    for c in chemins:
        a, cad, ref = fusion.apercu(c, {"quarts": 0, "angle": 0, "boite": [0, 0, 1, 1]}, False, sens, ref)
        apercus.append(a); cadres.append(cad)
    js = A.analyser(apercus, sens)
    assert all(j.fiable for j in js), js
    js = [A._a_l_echelle(j, ref) for j in js]
    tr, boite, bilan = fusion.fusionner(chemins, cadres, [0.0] * 3, js, sens, tmp_path / "t")
    assert all(b["blocs"] > 20 and b["ecart"] < 0.6 and b["saut"] < 0.5 and b["saut_max"] < 1.5 for b in bilan), bilan
    png = tmp_path / "x.png"
    W, H = fusion.ecrire(tr, boite, sens, png, 300)
    with Image.open(png) as im:
        assert im.mode == "RGBA" and im.size == (W, H) and round(im.info["dpi"][0]) == 300
        z = np.asarray(im)
    if sens == "bas":
        z = z.transpose(1, 0, 2)
    assert abs(z.shape[1] - 5760) < 12, z.shape                  # 6000 moins les deux bandes noires
    assert (z[..., :3][z[..., 3] == 0] == 0).all()
    milieu = z[100:-100, 20:-20, 3]
    assert milieu.min() == 255                                      # pas de trou, coutures comprises
    clair = z[..., :3][z[..., 3] > 250].max(1) > 18
    assert clair.mean() > 0.9999                                    # pas de noir du scanner gardé


@pytest.mark.parametrize("tour", ["ROTATE_90", "ROTATE_270"])
def test_scan_couche_remis_droit(client, tmp_path, tour):
    """Un scan enregistré couché au milieu d'un leporello est tourné du côté qui raccorde."""
    from PIL import Image
    chemins, _ = _scans_leporello(tmp_path)
    o = client.post("/api/oeuvres", json={"format": "plusieurs"}).json()
    for i, c in enumerate(chemins):
        with Image.open(c) as im:
            im = im.convert("RGB")
        if i == 1:
            im = im.transpose(getattr(Image.Transpose, tour))
        _deposer(client, o["id"], im, tmp_path, f"c{i}.jpg")
    asm = client.post(f"/api/oeuvres/{o['id']}/assembler").json()["assemblage"]
    assert asm["fiable"], asm
    assert [c["quarts"] for c in asm["cadres"]] == [0, 1 if tour == "ROTATE_90" else 3, 0]


def test_lot_suspect_signale(client, tmp_path):
    """Même scan deux fois, puis une page d'une autre œuvre : signalés à l'écran de vérification."""
    from PIL import Image
    chemins, _ = _scans_leporello(tmp_path, deforme=False)
    autre, _, _ = _sur_capot_ouvert(_peinture(2400, 1500, graine=11), doigt=False)
    o = client.post("/api/oeuvres", json={"format": "plusieurs"}).json()
    for i, im in enumerate([Image.open(chemins[0]), Image.open(chemins[0]), Image.open(chemins[1]),
                            Image.open(chemins[2]), autre]):
        _deposer(client, o["id"], im.convert("RGB"), tmp_path, f"s{i}.jpg")
    t = client.post(f"/api/oeuvres/{o['id']}/assembler").json()["assemblage"]["avertissements"]
    assert len(t) == 2 and "1 et 2 montrent la même chose" in t[0] and "4 et 5 ne se raccordent pas" in t[1], t


def test_alertes_juste_apres_le_scan(client, tmp_path):
    """Bon enchaînement : pas d'alerte. Partie qui ne suit pas : à refaire tout de suite ; « Garder ce scan »
    fait taire l'alerte, et refaire la partie la recalcule."""
    from PIL import Image
    chemins, _ = _scans_leporello(tmp_path, deforme=False)
    pages = [Image.open(c).convert("RGB") for c in chemins]
    o = client.post("/api/oeuvres", json={"format": "plusieurs"}).json()
    alertes = lambda o, n: [p for p in o["parties"] if p["numero"] == n][0]["controles"]["alertes"]
    for i in (0, 1):
        o = _deposer(client, o["id"], pages[i], tmp_path, f"a{i}.jpg")
        assert "raccord" not in alertes(o, i + 1), alertes(o, i + 1)
    o = _deposer(client, o["id"], pages[1], tmp_path, "encore.jpg")
    assert "même scan" in alertes(o, 3)["raccord"]["texte"]
    p3 = [p for p in o["parties"] if p["numero"] == 3][0]
    o = client.post(f"/api/parties/{p3['id']}/garder").json()
    assert alertes(o, 3) == {}
    o = _deposer(client, o["id"], pages[2], tmp_path, "a2.jpg", refaire=3)
    assert "raccord" not in alertes(o, 3)


def test_alerte_main_et_page_soulevee(tmp_path):
    import numpy as np
    from PIL import Image
    from app import controle
    W, H = 4000, 2400
    for leve, main in ((0, False), (70, False), (0, True)):
        u = np.clip((np.arange(W) - 3500) / 500, 0, 1) * leve
        y = np.arange(H)[:, None]
        scan = np.full((H, W, 3), 5, np.uint8)
        if main:
            scan[1500:, 1500:2300] = (190, 150, 120)
        dedans = (y > 400 + u[None]) & (y < 2000 - u[None])
        scan[dedans] = np.broadcast_to(_peinture(W, H, cases=120), scan.shape)[dedans]
        f = tmp_path / "p.png"; Image.fromarray(scan).save(f)
        assert set(controle.apres_scan(f, 600)) == ({"soulevee"} if leve else {"main"} if main else set())


def test_metadonnees_png(tmp_path):
    from PIL import Image
    from app import imaging, metadonnees
    f = tmp_path / "a.png"
    im = Image.new("RGBA", (60, 40), (200, 30, 90, 128)); im.save(f)
    d = metadonnees.description({"code": "A-1", "titre": "Marée", "techniques_noms": []})
    for titre in ("Marée", "Vent"):                                # deux fois : remplace, n'ajoute pas
        d["titre"] = titre
        metadonnees.reecrire_png(f, metadonnees.exif(d, 600).tobytes(), metadonnees.xmp(d, 600), imaging._SRGB, 600)
    with Image.open(f) as r:
        r.load()
        assert list(r.getdata()) == list(im.getdata()) and r.info["icc_profile"] == imaging._SRGB
        assert round(r.info["dpi"][0]) == 600 and "Vent" in str(r.info["xmp"]) and "Marée" not in str(r.info["xmp"])
        assert r.getexif()[0x0131] == "Station de scan atelier"
    assert f.read_bytes().count(b"eXIf") == 1


def test_oeuvre_simple_detouree(client, tmp_path):
    """Une seule feuille sur capot ouvert : PNG transparent, suivi par la correction de fiche."""
    from PIL import Image
    scan, _, _ = _sur_capot_ouvert(_peinture(2400, 1600))
    o = client.post("/api/oeuvres", json={"format": "a3", "titre": "Feuille"}).json()
    o = _deposer(client, o["id"], scan, tmp_path)
    v = valider(client, o["id"])
    arch = tmp_path / "archives" / "Sans série" / f"Feuille ({v['code']})"
    with Image.open(arch / f"Feuille ({v['code']}).png") as im:
        assert im.mode == "RGBA" and abs(im.width - 2160) < 12 and im.getpixel((1, 1))[3] == 0
        assert im.getpixel((im.width // 2, im.height // 2))[3] == 255
        assert abs(v["largeur_cm"] - im.width / 300 * 2.54) < 0.1
    with Image.open(tmp_path / "web" / f"{v['code']}-800.webp") as im:
        assert im.mode == "RGBA"
    r = client.put(f"/api/oeuvres/{o['id']}/fiche", json={"titre": "Autre"})
    assert r.status_code == 200
    arch = tmp_path / "archives" / "Sans série" / f"Autre ({v['code']})"
    with Image.open(arch / f"Autre ({v['code']}).png") as im:
        im.load(); assert "Autre" in str(im.info["xmp"]) and im.info.get("icc_profile")
    assert not list(arch.glob("*.jpg"))


def test_peinture_brun_gris_au_bord_gardee():
    """Une peinture brun-gris presque neutre qui touche le bord haut d'une page intérieure n'est pas
    rognée : le bord reste sur la ligne du papier."""
    import numpy as np
    from app import detourage
    W, H = 3600, 2400
    scan = np.full((H, W, 3), 5, np.uint8)
    papier = _peinture(3400, 1600)
    papier[:60, 400:2400] = (66, 70, 73)          # bande brun-gris de 60 px au ras du bord, sur 2000 px
    scan[300:1900, 100:3500] = papier
    c = detourage.contour(scan)
    assert c is not None
    assert np.abs(_bord_visible(c, "haut")[500:2300] - 300).max() < 4


def test_vert_olive_au_bord_d_une_couverture_garde():
    """Page de couverture : là où une peinture vert olive sombre touche directement le fond (sans bande
    de couverture devant), elle n'est pas rognée de la largeur de couverture mesurée à côté."""
    import numpy as np
    from app import detourage
    W, H, l = 4000, 2400, 40
    papier = _peinture(W - 600, 1600)
    papier[:, :12] = papier[:12] = 245
    papier[-40:, 1200:2400] = 250
    papier[-26:, 1200:2400] = (50, 68, 60)                 # liseré vert olive : 68 au plus, teinte 18
    scan = np.full((H, W, 3), 5, np.uint8)
    scan[300 - l:1900 + l, 600 - l:] = 48                 # couverture
    scan[1900:1900 + l, 1800:3000] = 5                    # … absente sous la peinture
    scan[300:1900, 600:] = papier
    c = detourage.contour(scan)
    assert c is not None
    bas = c.bas[1900:2900]
    assert np.abs(bas - 1900).max() < 5, (bas.min(), bas.max())


def test_bord_du_papier_suivi_devant_une_main():
    """Une main large tient la feuille par le bas, là où le papier s'incurve : le bord suit le papier."""
    import numpy as np
    from app import detourage
    W, H = 4000, 2400
    x, y = np.arange(W), np.arange(H)[:, None]
    bas = 1800 + 45 * np.sin(x / 900)
    scan = np.full((H, W, 3), 5, np.uint8)
    scan[1500:, 2300:3300] = (120, 150, 190)              # une main, jusqu'au bord de la vitre
    scan[1500:, 600:1100] = (46, 34, 30)                  # une manche sombre
    papier = (y > 300) & (y <= bas[None])
    scan[papier] = np.broadcast_to(_peinture(W, H, cases=120), scan.shape)[papier]
    c = detourage.contour(scan)
    e = np.abs(c.bas[300:-300] - bas[300:-300])
    assert np.percentile(e, 98) < 4, np.percentile(e, 98)
    assert any(a < 2400 and z > 3200 for a, z, _ in c.mains["bas"])


def test_raccord_sur_papier_blanc():
    """Zone commune sans dessin : le pli et le grain du papier donnent le raccord ; deux papiers sans rapport
    n'en donnent pas."""
    import cv2
    import numpy as np
    from app import fusion
    rng = np.random.default_rng(3)

    def papier(w):
        p = 246 + cv2.GaussianBlur(rng.normal(0, 14, (1600, w)).astype(np.float32), (0, 0), 3)
        p[:, 2000:2006] -= 25                                  # le pli
        return np.repeat(np.clip(p, 0, 255).astype(np.uint8)[..., None], 3, 2)

    p = papier(4000)
    bruit = lambda a: np.clip(a + rng.normal(0, 2, a.shape), 0, 255).astype(np.uint8)
    A, B = bruit(p[100:1500, 800:2200]), bruit(p[84:1484, 1700:3100])     # 500 px communs, B 16 px plus bas
    A[:, -40:] = B[:, :30] = 190                              # ombre au bout des scans : ce n'est pas un pli
    k = np.full(A.shape[:2], 255, np.uint8)
    assert fusion._accorder_blanc(A, k, B, k) == (500, -16)
    autre = papier(4000)
    assert fusion._accorder_blanc(A, k, autre[100:1500, 300:1700], k) is None


def test_page_redressee(tmp_path):
    """Bout de page soulevé de la vitre (l'image y rétrécit) : bords rendus droits, rien de coupé."""
    import numpy as np
    from PIL import Image
    from app import fusion
    W, H = 4000, 2400
    u = np.clip((np.arange(W) - 3300) / 700, 0, 1) ** 2 * 40
    papier = _peinture(W, 1600, cases=100)
    scan = np.full((H, W, 3), 5, np.uint8)
    for i in range(W):
        y = np.arange(int(400 + u[i]), int(2000 - u[i]))
        scan[y, i] = papier[np.clip(((y - 400 - u[i]) * 1600 / (1600 - 2 * u[i])).astype(int), 0, 1599), i]
    f = tmp_path / "p.png"; Image.fromarray(scan).save(f)
    p = fusion.Page(f)
    assert 30 < p.redresser() < 60
    _, al = p.bande(100, W - 100, (0.0, 0.0), 0, H)
    haut, bas = (al > 127).argmax(0), H - 1 - (al[::-1] > 127).argmax(0)
    assert np.ptp(haut) <= 4 and np.ptp(bas) <= 4, (np.ptp(haut), np.ptp(bas))


def test_couture_sans_encoche_quand_les_bords_sont_decales():
    """Deux pages dont le bord haut diffère de 10 px : à droite de la couture, là où seule la page de
    gauche a du papier, il est gardé (pas d'encoche transparente) avec sa couleur."""
    import numpy as np
    from app import fusion
    h, w = 60, 80
    A = np.full((h, w, 3), 200, np.uint8); B = np.full((h, w, 3), 100, np.uint8)
    ka = np.zeros((h, w), np.uint8); ka[10:] = 255
    kb = np.zeros((h, w), np.uint8); kb[20:] = 255
    px, k = fusion._meler(A, ka, B, kb, np.full(h, 40, np.float32))
    assert (k[10:20] == 255).all() and (k[:10] == 0).all()
    assert (px[12:18, 60:] == 200).all()                  # la page de gauche, seule, telle quelle
    assert (px[40:, 70:] == 100).all() and (px[40:, :10] == 200).all()


def test_rien_ne_bouge_pendant_l_enregistrement(client):
    """Pendant la fusion, ni scan, ni envoi, ni sens, ni annulation : les fichiers ne doivent pas bouger."""
    import time
    from app import main
    o = client.post("/api/oeuvres", json={"format": "a3", "titre": "Pendant"}).json()
    main._enregistrements[o["id"]] = {"etat": "en_cours", "etape": "Fusion", "debut": time.time()}
    try:
        assert client.post(f"/api/oeuvres/{o['id']}/scanner").status_code == 409
        assert client.put(f"/api/oeuvres/{o['id']}/sens", json={"sens": "bas"}).status_code == 409
        assert client.post(f"/api/oeuvres/{o['id']}/annuler").status_code == 409
        assert client.put(f"/api/oeuvres/{o['id']}", json={"format": "a3", "titre": "x"}).status_code == 409
        assert client.get("/api/en-cours").json()["enregistrement"]["etat"] == "en_cours"
    finally:
        main._enregistrements.pop(o["id"], None)
    assert client.post(f"/api/oeuvres/{o['id']}/annuler").status_code == 200


def test_oeuvre_a_la_corbeille(client, tmp_path):
    """Œuvre en double : dossier et versions web à la corbeille, plus au catalogue, code jamais redonné."""
    o = client.post("/api/oeuvres", json={"format": "a3", "titre": "Doublon", "annee": 2020}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner"); attendre(client, o["id"])
    v = valider(client, o["id"])
    dossier = client.get(f"/api/catalogue/{o['id']}").json()["dossier"]
    r = client.post(f"/api/oeuvres/{o['id']}/corbeille")
    assert r.status_code == 200
    assert client.get(f"/api/catalogue/{o['id']}").status_code == 404
    assert not (tmp_path / "archives" / dossier).exists()
    assert v["code"] not in [x["code"] for x in client.get("/api/catalogue").json()]
    assert client.post(f"/api/oeuvres/{o['id']}/corbeille").status_code == 409
    o2 = client.post("/api/oeuvres", json={"format": "a3", "titre": "Autre", "annee": 2020}).json()
    client.post(f"/api/oeuvres/{o2['id']}/scanner"); attendre(client, o2["id"])
    assert valider(client, o2["id"])["code"] != v["code"]


def test_versions_web_retirees_des_archives(tmp_path, monkeypatch):
    from app import config, main
    monkeypatch.setattr(config, "ARCHIVE_DIR", tmp_path)
    vw = tmp_path / "Série" / "Œuvre (A)" / "Versions web"; vw.mkdir(parents=True)
    (vw / "Œuvre (A) - 2000 px.webp").write_bytes(b"x")
    (vw.parent / "Œuvre (A).png").write_bytes(b"x")
    main._retirer_versions_web()
    assert not vw.exists() and (vw.parent / "Œuvre (A).png").exists()
