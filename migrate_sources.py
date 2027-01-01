"""Dodaj źródła, konta i metadane wydań bez zmiany dotychczasowych przypisań."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def columns(db, table):
    return {row[1] for row in db.execute(f'PRAGMA table_info({table})')}


EDITION_COLUMNS = {
    'zrodlo_id': 'INTEGER NOT NULL DEFAULT 1 REFERENCES zrodla(zrodlo_id)',
    'added_by': 'INTEGER REFERENCES users(user_id)',
    'added_at': 'TEXT',
    'visits': 'INTEGER NOT NULL DEFAULT 0',
}


def ensure_sources(db):
    if (EDITION_COLUMNS.keys() <= columns(db, 'wydanie')
            and 'administrator_id' in columns(db, 'zrodla')
            and db.execute('SELECT 1 FROM zrodla WHERE zrodlo_id = 1').fetchone()):
        return

    # SQLite wymaga wyłączonych FK przy dodawaniu REFERENCES z domyślną wartością 1.
    foreign_keys = db.execute('PRAGMA foreign_keys').fetchone()[0]
    try:
        db.execute('PRAGMA foreign_keys = OFF')
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    sub TEXT NOT NULL UNIQUE,
                    name TEXT,
                    email TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS zrodla (
                    zrodlo_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    zrodla_nazwa TEXT NOT NULL UNIQUE,
                    zrodlo_url TEXT
                )
            """)
            db.execute("""
                INSERT INTO zrodla (zrodlo_id, zrodla_nazwa, zrodlo_url)
                VALUES (1, 'Kolekcja prywatna', 'https://pocztowki.online')
                ON CONFLICT(zrodlo_id) DO NOTHING
            """)
            # Inne żądanie mogło zakończyć migrację podczas oczekiwania na blokadę.
            if 'administrator_id' not in columns(db, 'zrodla'):
                db.execute('ALTER TABLE zrodla ADD COLUMN administrator_id INTEGER REFERENCES users(user_id)')
            existing = columns(db, 'wydanie')
            for field, definition in EDITION_COLUMNS.items():
                if field not in existing:
                    db.execute(f'ALTER TABLE wydanie ADD COLUMN {field} {definition}')
            db.execute('CREATE INDEX IF NOT EXISTS wydanie_wzor_idx ON wydanie(wzor_id)')
            db.execute('CREATE INDEX IF NOT EXISTS wydanie_zrodlo_idx ON wydanie(zrodlo_id, wzor_id)')
    finally:
        if foreign_keys:
            db.execute('PRAGMA foreign_keys = ON')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path, help='ścieżka do pliku pocztowki.db')
    args = parser.parse_args()
    with closing(sqlite3.connect(args.database.resolve().as_uri() + '?mode=rw', uri=True)) as conn:
        ensure_sources(conn)
