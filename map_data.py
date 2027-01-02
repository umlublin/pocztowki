"""Lokalizacje wzorów i pola widzenia w SpatiaLite (WGS84)."""

import json
import math
import sqlite3
from functools import lru_cache
from pathlib import Path

from accounts import UNEDITABLE_EDITION

# Współrzędne obsługiwane przez podkład Web Mercator.
MAX_LAT = 85.05112878
MAX_LOCATIONS = 100
QUEUE_LIMIT = 25


class SpatialiteUnavailable(Exception):
    pass


def has_map(db):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE name='wzor_geometria'").fetchone() is not None


def located_pattern_count(db):
    if not has_map(db):
        return 0
    return db.execute('SELECT COUNT(DISTINCT wzor_id) FROM wzor_geometria').fetchone()[0]


def open_map(db):
    try:
        db.enable_load_extension(True)
        try:
            db.load_extension('mod_spatialite')
        finally:
            db.enable_load_extension(False)
    except (AttributeError, sqlite3.Error) as exc:
        raise SpatialiteUnavailable from exc
    db.create_function('casefold', 1, lambda s: str(s or '').casefold())
    if not has_map(db):
        with db:
            db.execute('BEGIN IMMEDIATE')
            if not has_map(db):
                create_map_schema(db)


def create_map_schema(db):
    # Funkcje SpatiaLite sygnalizują część błędów wynikiem 0 zamiast wyjątkiem.
    def check(sql):
        if db.execute(sql).fetchone()[0] != 1:
            raise sqlite3.DatabaseError(f'Nie udało się wykonać {sql}')

    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='geometry_columns'").fetchone():
        check('SELECT InitSpatialMetaData(0)')
    db.execute("""
        CREATE TABLE wzor_geometria (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wzor_id INTEGER NOT NULL REFERENCES wzory(wzor_id),
            opis TEXT NOT NULL DEFAULT '',
            azymut REAL CHECK (azymut >= 0 AND azymut < 360),
            kat REAL NOT NULL CHECK (kat BETWEEN 1 AND 180),
            zasieg REAL NOT NULL CHECK (zasieg BETWEEN 1 AND 50000)
        )
    """)
    db.execute('CREATE INDEX geometria_wzor_idx ON wzor_geometria(wzor_id)')
    check("SELECT AddGeometryColumn('wzor_geometria', 'punkt', 4326, 'POINT', 'XY', 1)")
    check("SELECT AddGeometryColumn('wzor_geometria', 'widok', 4326, 'POLYGON', 'XY')")
    for column in ('punkt', 'widok'):
        check(f"SELECT CreateSpatialIndex('wzor_geometria', '{column}')")


def number(value, lower, upper, label):
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise ValueError(f'{label} wymaga liczby od {lower} do {upper}.')
    return value


def validate_locations(locations):
    if not isinstance(locations, list) or len(locations) > MAX_LOCATIONS:
        raise ValueError(f'Podaj listę do {MAX_LOCATIONS} lokalizacji.')
    result = []
    for item in locations:
        if not isinstance(item, dict):
            raise ValueError('Nieprawidłowa lokalizacja.')
        description = item.get('opis', '')
        if not isinstance(description, str) or len(description) > 250:
            raise ValueError('Opis lokalizacji może mieć do 250 znaków.')
        bearing = item.get('azymut')
        if bearing is not None:
            number(bearing, 0, 360, 'Azymut')
            bearing %= 360
        result.append(dict(
            lat=number(item.get('lat'), -MAX_LAT, MAX_LAT, 'Szerokość geograficzna'),
            lon=number(item.get('lon'), -180, 180, 'Długość geograficzna'),
            azymut=bearing, opis=description.strip(),
            kat=number(item.get('kat', 60), 1, 180, 'Kąt widzenia'),
            zasieg=number(item.get('zasieg', 200), 1, 50000, 'Zasięg'),
        ))
    return result


