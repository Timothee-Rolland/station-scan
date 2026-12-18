"""Porte du site (/site/…) : ce que l'atelier du site lit et écrit sur le Pi."""
import hashlib
import importlib
import io
import os
import time

import pytest
from PIL import Image

CLE = {"X-Cle-Site": "secret-de-test"}


@pytest.fixture()
def client(tmp_path):
    os.environ.update(STATION_DATA=str(tmp_path), STATION_SCANNER="simulation", STATION_SIM_DELAY="0",
                      STATION_CLE_SITE="secret-de-test")
    from app import config, db, main, site
    importlib.reload(config); importlib.reload(db); importlib.reload(main)
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c
    os.environ.pop("STATION_CLE_SITE")


def oeuvre_validee(client, titre="Essai", lieu="Atelier de Paris"):
    ref = client.get("/api/referentiel").json()
    acry = next(t for t in ref["techniques"] if t["nom"] == "Acrylique")
    s = client.post("/api/series", json={"nom": "Vives"})
    s = s.json() if s.status_code == 200 else next(x for x in client.get("/api/referentiel").json()["series"]
                                                   if x["nom"] == "Vives")
    o = client.post("/api/oeuvres", json={"format": "a3", "serie_id": s["id"], "annee": 2024, "lieu": lieu,
                                          "techniques": [acry["id"]], "titre": titre}).json()
    client.post(f"/api/oeuvres/{o['id']}/scanner")
    for _ in range(1200):
        x = client.get(f"/api/oeuvres/{o['id']}").json()
        if all(p["etat"] != "scan" for p in x["parties"]):
            break
        time.sleep(0.1)
    assert client.post(f"/api/oeuvres/{o['id']}/valider").status_code == 200
    for _ in range(600):
        x = client.get(f"/api/oeuvres/{o['id']}").json()
        if x["etat"] == "validee":
            return x
        time.sleep(0.2)
    raise AssertionError("enregistrement trop long")


def test_porte_fermee_sans_cle(client):
    assert client.get("/site/oeuvres").status_code == 401
    assert client.get("/site/oeuvres", headers={"X-Cle-Site": "autre"}).status_code == 401
    assert client.get("/site/oeuvres", headers=CLE).json() == []


def test_oeuvre_images_et_publication(client):
    o = oeuvre_validee(client)
    liste = client.get("/site/oeuvres", headers=CLE).json()
    assert len(liste) == 1
    e = liste[0]
    assert e["code"] == o["code"] and e["lieu"] == "Atelier de Paris" and e["serie"] == "Vives"
    assert e["techniques_noms"] == ["Acrylique"] and e["publiee"] is False and e["apercu"] is True
    assert client.get(f"/site/oeuvres/{o['id']}/apercu", headers=CLE).headers["content-type"] == "image/webp"

    orig = client.get(f"/site/oeuvres/{o['id']}/original", headers=CLE)
    assert orig.status_code == 200 and orig.headers["X-Empreinte"] == hashlib.sha256(orig.content).hexdigest()

    d = client.get(f"/site/oeuvres/{o['id']}/images", headers=CLE).json()
    assert d["original"]["empreinte"] == orig.headers["X-Empreinte"]
    for nom, img in d["images"].items():
        r = client.get(f"/site/oeuvres/{o['id']}/images/{img['nom']}", headers=CLE)
        assert hashlib.sha256(r.content).hexdigest() == img["empreinte"]
        with Image.open(io.BytesIO(r.content)) as im:
            assert im.size == (img["largeur"], img["hauteur"])
    assert max(d["images"]["lecture"]["largeur"], d["images"]["lecture"]["hauteur"]) <= 2400
    assert max(d["images"]["galerie"]["largeur"], d["images"]["galerie"]["hauteur"]) <= 1200
    assert (d["images"]["vignette"]["largeur"], d["images"]["vignette"]["hauteur"]) == (600, 450)
    assert client.get(f"/site/oeuvres/{o['id']}/images/../catalogue.sqlite", headers=CLE).status_code == 404

    # fiche créée sur le site (cachée) : déjà verrouillée sur le Pi
    client.put(f"/site/oeuvres/{o['id']}", headers=CLE, json={"site_id": "CRH-000042", "publiee": False})
    r = client.put(f"/api/oeuvres/{o['id']}/fiche", json={"titre": "Autre", "serie_id": o["serie_id"], "annee": 2024, "techniques": o["techniques"]})
    assert r.status_code == 409 and "envoyée" in r.json()["detail"]

    # puis publiée sur le site
    r = client.put(f"/site/oeuvres/{o['id']}", headers=CLE, json={"site_id": "CRH-000042", "publiee": True})
    assert r.json()["site_id"] == "CRH-000042" and r.json()["publiee"] is True
    fiche = {"titre": "Autre", "serie_id": o["serie_id"], "annee": 2024, "techniques": o["techniques"]}
    r = client.put(f"/api/oeuvres/{o['id']}/fiche", json=fiche)
    assert r.status_code == 409 and "CRH-000042" in r.json()["detail"]
    # refaire la fusion reste possible (le site reprendra l'image) : ici une seule page, donc refusé pour ça
    assert "d'un scan" in client.post(f"/api/oeuvres/{o['id']}/refaire-fusion").json()["detail"]

    # le titre changé sur le site est recopié sur le Pi : dossier et Fiche.txt suivent
    r = client.put(f"/site/oeuvres/{o['id']}", headers=CLE, json={
        "site_id": "CRH-000042", "publiee": True,
        "fiche": dict(fiche, titre="Nouveau titre", lieu="Bretagne", largeur_cm=30.5)})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["titre"] == "Nouveau titre" and e["lieu"] == "Bretagne" and e["largeur_cm"] == 30.5
    assert "Nouveau titre" in e["dossier"]
    from app import config
    texte = (config.ARCHIVE_DIR / e["dossier"] / "Fiche.txt").read_text()
    assert "Nouveau titre" in texte and "Lieu : Bretagne" in texte
    assert "Bretagne" in client.get("/api/referentiel").json()["lieux"]

    # fiche supprimée sur le site : de nouveau modifiable sur le Pi
    client.put(f"/site/oeuvres/{o['id']}", headers=CLE, json={"site_id": None, "publiee": False})
    assert client.put(f"/api/oeuvres/{o['id']}/fiche", json=dict(fiche, titre="Encore")).status_code == 200


