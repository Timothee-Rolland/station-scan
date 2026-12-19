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
    etat TEXT NOT NULL DEFAULT 'attente',     -- attente | verification | validee | annulee | corbeille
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
CREATE TABLE IF NOT EXISTS lieux (
    id INTEGER PRIMARY KEY,
    nom TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS codes_retires (code TEXT PRIMARY KEY);  -- codes provisoires remplacés : jamais redonnés
"""

TECHNIQUES_DEPART = [
    ("Acrylique", "A"), ("Huile", "H"), ("Encre", "E"), ("Aquarelle", "Q"),
    ("Gouache", "G"), ("Pastel", "P"), ("Fusain", "F"), ("Crayon", "C"),
    ("Collage", "L"), ("Gravure", "V"), ("Techniques mixtes", "M"),
]


def abreviation(c, nom: str) -> str:
    """3 lettres pour la série dans le code d'œuvre, uniques : « Vives » → VIV, « In comune » → INC."""
    import unicodedata
    propre = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode().upper()
    mots = ["".join(ch for ch in m if ch.isalnum()) for m in propre.split()]
    mots = [m for m in mots if m] or ["SER"]
    lettres = "".join(mots)
    essais = []
    if len(mots) >= 3:
        essais.append("".join(m[0] for m in mots[:3]))
    if len(mots) == 2:
        essais.append(mots[0][:2] + mots[1][0])
    essais.append(lettres[:3])
    essais += [lettres[0] + a + b for a in lettres[1:] for b in lettres[2:] if a + b]
    essais += [lettres[:2] + str(i) for i in range(1, 100)]
    for e in essais:
        e = e.ljust(3, "X")[:3]
        if not c.execute("SELECT 1 FROM series WHERE abrev=?", (e,)).fetchone():
            return e
    return lettres[:3]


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
        cols_s = {r[1] for r in c.execute("PRAGMA table_info(series)")}
        if "abrev" not in cols_s:
            c.execute("ALTER TABLE series ADD COLUMN abrev TEXT")
            for r in c.execute("SELECT id, nom FROM series").fetchall():
                c.execute("UPDATE series SET abrev=? WHERE id=?", (abreviation(c, r["nom"]), r["id"]))
        if "assemblage" not in cols:
            c.execute("ALTER TABLE oeuvres ADD COLUMN assemblage TEXT")
        if "dossier" not in cols:   # chemin du dossier de l'œuvre dans les archives (Série/Code titre)
            c.execute("ALTER TABLE oeuvres ADD COLUMN dossier TEXT")
        if "lieu" not in cols:       # lieu de réalisation, partagé avec le site
            c.execute("ALTER TABLE oeuvres ADD COLUMN lieu TEXT")
        if "site_id" not in cols:    # numéro de l'œuvre sur le site (CRH-000123), une fois importée
            c.execute("ALTER TABLE oeuvres ADD COLUMN site_id TEXT")
        if "site_publiee" not in cols:   # publiée sur le site : la fiche ne se modifie plus que là-bas
            c.execute("ALTER TABLE oeuvres ADD COLUMN site_publiee INTEGER NOT NULL DEFAULT 0")
        if "verso_de" not in cols:       # verso d'une œuvre peinte des deux côtés : numéro de son recto
            c.execute("ALTER TABLE oeuvres ADD COLUMN verso_de INTEGER REFERENCES oeuvres(id)")
        if "modifiee_le" not in cols:    # dernière correction de la fiche (relève du site)
            c.execute("ALTER TABLE oeuvres ADD COLUMN modifiee_le TEXT")
        if c.execute("SELECT COUNT(*) FROM techniques").fetchone()[0] == 0:
            c.executemany(
                "INSERT INTO techniques (nom, lettre, ordre) VALUES (?, ?, ?)",
                [(n, l, i) for i, (n, l) in enumerate(TECHNIQUES_DEPART)],
            )
