-- Schemat SQLite: definicje obiektów, bez rekordów.
-- Wewnętrzne obiekty sqlite_* są pomijane.

CREATE TABLE autorzy (autor_id INTEGER PRIMARY KEY AUTOINCREMENT, autor_nazwa TEXT NOT NULL, aliases TEXT NOT NULL, autor_url TEXT, autor_lata TEXT);

CREATE TABLE cenzura (cenzura_id INTEGER PRIMARY KEY AUTOINCREMENT, cenzura_numer TEXT NOT NULL, year_from TEXT (4) NOT NULL, year_to TEXT (4));

CREATE TABLE import_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            digest BLOB NOT NULL UNIQUE,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires TEXT NOT NULL DEFAULT (datetime('now', '+90 days'))
        );

CREATE TABLE miasta (miasto_id INTEGER PRIMARY KEY AUTOINCREMENT, miasto_nazwa TEXT NOT NULL, aliases TEXT, "default" INTEGER);

CREATE TABLE users (user_id INTEGER PRIMARY KEY, sub TEXT NOT NULL UNIQUE, name TEXT, email TEXT);

CREATE TABLE zrodla (zrodlo_id INTEGER PRIMARY KEY AUTOINCREMENT, zrodla_nazwa TEXT NOT NULL UNIQUE, zrodlo_url TEXT, administrator_id INTEGER REFERENCES users(user_id));

CREATE TABLE wydanie (wydanie_id INTEGER PRIMARY KEY AUTOINCREMENT, wzor_id INTEGER NOT NULL, wydanie_numer TEXT NOT NULL, wydanie_rok TEXT (4) NOT NULL, wydanie_tag TEXT, cenzura_id INTEGER, wydanie_cenzura TEXT, wydanie_naklad INTEGER, wydanie_zamowienie TEXT, awers_id INTEGER UNIQUE, rewers_id INTEGER UNIQUE, wydanie_markdown TEXT, wydanie_podsumowanie TEXT, zrodlo_id INTEGER NOT NULL DEFAULT 1 REFERENCES zrodla(zrodlo_id), added_by INTEGER REFERENCES users(user_id), added_at TEXT, visits INTEGER NOT NULL DEFAULT 0);

CREATE TABLE wydawcy (wydawca_id TEXT (10) PRIMARY KEY, wydawca_nazwa TEXT NOT NULL UNIQUE, wydawca_key TEXT (10), wydawca_rok_od INTEGER, wydawca_rok_do INTEGER, wydawca_wzory_zakres TEXT);

CREATE TABLE wzory (wzor_id INTEGER PRIMARY KEY AUTOINCREMENT, wydawca_id TEXT (10) NOT NULL, wzor_numer INTEGER NOT NULL, autor_id INTEGER, miasto_id INTEGER, wzor_opis TEXT);

CREATE INDEX wydanie_zrodlo_idx ON wydanie(zrodlo_id, wzor_id);

CREATE INDEX wydanie_wzor_idx ON wydanie(wzor_id);

-- Tabela wzor_geometria, kolumny POINT i POLYGON oraz indeksy przestrzenne
-- powstają przy pierwszym użyciu mapy w map_data.create_map_schema (mod_spatialite).
