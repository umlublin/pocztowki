"""Dodaj źródła pocztówek do bazy SQLite bez zmiany przypisanych już źródeł."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path


def has_source_column(db):
    return any(row[1] == 'zrodlo_id' for row in db.execute('PRAGMA table_info(wydanie)'))


def ensure_sources(db):
    if has_source_column(db) and db.execute('SELECT 1 FROM zrodla WHERE zrodlo_id = 1').fetchone():
        return

    # SQLite wymaga wyłączonych FK przy dodawaniu REFERENCES z domyślną wartością 1.
    foreign_keys = db.execute('PRAGMA foreign_keys').fetchone()[0]
    try:
        db.execute('PRAGMA foreign_keys = OFF')
        with db:
            db.execute('BEGIN IMMEDIATE')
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
            if not has_source_column(db):
                db.execute('ALTER TABLE wydanie ADD COLUMN zrodlo_id INTEGER NOT NULL DEFAULT 1 REFERENCES zrodla(zrodlo_id)')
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