def sector(location):
    """Łuk co najwyżej co 5 stopni. Taka sama projekcja jak w podglądzie Leaflet."""
    if location['azymut'] is None:
        return None
    lat, lon = location['lat'], location['lon']
    phi = math.radians(lat)
    arc = location['zasieg'] / 6371000
    angle = location['kat']
    steps = 2 * math.ceil(angle / 10)
    ring = [[lon, lat]]
    for i in range(steps + 1):
        bearing = math.radians(location['azymut'] + angle * (i / steps - .5))
        end = math.asin(math.sin(phi) * math.cos(arc) +
                        math.cos(phi) * math.sin(arc) * math.cos(bearing))
        delta = math.atan2(math.sin(bearing) * math.sin(arc) * math.cos(phi),
                           math.cos(arc) - math.sin(phi) * math.sin(end))
        ring.append([lon + math.degrees(delta), math.degrees(end)])
    ring.append([lon, lat])
    return json.dumps({'type': 'Polygon', 'coordinates': [ring]})


def replace_locations(db, pattern_id, locations):
    db.execute('DELETE FROM wzor_geometria WHERE wzor_id = ?', (pattern_id,))
    db.executemany("""
        INSERT INTO wzor_geometria (wzor_id, opis, azymut, kat, zasieg, punkt, widok)
        VALUES (:wzor_id, :opis, :azymut, :kat, :zasieg, MakePoint(:lon, :lat, 4326),
                SetSRID(GeomFromGeoJSON(:sector), 4326))
    """, (dict(item, wzor_id=pattern_id, sector=sector(item)) for item in locations))


def add_location_counts(db, patterns):
    """Listy katalogu działają również przed inicjalizacją mapy i bez modułu SpatiaLite."""
    counts = {}
    if has_map(db):
        ids = [row['wzor_id'] for row in patterns]
        counts = dict(db.execute(f"""
            SELECT wzor_id, COUNT(*) FROM wzor_geometria
            WHERE wzor_id IN ({','.join('?' for _ in ids)}) GROUP BY wzor_id
        """, ids))
    for row in patterns:
        row['liczba_lokalizacji'] = counts.get(row['wzor_id'], 0)


@lru_cache(maxsize=1)
def town_centers():
    centers = {}
    with Path(__file__).with_name('data').joinpath('geonames-pl.tsv').open(encoding='utf-8') as src:
        for line in src:
            if not line.startswith('#'):
                name, lat, lon = line.split('\t')
                centers[name.casefold()] = [float(lat), float(lon)]
    return centers


def initial_center(db, town_id):
    """Początkowy widok mapy, niezależny od zapisanych punktów wzoru."""
    columns = {row[1] for row in db.execute('PRAGMA table_info(miasta)')}
    towns = []
    if town_id is not None:
        towns.append(db.execute('SELECT * FROM miasta WHERE miasto_id = ?', (town_id,)).fetchone())
    if 'default' in columns:
        towns.append(db.execute("""
            SELECT * FROM miasta WHERE lower("default") IN ('1', 'true') ORDER BY miasto_id LIMIT 1
        """).fetchone())
    for town in towns:
        if not town or not town['miasto_nazwa']:
            continue
        name = town['miasto_nazwa']
        coords = town_centers().get(name.strip().casefold())
        if coords:
            return dict(name=name, coords=coords, geonames=True)
        # Małe miejscowości spoza wykazu mogą już mieć opisane ujęcia.
        lat, lon = db.execute("""
            SELECT AVG(Y(g.punkt)), AVG(X(g.punkt))
            FROM wzor_geometria g JOIN wzory w ON w.wzor_id = g.wzor_id
            WHERE w.miasto_id = ?
        """, (town['miasto_id'],)).fetchone()
        if lat is not None:
            return dict(name=name, coords=[lat, lon])
    return None


