PRAGMA foreign_keys = 0;

CREATE TABLE sqlitestudio_temp_table AS SELECT *
                                          FROM wydanie;

DROP TABLE wydanie;

CREATE TABLE wydanie (
    wydanie_id         INTEGER  PRIMARY KEY AUTOINCREMENT,
    wzor_id            INTEGER  NOT NULL,
    wydanie_numer      TEXT     NOT NULL,
    wydanie_rok        TEXT (4) NOT NULL,
    wydanie_tag        TEXT,
    cenzura_id         INTEGER,
    wydanie_cenzura    TEXT,
    wydanie_naklad     INTEGER,
    wydanie_zamowienie TEXT,
    awers_id           INTEGER  UNIQUE,
    rewers_id          INTEGER  UNIQUE,
    wydanie_markdown   TEXT
);

INSERT INTO wydanie (
                        wydanie_id,
                        wzor_id,
                        wydanie_numer,
                        wydanie_rok,
                        wydanie_tag,
                        cenzura_id,
                        wydanie_cenzura,
                        wydanie_naklad,
                        wydanie_zamowienie,
                        awers_id,
                        rewers_id
                    )
                    SELECT wydanie_id,
                           wzor_id,
                           wydanie_numer,
                           wydanie_rok,
                           wydanie_tag,
                           cenzura_id,
                           wydanie_cenzura,
                           wydanie_naklad,
                           wydanie_zamowienie,
                           awers_id,
                           rewers_id
                      FROM sqlitestudio_temp_table;

DROP TABLE sqlitestudio_temp_table;

PRAGMA foreign_keys = 1;
