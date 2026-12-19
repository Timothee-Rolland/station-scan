"""Recto-verso : une œuvre peinte des deux côtés (un leporello) n'a qu'une fiche dans le catalogue.
Son verso se scanne comme une œuvre, se range dans le dossier du recto et part avec lui sur le site."""
import importlib
import os
import time

import pytest

CLE = {"X-Cle-Site": "secret-de-test"}


@pytest.fixture()
def client(tmp_path):
    os.environ.update(STATION_DATA=str(tmp_path), STATION_SCANNER="simulation", STATION_SIM_DELAY="0",
                      STATION_CLE_SITE="secret-de-test")
    from app import config, db, main
    importlib.reload(config); importlib.reload(db); importlib.reload(main)
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c
    os.environ.pop("STATION_CLE_SITE")


def scanner_et_valider(client, oid):
    client.post(f"/api/oeuvres/{oid}/scanner")
    for _ in range(1200):
        x = client.get(f"/api/oeuvres/{oid}").json()
        if all(p["etat"] != "scan" for p in x["parties"]):
            break
        time.sleep(0.1)
    assert client.post(f"/api/oeuvres/{oid}/valider").status_code == 200
    for _ in range(600):
        x = client.get(f"/api/oeuvres/{oid}").json()
        if x["etat"] == "validee":
            return x
        assert not (x.get("enregistrement") or {}).get("etat") == "erreur", x["enregistrement"]
        time.sleep(0.2)
    raise AssertionError("enregistrement trop long")


def test_verso_range_avec_son_recto(client, tmp_path):
    ref = client.get("/api/referentiel").json()
    encre = next(t for t in ref["techniques"] if t["nom"] == "Encre")
    s = client.post("/api/series", json={"nom": "In comune"}).json()
    fiche = {"format": "a3", "serie_id": s["id"], "annee": 2023, "mois": 11, "techniques": [encre["id"]],
             "titre": "Filage", "lieu": "Nantes"}
    recto = scanner_et_valider(client, client.post("/api/oeuvres", json=fiche).json()["id"])
    # pas de verso pour une œuvre pas encore enregistrée, ni pour un verso
    brouillon = client.post("/api/oeuvres", json=fiche).json()
    assert client.post("/api/oeuvres", json=dict(fiche, verso_de=brouillon["id"])).status_code == 409
    client.post(f"/api/oeuvres/{brouillon['id']}/annuler")

    v = client.post("/api/oeuvres", json=dict(fiche, annee=2025, verso_de=recto["id"])).json()
    assert v["recto"]["id"] == recto["id"]
    assert client.get(f"/api/oeuvres/{recto['id']}").json()["verso"]["etat"] == "attente"
    assert client.post("/api/oeuvres", json=dict(fiche, verso_de=recto["id"])).status_code == 409   # un seul verso
    verso = scanner_et_valider(client, v["id"])
    assert verso["code"] == recto["code"] + "V"
    assert verso["dossier"] == recto["dossier"] + "/Verso"
    from app import config
    assert (config.ARCHIVE_DIR / verso["dossier"] / ".fiche.json").exists()
    assert client.post("/api/oeuvres", json=dict(fiche, verso_de=verso["id"])).status_code == 409   # pas de verso d'un verso

    # catalogue : une seule fiche, avec son verso
    cat = client.get("/api/catalogue").json()
    assert [o["id"] for o in cat] == [recto["id"]]
    assert cat[0]["verso"]["id"] == verso["id"] and cat[0]["verso"]["annee"] == 2025 and cat[0]["verso"]["image"]
    assert client.get(f"/api/catalogue/{verso['id']}").json()["recto"]["id"] == recto["id"]

    # porte du site : le recto porte son verso, qui a ses propres images
    liste = client.get("/site/oeuvres", headers=CLE).json()
    assert [o["id"] for o in liste] == [recto["id"]]
    assert liste[0]["verso"]["id"] == verso["id"] and liste[0]["verso"]["source"]
    assert client.get(f"/site/oeuvres/{verso['id']}/images", headers=CLE).status_code == 200

    # fiche du recto corrigée : le verso suit (titre, dossier), sa date reste la sienne
    r = client.put(f"/api/oeuvres/{recto['id']}/fiche", json={"titre": "Filage In comune", "serie_id": s["id"],
                   "annee": 2023, "mois": 11, "techniques": [encre["id"]]})
    assert r.status_code == 200, r.text
    recto2 = client.get(f"/api/catalogue/{recto['id']}").json()
    verso2 = client.get(f"/api/catalogue/{verso['id']}").json()
    assert verso2["titre"] == "Filage In comune" and verso2["annee"] == 2025
    assert verso2["dossier"] == recto2["dossier"] + "/Verso"
    assert (config.ARCHIVE_DIR / verso2["dossier"] / ".fiche.json").exists()

    # corbeille du recto : le verso part avec lui
    assert client.post(f"/api/oeuvres/{recto['id']}/corbeille").status_code == 200
    assert client.get(f"/api/oeuvres/{verso['id']}").json()["etat"] == "corbeille"
    assert client.get("/api/catalogue").json() == []