def map_rows(db, pattern_id=None, args=None, *, queue_user=None, offset=0):
    """Jeden wiersz na ujęcie niezależnie od liczby wydań wzoru."""
    args = args or {}
    where, editions, params = [], [], {}
    order = 'w.wzor_id, g.id'
    total = 'NULL'
    if queue_user is not None:
        where.append('g.id IS NULL')
        if not queue_user['is_admin']:
            params['owner'] = queue_user['user_id']
            where.append(f'NOT EXISTS ({UNEDITABLE_EDITION.format(pattern="w.wzor_id")})')
        params.update(limit=QUEUE_LIMIT, offset=offset)
        order = 'm.miasto_nazwa, p.wydawca_key, w.wzor_numer, w.wzor_id LIMIT :limit OFFSET :offset'
        total = 'COUNT(*) OVER ()'
    elif pattern_id is not None:
        where.append('w.wzor_id = :pattern')
        params['pattern'] = pattern_id
    else:
        where.append('g.id IS NOT NULL')
    if args.get('q'):
        params['q'] = args['q'].strip().casefold()
        where.append("""(instr(casefold(g.opis), :q) OR instr(casefold(w.wzor_opis), :q)
                      OR instr(casefold(m.miasto_nazwa), :q)
                      OR instr(casefold(COALESCE(p.wydawca_key, '') || '-' || w.wzor_numer), :q))""")
    for field in ('autor_id', 'wydawca_id', 'miasto_id'):
        if args.get(field):
            where.append(f'w.{field} = :{field}')
            params[field] = args[field]
    for key, op in [('od', '>='), ('do', '<=')]:
        if args.get(key):
            if not args[key].isascii() or not args[key].isdigit() or len(args[key]) != 4:
                raise ValueError('Podaj czterocyfrowy rok wydania.')
            params[key] = int(args[key])
            editions.append(f"CAST(wydanie_rok AS INTEGER) {op} :{key}")
    if editions:
        if params.get('od', 0) > params.get('do', 9999):
            raise ValueError('Początek okresu jest późniejszy niż koniec.')
        editions.append('CAST(wydanie_rok AS INTEGER) > 0')
    if pattern_id is not None:
        editions.append('wzor_id = :pattern')
    elif queue_user is None:
        editions.append('wzor_id IN (SELECT wzor_id FROM wzor_geometria)')
    if 'lat' in args or 'lon' in args or args.get('promien'):
        try:
            lat, lon = float(args.get('lat', '')), float(args.get('lon', ''))
        except ValueError:
            raise ValueError('Wskaż punkt na mapie.') from None
        params.update(lat=number(lat, -MAX_LAT, MAX_LAT, 'Szerokość'),
                      lon=number(lon, -180, 180, 'Długość'))
        if args.get('promien'):
            try:
                radius = float(args['promien'])
            except ValueError:
                raise ValueError('Nieprawidłowy promień.') from None
            params['radius'] = number(radius, 1, 50000, 'Promień')
            where.append("""ST_Distance(g.punkt, MakePoint(:lon, :lat, 4326), 1)
                            BETWEEN 0 AND :radius""")
        else:
            where.append("""g.id IN (SELECT ROWID FROM SpatialIndex
                          WHERE f_table_name='wzor_geometria' AND f_geometry_column='widok'
                          AND search_frame=MakePoint(:lon, :lat, 4326))
                          AND ST_Intersects(g.widok, MakePoint(:lon, :lat, 4326)) = 1""")
    return db.execute(f"""
        WITH matching AS (
            SELECT wzor_id, COALESCE(MIN(CASE WHEN awers_id IS NOT NULL THEN wydanie_id END),
                                      MIN(wydanie_id)) AS wydanie_id,
                   MIN(NULLIF(CAST(wydanie_rok AS INTEGER), 0)) AS rok_od,
                   MAX(NULLIF(CAST(wydanie_rok AS INTEGER), 0)) AS rok_do
            FROM wydanie WHERE {' AND '.join(editions) or '1'} GROUP BY wzor_id
        )
        SELECT {total} AS total, w.miasto_id, w.wzor_id, w.wzor_numer, w.wzor_opis, p.wydawca_key, p.wydawca_nazwa,
               a.autor_nazwa, m.miasto_nazwa, e.wydanie_id, e.awers_id, d.rok_od, d.rok_do,
               g.id, g.opis, g.azymut, g.kat, g.zasieg, X(g.punkt) AS lon, Y(g.punkt) AS lat
        FROM wzory w JOIN matching d ON d.wzor_id = w.wzor_id
        JOIN wydanie e ON e.wydanie_id = d.wydanie_id
        LEFT JOIN autorzy a ON a.autor_id = w.autor_id
        LEFT JOIN wydawcy p ON p.wydawca_id = w.wydawca_id
        LEFT JOIN miasta m ON m.miasto_id = w.miasto_id
        LEFT JOIN wzor_geometria g ON g.wzor_id = w.wzor_id
        WHERE {' AND '.join(where)} ORDER BY {order}
    """, params).fetchall()
