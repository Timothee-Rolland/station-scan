"""Catalogue SQLite. Mode WAL : une coupure de courant ne casse pas la base."""
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS techniques (
    id INTEGER PRIMARY KEY,
    nom TEXT NOT NULL UNIQUE,
    lettre TEXT NOT NULL,
    ordre INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS series (
    id INTEGER PRIMARY KEY,
    nom TEXT NOT NULL UNIQUE,
    format TEXT,
    annee INTEGER,
    techniques TEXT NOT NULL DEFAULT '[]',   -- ids JSON, proposés par défaut
    cree_le TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS oeuvres (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE,                        -- attribué à la validation
    titre TEXT,
    serie_id INTEGER REFERENCES series(id),
    format TEXT NOT NULL,
    annee INTEGER,
    mois INTEGER,
    vers INTEGER NOT NULL DEFAULT 0,          -- date approximative (« vers 1998 »)
    techniques TEXT NOT NULL DEFAULT '[]',
    plusieurs_parties INTEGER NOT NULL DEFAULT 0,
    etat TEXT NOT NULL DEFAULT 'attente',     -- attente | verification | validee | annulee
    largeur_cm REAL,
    hauteur_cm REAL,
    cree_le TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    validee_le TEXT
);
CREATE TABLE IF NOT EXISTS parties (
    id INTEGER PRIMARY KEY,
    oeuvre_id INTEGER NOT NULL REFERENCES oeuvres(id),
    numero INTEGER NOT NULL,
    etat TEXT NOT NULL DEFAULT 'scan',        -- scan | pret | erreur | remplacee
    fichier TEXT,
    apercu TEXT,
    detail TEXT,
    largeur_px INTEGER,
    hauteur_px INTEGER,
    dpi INTEGER,
    controles TEXT NOT NULL DEFAULT '{}',
    erreur TEXT,
    cree_le TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS reglages (cle TEXT PRIMARY KEY, valeur TEXT);
"""

TECHNIQUES_DEPART = [
    ("Acrylique", "A"), ("Huile", "H"), ("Encre", "E"), ("Aquarelle", "Q"),
    ("Gouache", "G"), ("Pastel", "P"), ("Fusain", "F"), ("Crayon", "C"),
    ("Collage", "L"), ("Gravure", "V"), ("Techniques mixtes", "M"),
]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def tx():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    config.ensure_dirs()
    with tx() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(oeuvres)")}
        if "sens" not in cols:  # ajout de colonnes sur une base existante
            c.execute("ALTER TABLE oeuvres ADD COLUMN sens TEXT NOT NULL DEFAULT 'droite'")
        if "assemblage" not in cols:
            c.execute("ALTER TABLE oeuvres ADD COLUMN assemblage TEXT")
        if c.execute("SELECT COUNT(*) FROM techniques").fetchone()[0] == 0:
            c.executemany(
                "INSERT INTO techniques (nom, lettre, ordre) VALUES (?, ?, ?)",
                [(n, l, i) for i, (n, l) in enumerate(TECHNIQUES_DEPART)],
            )
