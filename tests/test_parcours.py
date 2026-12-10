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
    v = client.post(f"/api/oeuvres/{o['id']}/valider").json()
    assert v["code"] == "A24-001" and v["largeur_cm"] > 5
    assert client.get("/api/catalogue").json()[0]["code"] == "A24-001"
    assert client.get(f"/media/web/A24-001-480.webp").status_code == 200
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
    v = client.post(f"/api/oeuvres/{o['id']}/valider").json()
    assert v["code"] == "XXX-001"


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
    client.post(f"/api/oeuvres/{o['id']}/valider")
    assert client.get(f"/api/parties/{pid}/zone?x0=0&y0=0&x1=1&y1=1").status_code == 200


def test_metadonnees_dans_les_fichiers(client, tmp_path):
    from PIL import Image
    ref = client.get("/api/referentiel").json()
    encre = next(t for t in ref["techniques"] if t["nom"] == "Encre")
    s = client.post("/api/series", json={"nom": "Vives"}).json()
    o = client.post("/api/oeuvres", json={"format": "a3", "serie_id": s["id"], "annee": 1998, "vers": True,
                                          "techniques": [encre["id"]], "titre": "Marée & vent"}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner"); attendre(client, o["id"])
    code = client.post(f"/api/oeuvres/{o['id']}/valider").json()["code"]
    for f in (tmp_path / "archives" / code / f"{code}.jpg", tmp_path / "web" / f"{code}-800.webp"):
        with Image.open(f) as im:
            exif = im.getexif()
            utf8 = lambda v: v.encode("latin-1").decode("utf-8")  # EXIF écrit en UTF-8
            assert utf8(exif[0x013B]) == "Cécile Rolland-Haas"
            assert "Marée & vent" in utf8(exif[0x010E]) and code in exif[0x010E]
            brut = im.info.get("xmp", b"")
            brut = brut.decode() if isinstance(brut, bytes) else brut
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