def test_referentiel(client):
    o = oeuvre_validee(client)
    ref = client.get("/site/referentiel", headers=CLE).json()
    vives = next(s for s in ref["series"] if s["nom"] == "Vives")
    assert vives["oeuvres"] == 1 and ref["lieux"][0] == {"id": 1, "nom": "Atelier de Paris", "oeuvres": 1}

    t = client.post("/site/referentiel/techniques", headers=CLE, json={"nom": "Monotype"}).json()
    assert client.post("/site/referentiel/techniques", headers=CLE, json={"nom": "monotype"}).json()["id"] == t["id"]
    assert next(x for x in client.get("/api/referentiel").json()["techniques"] if x["id"] == t["id"])["lettre"] == "M"
    assert client.delete(f"/site/referentiel/techniques/{t['id']}", headers=CLE).json() == {"ok": True}

    assert client.delete(f"/site/referentiel/series/{vives['id']}", headers=CLE).status_code == 409
    r = client.put(f"/site/referentiel/series/{vives['id']}", headers=CLE, json={"nom": "Vives II"})
    assert r.json()["oeuvres"] == 1
    for _ in range(100):   # les dossiers suivent en tâche de fond
        e = client.get("/site/oeuvres", headers=CLE).json()[0]
        if e["serie"] == "Vives II" and client.get(f"/api/oeuvres/{o['id']}").json()["dossier"].startswith("Vives II/"):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("dossier non déplacé")

    l = client.put("/site/referentiel/lieux/1", headers=CLE, json={"nom": "Paris"}).json()
    assert l["oeuvres"] == 1 and client.get("/site/oeuvres", headers=CLE).json()[0]["lieu"] == "Paris"
    assert client.put("/site/referentiel/autre/1", headers=CLE, json={"nom": "x"}).status_code == 422


def test_version_change_quand_un_nom_change(client):
    o = oeuvre_validee(client)
    v1 = client.get("/api/version").json()["version"]
    assert client.get("/api/version").json()["version"] == v1                       # rien n'a bougé
    r = client.put(f"/site/oeuvres/{o['id']}", headers=CLE, json={
        "site_id": "CRH-000042", "publiee": True,
        "fiche": {"titre": "Renommée sur le site", "serie_id": o["serie_id"], "annee": 2024, "techniques": o["techniques"]}})
    assert r.status_code == 200, r.text
    v2 = client.get("/api/version").json()["version"]
    assert v2 != v1
    sid = client.get("/api/referentiel").json()["series"][0]["id"]
    assert client.put(f"/site/referentiel/series/{sid}", headers=CLE, json={"nom": "Autre nom"}).status_code == 200
    assert client.get("/api/version").json()["version"] != v2


def test_images_longues_preparees_en_fond(client, monkeypatch):
    from app import site
    o = oeuvre_validee(client)
    vrai = site.preparer
    def lent(x):
        time.sleep(1.5)
        return vrai(x)
    monkeypatch.setattr(site, "preparer", lent)
    monkeypatch.setattr(site, "ATTENTE", 0.1)
    r = client.get(f"/site/oeuvres/{o['id']}/images", headers=CLE)
    assert r.status_code == 202 and r.json() == {"preparation": True}
    assert client.get(f"/site/oeuvres/{o['id']}/images", headers=CLE).status_code == 202   # une seule préparation
    for _ in range(100):
        r = client.get(f"/site/oeuvres/{o['id']}/images", headers=CLE)
        if r.status_code == 200:
            break
        time.sleep(0.1)
    assert r.status_code == 200 and r.json()["images"]["vignette"]["largeur"] == 600


def test_source_change_quand_l_image_change(client):
    from app import config, rangement
    o = oeuvre_validee(client)
    e = next(x for x in client.get("/site/oeuvres", headers=CLE).json() if x["id"] == o["id"])
    assert e["source"]
    arch = config.ARCHIVE_DIR / o["dossier"]
    f = rangement.trouver_detoure(arch) or rangement.trouver_original(arch)
    f.write_bytes(f.read_bytes() + b"\0")          # comme une fusion refaite : autre fichier
    e2 = next(x for x in client.get("/site/oeuvres", headers=CLE).json() if x["id"] == o["id"])
    assert e2["source"] != e["source"]
