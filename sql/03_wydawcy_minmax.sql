PRAGMA foreign_keys = 0;

CREATE TABLE sqlitestudio_temp_table AS SELECT *
                                          FROM wydawcy;

DROP TABLE wydawcy;

CREATE TABLE wydawcy (
    wydawca_id        TEXT (10) PRIMARY KEY,
    wydawca_nazwa     TEXT      NOT NULL
                                UNIQUE,
    wydawca_key       TEXT (10),
    wydawca_rok_od    INTEGER,
    wydawca_rok_do    INTEGER,
    wydawca_numer_min INTEGER,
    wydawca_numer_max INTEGER
);

INSERT INTO wydawcy (
                        wydawca_id,
                        wydawca_nazwa,
                        wydawca_key,
                        wydawca_rok_od,
                        wydawca_rok_do
                    )
                    SELECT wydawca_id,
                           wydawca_nazwa,
                           wydawca_key,
                           wydawca_rok_od,
                           wydawca_rok_do
                      FROM sqlitestudio_temp_table;

DROP TABLE sqlitestudio_temp_table;

PRAGMA foreign_keys = 1;
