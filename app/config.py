"""Réglages de la station, lus dans les variables d'environnement.

Sur le Pi, ils sont posés dans /etc/station-scan.env (voir deploy/).
"""
import os
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


DATA_DIR = Path(_env("STATION_DATA", str(Path.home() / "station-scan-data")))
DB_PATH = DATA_DIR / "catalogue.sqlite"
INBOX_DIR = DATA_DIR / "arrivee"        # dossier partagé où l'imprimante dépose (mode « dossier »)
WORK_DIR = DATA_DIR / "en-cours"        # scans pas encore validés
ARCHIVE_DIR = DATA_DIR / "archives"     # originaux validés, rangés par code
WEB_DIR = DATA_DIR / "web"              # versions légères pour le site et l'appli
TRASH_DIR = DATA_DIR / "corbeille"      # scans refaits ou annulés (jamais effacés tout de suite)

# simulation : fausse imprimante, pour tester sans matériel
# escl       : le Pi pilote l'imprimante par le réseau (sane-airscan / scanimage)
# dossier    : on appuie sur « Œuvre » sur l'imprimante, qui dépose dans INBOX_DIR
SCANNER_MODE = _env("STATION_SCANNER", "simulation")
SCANNER_DEVICE = _env("STATION_SCANNER_DEVICE", "")  # ex. "airscan:e0:EPSON WF-7840 Series"
SCAN_DPI = int(_env("STATION_DPI", "600"))
DEPOT_FICHIER = _env("STATION_DEPOT_FICHIER", "0") == "1"  # bouton « Utiliser un fichier »
MEMOIRE_REDUITE = _env("STATION_MEMOIRE", "") == "reduite"  # Pi de 1 Go : pas de cache d'image
SIMULATION_DELAY = float(_env("STATION_SIM_DELAY", "2"))

# Clé partagée avec le site : seul le Worker du site, par le tunnel, appelle /site/… (voir app/site.py).
CLE_SITE = _env("STATION_CLE_SITE", "")

ARTISTE = _env("STATION_ARTISTE", "Cécile Rolland-Haas")

# Code d'œuvre interne à l'atelier (le site garde ses propres numéros, il fait foi) :
# technique (lettre) - série (3 lettres, absente si aucune) - année (2 chiffres) - numéro.
# Ex. « A-VIV-24-017 », ou « E-98-003 » sans série. Attribué une fois pour toutes à la validation.
CODE_PATTERN = _env("STATION_CODE", "{lettre}-{serie}-{annee}-{numero:03d}")


def ensure_dirs() -> None:
    for d in (DATA_DIR, INBOX_DIR, WORK_DIR, ARCHIVE_DIR, WEB_DIR, TRASH_DIR):
        d.mkdir(parents=True, exist_ok=True)
