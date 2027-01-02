from hashlib import sha256
from logging.handlers import RotatingFileHandler
import logging
from urllib.parse import quote_plus, urlencode, urlsplit
from authlib.integrations.flask_client import OAuth
import sqlite3
import os
import re
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile
from os import environ as env
from flask import Flask, url_for, redirect, render_template, request, g, send_from_directory, abort, jsonify,session
from PIL import Image, ImageOps
from threading import Lock
from time import time_ns
from waitress import serve
from dotenv import find_dotenv, load_dotenv
from markdown_it import MarkdownIt
import map_data
from accounts import account_access, can_edit, can_edit_pattern, editable_pattern_ids, register_user
from identity import identity_provider, profile_data, profile_fields
from parsers import pair_scans
from migrate_sources import ensure_sources

ENV_FILE = find_dotenv()
if ENV_FILE:
    print("Load .env values from", ENV_FILE)
    load_dotenv(ENV_FILE)

MY_URL = env.get("MY_URL", "").rstrip("/")
AUTH0_DOMAIN = env.get("AUTH0_DOMAIN")
AUTH0_CLIENT_ID = env.get("AUTH0_CLIENT_ID")
AUTH0_CLIENT_SECRET = env.get("AUTH0_CLIENT_SECRET")
DATA_ROOT = os.path.abspath(env.get("DATA_ROOT", "."))

admins = {sid for sid in (env.get('ADMIN_SID'), env.get('ADMIN_SID_BACKUP')) if sid}

# Wspólna lista tagów do wyszukiwania i edycji pocztówek.
AVAILABLE_TAGS = [
    'panorama',
    'kolor',
    'ramka',
    'lotnicze',
    'text',
]

# Pierwsza opcja wyznacza domyślne sortowanie w formularzu i w API.
COMMON_SORT_FIELDS = {
    'miasto_nazwa': ('Miasto', 'm.miasto_nazwa'),
    'autor_nazwa': ('Autor', 'a.autor_nazwa'),
    'wydawca_nazwa': ('Seria', 'pub.wydawca_nazwa'),
}
SEARCH_SORT_FIELDS = {
    'wydanie_rok': ('Rok wydania', 'wyd.wydanie_rok'),
    'wzor_numer': ('Numer', 'wz.wzor_numer'),
    **COMMON_SORT_FIELDS,
}
PATTERN_SORT_FIELDS = {
    'wzor_numer': ('Numer wzoru', 'wz.wzor_numer'),
    **COMMON_SORT_FIELDS,
}
SQLITE_MAX_INTEGER = 2**63 - 1
EDITABLE_DICTIONARIES = {
    'miasta': ('miasto_id', 'miasto_nazwa'),
    'autorzy': ('autor_id', 'autor_nazwa'),
}

file_handler = RotatingFileHandler(os.path.join(env.get("LOG_ROOT", "./"), "pocztowka_app.log"), maxBytes=1024000, backupCount=10)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s %(levelname)s: %(message)s'
))
file_handler.setLevel(logging.INFO)

app = Flask(__name__)
app.logger.addHandler(file_handler)
app.logger.setLevel(logging.INFO)

app.secret_key = env.get("APP_SECRET_KEY")


DATABASE = os.path.join(DATA_ROOT, 'instance/pocztowki.db')
IMAGE_FOLDER = os.path.join(DATA_ROOT, 'images')
THUMB_FOLDER = os.path.join(IMAGE_FOLDER, 'thumbnails')
ICON_FOLDER = os.path.join(app.root_path, 'icons')
THUMB_SIZE = 120  # Max szerokość/wysokość w pikselach

oauth = OAuth(app)

oauth.register(
    "auth0",
    client_id=AUTH0_CLIENT_ID,
    client_secret=AUTH0_CLIENT_SECRET,
    client_kwargs={
        "scope": "openid profile email",
    },
    server_metadata_url=f'https://{AUTH0_DOMAIN}/.well-known/openid-configuration'
)

def session_profile():
    return profile_data((session.get('user') or {}).get('userinfo') or {})


def get_user_data():
    userinfo = session_profile()
    if not userinfo:
        return {}
    sub = userinfo.get('sub')
    if not isinstance(sub, str) or not sub:
        return {}
    db = get_db()
    access = account_access(db, sub, admins)
    if access['user_id'] is None:
        # Sesja założona przed migracją tabeli users.
        with db:
            register_user(db, userinfo)
        access = account_access(db, sub, admins)
    picture = userinfo.get('picture')
    if not isinstance(picture, str) or not picture.startswith('https://') or not valid_web_url(picture):
        userinfo.pop('picture', None)
    return {**userinfo, **access}


def has_tag(tags, requested_tag):
    return any(tag.strip().casefold() == requested_tag for tag in str(tags or '').split(','))


def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
        db.create_function('has_tag', 2, has_tag)
        ensure_sources(db)
    return db

@app.before_request
def log_request_info():
    # app.logger.info('Headers: %s', request.headers)
    # app.logger.info('Body: %s', request.get_data())
    email = session_profile().get("email", "")
    ip = request.headers.get('X-Real-Ip', '0.0.0.0')
    app.logger.info('%s (%s) %s %s', ip, email, request.method, request.path)


@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

@app.route("/login")
def login():
    if not all((MY_URL, AUTH0_DOMAIN, AUTH0_CLIENT_ID, AUTH0_CLIENT_SECRET, app.secret_key)):
        abort(503, description='Logowanie nie jest skonfigurowane.')
    return oauth.auth0.authorize_redirect(redirect_uri=f'{MY_URL}/callback', connection='google-oauth2')


@app.route("/callback", methods=["GET", "POST"])
def callback():
    token = oauth.auth0.authorize_access_token()
    claims = profile_data(token.get("userinfo") or {})
    if not isinstance(claims.get('sub'), str) or not claims['sub']:
        abort(403)
    db = get_db()
    with db:
        register_user(db, claims)
    session["user"] = {"userinfo": claims}
    return redirect("/")

@app.route("/logout")
def logout():
    session.clear()
    if not all((MY_URL, AUTH0_DOMAIN, AUTH0_CLIENT_ID)):
        return redirect("/")
    return redirect(
        "https://" + AUTH0_DOMAIN
        + "/v2/logout?"
        + urlencode(
            {
                "returnTo": f'{MY_URL}/',
                "client_id": AUTH0_CLIENT_ID,
            },
            quote_via=quote_plus,
        )
    )

@app.route("/api/userdata.json")
def userdata():
    return jsonify(get_user_data()), 200, {'Cache-Control': 'no-store'}


@app.route('/profile')
def profile():
    user = get_user_data()
    claims = session_profile()
    if not user:
        abort(403)
    return render_template(
        'profile.html', user=user, provider=identity_provider(claims),
        fields=profile_fields(claims),
    ), 200, {'Cache-Control': 'no-store'}


# Helper do konwersji wierszy DB na dict (dla JSON)
def dict_from_row(row):
    return dict(zip(row.keys(), row))


def dict_list_from_rows(rows):
    return [dict_from_row(r) for r in rows]


@app.route('/icons/<path:path>')
def send_icons(path):
    return send_from_directory(ICON_FOLDER, path)

@app.route('/images/<int:img_id>.jpg')
def serve_original_image(img_id):
    """Serwuje pełny obrazek"""
    return send_from_directory(IMAGE_FOLDER, f"{img_id}.jpg")


crop_lock = Lock()


@app.route('/api/card/<int:wydanie_id>/scan/<int:img_id>/crop', methods=['POST'])
def crop_scan(wydanie_id, img_id):
    user = get_user_data()
    if not user.get('can_import'):
        abort(403)
    db = get_db()
    card = db.execute(
        'SELECT awers_id, rewers_id, added_by, zrodlo_id FROM wydanie WHERE wydanie_id = ?', (wydanie_id,)
    ).fetchone()
    if not card or img_id not in (card['awers_id'], card['rewers_id']):
        abort(404)
    if not can_edit(user, card):
        abort(403)
    if not user['is_admin'] and db.execute(
            'SELECT 1 FROM wydanie WHERE wydanie_id != ? AND ? IN (awers_id, rewers_id) LIMIT 1',
            (wydanie_id, img_id)).fetchone():
        return jsonify(error='Ten skan jest współdzielony z innym wydaniem.'), 403
    data = request.get_json(silent=True)
    fields = ('width', 'height', 'left', 'top', 'right', 'bottom')
    if not isinstance(data, dict) or any(type(data.get(k)) is not int for k in fields):
        return jsonify(error='Nieprawidłowe współrzędne kadru.'), 400
    width, height, left, top, right, bottom = (data[k] for k in fields)
    if not (0 <= left < right <= width and 0 <= top < bottom <= height) or (
            right - left == width and bottom - top == height):
        return jsonify(error='Zaznacz fragment skanu.'), 400

    path = Path(IMAGE_FOLDER) / f'{img_id}.jpg'
    with crop_lock:
        if not path.is_file():
            abort(404)
        temp_path = None
        try:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source)
                if image.size != (width, height):
                    return jsonify(error='Skan się zmienił. Odśwież stronę i zaznacz kadr ponownie.'), 409
                cropped = image.crop((left, top, right, bottom)).convert('RGB')
                with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                    temp_path = Path(temp.name)
                    cropped.save(temp, 'JPEG', quality=97, subsampling=0,
                                 dpi=image.info.get('dpi', (72, 72)))
            backups = path.parent / 'backups'
            backups.mkdir(mode=0o700, exist_ok=True)
            # Zachowaj stary plik przed atomową podmianą, bez nadpisywania kopii.
            os.link(path, backups / f'{img_id}_{time_ns()}.jpg')
            os.replace(temp_path, path)
        except (OSError, Image.DecompressionBombError):
            app.logger.exception('Błąd kadrowania skanu %s', img_id)
            return jsonify(error='Nie udało się zapisać kopii lub kadru. Skan pozostał bez zmian.'), 500
        finally:
            if temp_path:
                temp_path.unlink(missing_ok=True)
    return jsonify(success=True)


@app.route('/images/<int:img_id>_mini.jpg')
def serve_thumbnail(img_id):
    """Generuje, cachuje i serwuje miniaturkę"""
    original_path = os.path.join(IMAGE_FOLDER, f"{img_id}.jpg")
    temp_path = None
    try:
        with open(original_path, 'rb') as original:
            stat = os.fstat(original.fileno())
            version = f'{stat.st_ino:x}-{stat.st_mtime_ns:x}-{stat.st_ctime_ns:x}-{stat.st_size:x}'
            thumb_filename = f'{img_id}_{version}_mini.jpg'
            thumb_path = os.path.join(THUMB_FOLDER, thumb_filename)
            if not os.path.exists(thumb_path):
                os.makedirs(THUMB_FOLDER, exist_ok=True)
                with Image.open(original) as img:
                    img.thumbnail((THUMB_SIZE, THUMB_SIZE))
                    with NamedTemporaryFile(dir=THUMB_FOLDER, delete=False) as temp:
                        temp_path = temp.name
                        img.convert('RGB').save(temp, 'JPEG', quality=85)

                final_stat = os.fstat(original.fileno())
                if (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size) != (
                    final_stat.st_mtime_ns, final_stat.st_ctime_ns, final_stat.st_size
                ):
                    abort(503, description='Skan zmienił się podczas odczytu. Spróbuj ponownie.')
                os.replace(temp_path, thumb_path)
                temp_path = None
    except FileNotFoundError:
        abort(404)
    except (OSError, Image.DecompressionBombError):
        app.logger.exception('Nie udało się odczytać lub zapisać miniatury %s', img_id)
        abort(500)
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass

    return send_from_directory(THUMB_FOLDER, thumb_filename)


@app.route('/api/filters')
def api_filters():
    """Zwraca dane do selectów"""
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("SELECT miasto_id, miasto_nazwa FROM miasta ORDER BY miasto_nazwa ASC")
    cities = dict_list_from_rows(cursor.fetchall())

    cursor.execute("SELECT autor_id, autor_nazwa FROM autorzy ORDER BY autor_nazwa ASC")
    authors = dict_list_from_rows(cursor.fetchall())

    cursor.execute("SELECT wydawca_id, wydawca_nazwa FROM wydawcy ORDER BY wydawca_nazwa ASC")
    publishers = dict_list_from_rows(cursor.fetchall())

    cursor.execute("SELECT cenzura_id, cenzura_numer FROM cenzura ORDER BY cenzura_numer ASC")
    cenzura = dict_list_from_rows(cursor.fetchall())

    sort_fields = PATTERN_SORT_FIELDS if request.args.get('group') == 'wzor' else SEARCH_SORT_FIELDS
    return jsonify({
        'zrodla': dict_list_from_rows(conn.execute(
            'SELECT zrodlo_id, zrodla_nazwa FROM zrodla ORDER BY zrodlo_id != 1, zrodla_nazwa'
        )),
        'miasta': cities,
        'autorzy': authors,
        'wydawcy': publishers,
        'cenzura': cenzura,
        'tagi': AVAILABLE_TAGS,
        'sort': [{'field_id': key, 'field_name': label}
                 for key, (label, _) in sort_fields.items()]
    })


@app.route('/api/dictionaries/<kind>', methods=['POST'])
def create_dictionary_entry(kind):
    if not get_user_data().get('is_admin'):
        return jsonify({'error': 'Edycja wymaga uprawnień administratora.'}), 403
    fields = EDITABLE_DICTIONARIES.get(kind)
    if fields is None:
        abort(404)

    data = request.get_json(silent=True)
    name = data.get('name') if isinstance(data, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200:
        return jsonify({'error': 'Podaj nazwę o długości od 1 do 200 znaków.'}), 400
    name = name.strip()
    id_field, name_field = fields

    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            # Dopasowanie Unicode również dla polskich nazw.
            normalized_name = name.casefold()
            for row in conn.execute(f'SELECT {id_field}, {name_field} FROM {kind} ORDER BY {id_field}'):
                if row[name_field] and row[name_field].strip().casefold() == normalized_name:
                    return jsonify(dict_from_row(row)), 200
            inserted = conn.execute(f'INSERT INTO {kind} ({name_field}) VALUES (?)', (name,))
            entry = conn.execute(
                f'SELECT {id_field}, {name_field} FROM {kind} WHERE {id_field} = ?',
                (inserted.lastrowid,),
            ).fetchone()
            if entry is None:
                raise sqlite3.IntegrityError('Dictionary key was not assigned')
            return jsonify(dict_from_row(entry)), 201
    except sqlite3.Error:
        app.logger.exception('Nie udało się dodać wpisu do słownika %s', kind)
        return jsonify({'error': 'Nie udało się zapisać wpisu słownikowego.'}), 500


@app.route('/api/search')
def api_search():
    """Zwraca listę pocztówek wg filtrów"""
    patterns = request.args.get('group') == 'wzor'
    pattern_id = request.args.get('wzor_id', type=int)
    query = request.args.get('q', '')
    rok_filter = request.args.get('rok', type=int)
    miasto_filter = request.args.get('miasto_id', type=int)
    autor_filter = request.args.get('autor_id', type=int)
    wydawca_filter = request.args.get('wydawca_id', type=str)
    wzor_numer = request.args.get('wzor_numer', type=str)
    cenzura_id = request.args.get('cenzura_id', type=int)
    source_id = request.args.get('zrodlo_id', type=int)
    tag = request.args.get('tag', '').strip().casefold()
    sort_filter = request.args.get('sort')
    offset = request.args.get('offset', type=int, default=0)
    if any(value is not None and not 0 <= value <= SQLITE_MAX_INTEGER
           for value in (rok_filter, miasto_filter, autor_filter, cenzura_id, pattern_id, source_id)):
        return jsonify({'error': 'Wartość filtra poza dozwolonym zakresem.'}), 400
    if not 0 <= offset <= SQLITE_MAX_INTEGER:
        return jsonify({'error': 'Przesunięcie wyników poza dozwolonym zakresem.'}), 400

    conn = get_db()
    cursor = conn.cursor()

    edition_fields = 'MAX(wyd.awers_id) AS awers_id' if patterns else """
        wyd.wydanie_id, wyd.wydanie_numer, wyd.wydanie_rok, wyd.wydanie_naklad,
        wyd.wydanie_tag, wyd.wydanie_cenzura, c.cenzura_numer, wyd.wydanie_zamowienie,
        wyd.awers_id, wyd.rewers_id, wyd.zrodlo_id
    """
    search_summary = not patterns and tag == 'text' and 'wydanie_podsumowanie' in edition_columns(conn)
    if search_summary:
        edition_fields += ', wyd.wydanie_podsumowanie'
    sql = f"""
          SELECT {edition_fields},
                 wz.wzor_id, \
                 wz.wzor_opis, \
                 wz.wydawca_id, \
                 wz.wzor_numer, \
                 (coalesce(pub.wydawca_key, '') || '-' || coalesce(wz.wzor_numer, '')) as wydawca_wzor_numer, \
                 wz.wzor_opis, \
                 m.miasto_nazwa, \
                 a.autor_nazwa
          FROM wydanie wyd
                   LEFT JOIN wzory wz ON wyd.wzor_id = wz.wzor_id
                   LEFT JOIN cenzura c ON wyd.cenzura_id = c.cenzura_id
                   LEFT JOIN miasta m ON wz.miasto_id = m.miasto_id
                   LEFT JOIN autorzy a ON wz.autor_id = a.autor_id
                   LEFT JOIN wydawcy pub ON wz.wydawca_id = pub.wydawca_id
          WHERE 1 = 1 \
          """

    params = []

    if query:
        search_term = f"%{query}%"
        fields = ['wz.wzor_opis', 'wz.wzor_numer']
        if search_summary:
            fields.append('wyd.wydanie_podsumowanie')
        sql += " AND (" + " OR ".join(f"{field} LIKE ?" for field in fields) + ")"
        params.extend([search_term] * len(fields))

    if rok_filter is not None:
        sql += " AND wyd.wydanie_rok = ?"
        params.append(rok_filter)

    if miasto_filter:
        sql += " AND wz.miasto_id = ?"
        params.append(miasto_filter)
    if autor_filter:
        sql += " AND wz.autor_id = ?"
        params.append(autor_filter)
    if wydawca_filter:
        sql += " AND wz.wydawca_id = ?"
        params.append(wydawca_filter)
    if source_id is not None:
        sql += " AND wyd.zrodlo_id = ?"
        params.append(source_id)
    if pattern_id is not None:
        sql += " AND wz.wzor_id = ?"
        params.append(pattern_id)
    if wzor_numer:
        sql += " AND wz.wzor_numer = ?"
        params.append(wzor_numer)

    # W bazach z wpisem "--brak--" o ID 0 jego licznik obejmuje wyłącznie jawne przypisania.
    if cenzura_id == 0 and not conn.execute('SELECT 1 FROM cenzura WHERE cenzura_id = 0').fetchone():
        sql += " AND (wyd.cenzura_id IS NULL OR wyd.cenzura_id = 0)"
    elif cenzura_id is not None:
        sql += " AND wyd.cenzura_id = ?"
        params.append(cenzura_id)
    if tag:
        sql += " AND has_tag(wyd.wydanie_tag, ?)"
        params.append(tag)

    sort_fields = PATTERN_SORT_FIELDS if patterns else SEARCH_SORT_FIELDS
    _, sort_column = sort_fields.get(sort_filter, next(iter(sort_fields.values())))
    if patterns:
        sql += f" AND wz.wzor_id IS NOT NULL GROUP BY wz.wzor_id ORDER BY MIN({sort_column}), wz.wzor_id"
    else:
        sql += f" ORDER BY {sort_column}, wyd.wydanie_id"
    sql += " LIMIT 10 OFFSET ?"
    rows = dict_list_from_rows(cursor.execute(sql, [*params, offset]))
    if patterns and rows:
        user = get_user_data()
        map_data.add_location_counts(conn, rows)
        editable = editable_pattern_ids(conn, user, [row['wzor_id'] for row in rows])
        for row in rows:
            row['can_edit_pattern'] = row['wzor_id'] in editable
        add_editions(conn, rows, check_duplicates=bool(user))
    return jsonify(rows)


# Ten sam klucz służy do importu, oznaczania i usuwania duplikatów.
EDITION_KEY_SQL = """
    zrodlo_id, wydanie_numer, COALESCE(NULLIF(wydanie_naklad, ''), 0),
    NULLIF(wydanie_cenzura, ''), NULLIF(wydanie_zamowienie, ''),
    CAST(COALESCE(NULLIF(wydanie_rok, ''), 0) AS TEXT)
"""


def add_editions(conn, patterns, check_duplicates):
    # Filtry wybierają wzory. Na kafelkach pokazujemy wszystkie ich wydania do limitu.
    by_id = {pattern['wzor_id']: pattern for pattern in patterns}
    for pattern in patterns:
        pattern['wydania'] = []
    placeholders = ','.join('?' for _ in by_id)
    source = 'SELECT *, NULL AS duplicate_id FROM wydanie'
    params = list(by_id)
    if check_duplicates:
        # Porównaj także z wydaniami spoza strony i spoza aktywnych filtrów.
        source = f"""
            SELECT *, COALESCE(NULLIF(MIN(wydanie_id) OVER copies, wydanie_id),
                               NULLIF(MAX(wydanie_id) OVER copies, wydanie_id)) AS duplicate_id
            FROM wydanie WHERE wydanie_numer IN (
                SELECT wydanie_numer FROM wydanie WHERE wzor_id IN ({placeholders})
            )
            WINDOW copies AS (PARTITION BY {EDITION_KEY_SQL})
        """
        params.extend(by_id)
    editions = conn.execute(f"""
        SELECT * FROM (
            SELECT w.wzor_id, w.wydanie_id, w.wydanie_numer, w.wydanie_rok,
                   w.wydanie_naklad, w.wydanie_zamowienie, w.wydanie_tag, c.cenzura_numer,
                   w.wydanie_cenzura, w.duplicate_id,
                   COUNT(*) OVER (PARTITION BY w.wzor_id) AS total,
                   ROW_NUMBER() OVER (PARTITION BY w.wzor_id ORDER BY w.wydanie_rok, w.wydanie_id) AS position
            FROM ({source}) w LEFT JOIN cenzura c ON c.cenzura_id = w.cenzura_id
            WHERE w.wzor_id IN ({placeholders})
        ) WHERE position <= 5 OR duplicate_id IS NOT NULL ORDER BY wzor_id, position
    """, params)
    for row in editions:
        edition = dict(row)
        pattern = by_id[edition.pop('wzor_id')]
        pattern['liczba_wydan'] = edition.pop('total')
        edition.pop('position')
        if edition['duplicate_id'] is None:
            edition.pop('duplicate_id')
            edition.pop('wydanie_cenzura')
        pattern['wydania'].append(edition)


@app.route('/api/card/<int:wydanie_id>/duplicate', methods=['DELETE'])
def delete_duplicate_edition(wydanie_id):
    if not get_user_data().get('is_admin'):
        return jsonify(error='Wymagane są uprawnienia administratora.'), 403
    data = request.get_json(silent=True)
    keep_id = data.get('keep_id') if isinstance(data, dict) else None
    if (type(keep_id) is not int or not 0 < keep_id <= SQLITE_MAX_INTEGER
            or wydanie_id == keep_id or wydanie_id > SQLITE_MAX_INTEGER):
        return jsonify(error='Wskaż inne wydanie do zachowania.'), 400
    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            # Sprawdź ponownie dokładnie tę parę, którą porównywał użytkownik.
            pair = conn.execute(f"""
                SELECT 1 FROM wydanie WHERE wydanie_id IN (?, ?)
                GROUP BY {EDITION_KEY_SQL} HAVING COUNT(*) = 2
            """, (wydanie_id, keep_id)).fetchone()
            if not pair:
                return jsonify(error='Wydania już się nie zgadzają lub jedno z nich usunięto. Odśwież listę.'), 409
            conn.execute('DELETE FROM wydanie WHERE wydanie_id = ?', (wydanie_id,))
        return jsonify(deleted_id=wydanie_id, keep_id=keep_id)
    except sqlite3.Error:
        app.logger.exception('Nie udało się usunąć duplikatu %s', wydanie_id)
        return jsonify(error='Nie udało się usunąć duplikatu.'), 500


# Wstawiamy do widoku tylko HTML wygenerowany przez parser. Wyłączamy surowy
# HTML i zewnętrzne obrazy, zachowujemy domyślną walidację adresów odnośników.
markdown = MarkdownIt('commonmark', {'html': False}).disable('image').enable(['table', 'strikethrough'])
MARKDOWN_LIMIT = 1024 * 1024


def validate_markdown(text):
    if not isinstance(text, str) or '\x00' in text:
        raise ValueError('Opis Markdown musi być tekstem.')
    if len(text.encode('utf-8')) > MARKDOWN_LIMIT:
        raise ValueError('Opis Markdown nie może przekraczać 1 MiB.')
    return text


def edition_columns(conn):
    return {row['name'] for row in conn.execute('PRAGMA table_info(wydanie)')}


def ensure_description_columns(conn):
    # Wywoływane w transakcji zapisu, również dla baz sprzed dodania opisów.
    columns = edition_columns(conn)
    for field in ('wydanie_markdown', 'wydanie_podsumowanie'):
        if field not in columns:
            conn.execute(f'ALTER TABLE wydanie ADD COLUMN {field} TEXT')


@app.route('/api/markdown/preview', methods=['POST'])
def preview_markdown():
    if not get_user_data().get('can_import'):
        return jsonify(error='Podgląd wymaga uprawnień administratora.'), 403
    try:
        text = validate_markdown(request.get_json(silent=True))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(html=markdown.render(text))


@app.route('/api/card/<int:wydanie_id>')
def api_card_detail(wydanie_id):
    conn = get_db()
    cursor = conn.cursor()

    sql = """
          SELECT (SELECT max(wydanie_id) FROM wydanie WHERE wydanie_id < wyd.wydanie_id) AS prev_id,
                 (SELECT min(wydanie_id) FROM wydanie WHERE wydanie_id > wyd.wydanie_id) AS next_id,
                 wyd.*, \
                 wz.wzor_opis, \
                 wz.wydawca_id, \
                 wz.wzor_numer, \
                 m.miasto_id, \
                 m.miasto_nazwa,\
                 a.autor_id, \
                 a.autor_nazwa, \
                 a.autor_lata, \
                 a.autor_url, \
                 c.cenzura_numer, \
                 src.zrodla_nazwa, src.zrodlo_url,
                 pub.wydawca_key, pub.wydawca_nazwa
          FROM wydanie wyd
                   LEFT JOIN wzory wz ON wyd.wzor_id = wz.wzor_id
                   LEFT JOIN miasta m ON wz.miasto_id = m.miasto_id
                   LEFT JOIN autorzy a ON wz.autor_id = a.autor_id
                   LEFT JOIN cenzura c ON wyd.cenzura_id = c.cenzura_id
                   LEFT JOIN wydawcy pub ON wz.wydawca_id = pub.wydawca_id
                   LEFT JOIN zrodla src ON src.zrodlo_id = wyd.zrodlo_id
          WHERE wyd.wydanie_id = ? \
          """
    cursor.execute(sql, (wydanie_id,))
    row = cursor.fetchone()

    if row is None:
        return jsonify({'error': 'Pocztówka nie istnieje'}), 404

    card = dict_from_row(row)
    map_data.add_location_counts(conn, [card])
    user = get_user_data()
    card['can_edit'] = can_edit(user, card)
    card['can_edit_pattern'] = can_edit_pattern(conn, user, card)
    creator_id = card.pop('added_by')
    if creator_id and (user.get('is_admin') or creator_id == user.get('user_id')):
        creator = conn.execute('SELECT COALESCE(name, email, sub) FROM users WHERE user_id = ?',
                               (creator_id,)).fetchone()
        if creator:
            card['added_by_name'] = creator[0]
    card['wydanie_markdown_html'] = markdown.render(card.get('wydanie_markdown') or '')
    return jsonify(card), 200, {'Cache-Control': 'no-store'}


@app.post('/api/card/<int:wydanie_id>/visit')
def record_visit(wydanie_id):
    # Osobne zdarzenie po wyświetleniu. Sam odczyt danych API nie jest wizytą.
    if request.headers.get('X-Card-View') != '1':
        abort(400)
    user = get_user_data()
    db = get_db()
    with db:
        if not user.get('is_admin'):
            db.execute('''UPDATE wydanie SET visits = visits + 1
                          WHERE wydanie_id = ? AND (added_by IS NULL OR added_by IS NOT ?)''',
                       (wydanie_id, user.get('user_id')))
        row = db.execute('SELECT visits FROM wydanie WHERE wydanie_id = ?', (wydanie_id,)).fetchone()
        if not row:
            abort(404)
    return jsonify(visits=row['visits'])


def read_integer(data, field, minimum, empty_value):
    value = data[field]
    if value is None or value == '':
        return empty_value
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,19}', value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= SQLITE_MAX_INTEGER:
        raise ValueError(f'Nieprawidłowa wartość pola {field}.')
    return value


@app.route('/publishers')
def publishers():
    query = request.args.get('q', '').strip()
    rows = get_db().execute("""
        SELECT p.*, COUNT(w.wydanie_id) AS card_count
        FROM wydawcy p
        LEFT JOIN wzory z ON z.wydawca_id = p.wydawca_id
        LEFT JOIN wydanie w ON w.wzor_id = z.wzor_id
        GROUP BY p.wydawca_id
        ORDER BY p.wydawca_nazwa, p.wydawca_id
    """).fetchall()
    if query:
        term = query.casefold()
        rows = [row for row in rows if any(term in str(row[k]).casefold()
                for k in ('wydawca_id', 'wydawca_key', 'wydawca_nazwa'))]
    return render_template('publishers.html', publishers=rows, query=query, user=get_user_data())


@app.route('/publishers/new', defaults={'creating': True})
@app.route('/publishers/edit', defaults={'creating': False})
def edit_publisher(creating):
    user = get_user_data()
    if not user.get('is_admin'):
        abort(403)
    publisher = None
    if not creating:
        publisher = get_db().execute('SELECT * FROM wydawcy WHERE wydawca_id = ?',
                                     (request.args.get('id'),)).fetchone()
        if publisher is None:
            abort(404)
    return render_template('publisher_edit.html', publisher=publisher, user=user)


def parse_pattern_ranges(value):
    """Zwróć uporządkowane, rozłączne przedziały domknięte numerów wzorów."""
    if value is None:
        return []
    if not isinstance(value, str):
        raise ValueError('Zakres wzorów podaj jako tekst, np. 1-34,45,70-89.')
    if not value.strip():
        return []

    intervals = []
    for part in value.split(','):
        match = re.fullmatch(r'([0-9]{1,5})(?:\s*-\s*([0-9]{1,5}))?', part.strip())
        if not match:
            raise ValueError('Podaj numery wzorów od 1 do 99999 oddzielone przecinkami, np. 1-34,45,70-89.')
        start = int(match[1])
        end = int(match[2] or match[1])
        if not start or not end:
            raise ValueError('Numer wzoru musi być większy od zera.')
        if start > end:
            raise ValueError(f'Początek zakresu {start}-{end} jest większy niż koniec.')
        intervals.append((start, end))

    intervals.sort()
    previous_end = 0
    for start, end in intervals:
        if start <= previous_end:
            raise ValueError(f'Numer wzoru {start} występuje w zakresie więcej niż raz.')
        previous_end = end
    return intervals


def publisher_values(data):
    if not isinstance(data, dict):
        raise ValueError('Brak danych serii.')
    values = {}
    for key in ('wydawca_id', 'wydawca_key', 'wydawca_nazwa'):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError('Podaj ID do importu, numer serii i nazwę serii.')
        values[key] = value.strip()
    if re.search(r'[\s%#@+&\-]', values['wydawca_id']):
        raise ValueError('ID do importu nie może zawierać spacji ani znaków - % # @ + &.')
    for key in ('wydawca_rok_od', 'wydawca_rok_do'):
        year = data.get(key)
        if year in (None, ''):
            values[key] = None
        elif re.fullmatch(r'[1-9][0-9]{3}', str(year)):
            values[key] = int(year)
        else:
            raise ValueError('Podaj czterocyfrowy rok lub pozostaw pole puste.')
    if (values['wydawca_rok_od'] and values['wydawca_rok_do']
            and values['wydawca_rok_od'] > values['wydawca_rok_do']):
        raise ValueError('Rok końcowy nie może być wcześniejszy niż początkowy.')
    intervals = parse_pattern_ranges(data.get('wydawca_wzory_zakres'))
    values['wydawca_wzory_zakres'] = ','.join(
        str(start) if start == end else f'{start}-{end}' for start, end in intervals
    ) or None
    return values


@app.route('/api/publishers', methods=['POST', 'PUT', 'DELETE'])
def save_publisher():
    if not get_user_data().get('is_admin'):
        return jsonify(error='Wymagane są uprawnienia administratora.'), 403
    old_id = request.args.get('id')
    conn = get_db()
    try:
        if request.method != 'DELETE':
            values = publisher_values(request.get_json(silent=True))
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if request.method != 'POST' and not conn.execute(
                'SELECT 1 FROM wydawcy WHERE wydawca_id = ?', (old_id,)
            ).fetchone():
                return jsonify(error='Seria nie istnieje.'), 404
            if request.method == 'DELETE':
                if conn.execute("""
                    SELECT 1 FROM wzory z JOIN wydanie w ON w.wzor_id = z.wzor_id
                    WHERE z.wydawca_id = ? LIMIT 1
                """, (old_id,)).fetchone():
                    return jsonify(error='Nie można usunąć serii z przypisanymi pocztówkami.'), 409
                # W schemacie katalogu wydawca_id jest NOT NULL. Puste ID jest zarezerwowane.
                conn.execute("UPDATE wzory SET wydawca_id = '' WHERE wydawca_id = ?", (old_id,))
                conn.execute('DELETE FROM wydawcy WHERE wydawca_id = ?', (old_id,))
                return jsonify(success=True)

            columns = {row['name'] for row in conn.execute('PRAGMA table_info(wydawcy)')}
            for column in ('wydawca_rok_od', 'wydawca_rok_do'):
                if column not in columns:
                    conn.execute(f'ALTER TABLE wydawcy ADD COLUMN {column} INTEGER')
            if 'wydawca_wzory_zakres' not in columns:
                conn.execute('ALTER TABLE wydawcy ADD COLUMN wydawca_wzory_zakres TEXT')
            if request.method == 'POST':
                conn.execute("""
                    INSERT INTO wydawcy (wydawca_id, wydawca_key, wydawca_nazwa,
                        wydawca_rok_od, wydawca_rok_do, wydawca_wzory_zakres)
                    VALUES (:wydawca_id, :wydawca_key, :wydawca_nazwa,
                        :wydawca_rok_od, :wydawca_rok_do, :wydawca_wzory_zakres)
                """, values)
            else:
                conn.execute('PRAGMA defer_foreign_keys = ON')
                conn.execute("""
                    UPDATE wydawcy SET wydawca_id = :wydawca_id, wydawca_key = :wydawca_key,
                        wydawca_nazwa = :wydawca_nazwa, wydawca_rok_od = :wydawca_rok_od,
                        wydawca_rok_do = :wydawca_rok_do, wydawca_wzory_zakres = :wydawca_wzory_zakres
                    WHERE wydawca_id = :old_id
                """, {**values, 'old_id': old_id})
                if old_id != values['wydawca_id']:
                    conn.execute('UPDATE wzory SET wydawca_id = ? WHERE wydawca_id = ?',
                                 (values['wydawca_id'], old_id))
        return jsonify(values), 201 if request.method == 'POST' else 200
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except sqlite3.IntegrityError:
        return jsonify(error='Istnieje już seria o takim ID do importu, numerze lub nazwie.'), 409
    except sqlite3.Error:
        app.logger.exception('Błąd zapisu serii')
        return jsonify(error='Nie udało się zapisać zmian.'), 500


def valid_web_url(value):
    try:
        url = urlsplit(value)
        url.port  # Sprawdzenie poprawności portu.
        return (url.scheme in ('http', 'https') and bool(url.hostname)
                and url.username is None and url.password is None
                and not any(char.isspace() or ord(char) < 32 for char in value))
    except ValueError:
        return False


def source_code(name):
    # Nazwa musi dać się wpisać w nazwie pliku, bez separatorów metadanych.
    return re.sub(r'[\W_]+', '_', name, flags=re.UNICODE).strip('_')


@app.route('/zrodla')
@app.route('/sources')
def sources():
    query = request.args.get('q', '').strip()
    rows = get_db().execute("""
        SELECT s.*, COUNT(w.wydanie_id) AS edition_count, COALESCE(u.name, u.email, u.sub) AS administrator
        FROM zrodla s LEFT JOIN wydanie w ON w.zrodlo_id = s.zrodlo_id
        LEFT JOIN users u ON u.user_id = s.administrator_id
        GROUP BY s.zrodlo_id
        ORDER BY s.zrodlo_id != 1, s.zrodla_nazwa
    """)
    results = []
    for row in rows:
        code = '&' + source_code(row['zrodla_nazwa'])
        if query and not any(query.casefold() in field.casefold()
                             for field in (row['zrodla_nazwa'], row['zrodlo_url'] or '', code)):
            continue
        results.append(dict(row, code=code, link=valid_web_url(row['zrodlo_url'] or '')))
    return render_template('sources.html', sources=results, query=query, user=get_user_data())


@app.route('/sources/new', defaults={'source_id': None})
@app.route('/sources/<int:source_id>/edit')
def edit_source(source_id):
    user = get_user_data()
    if not user.get('is_admin'):
        abort(403)
    source = None
    if source_id is not None:
        source = get_db().execute('SELECT * FROM zrodla WHERE zrodlo_id = ?', (source_id,)).fetchone()
        if not source:
            abort(404)
    users = get_db().execute('SELECT * FROM users ORDER BY name COLLATE NOCASE, email, user_id').fetchall()
    return render_template('source_edit.html', source=source, user=user, users=users), 200, {'Cache-Control': 'no-store'}


@app.route('/api/sources', methods=['POST'], defaults={'source_id': None})
@app.route('/api/sources/<int:source_id>', methods=['PUT'])
def update_source(source_id):
    if not get_user_data().get('is_admin'):
        return jsonify(error='Edycja wymaga uprawnień administratora.'), 403
    data = request.get_json(silent=True)
    name = data.get('zrodla_nazwa') if isinstance(data, dict) else None
    if not isinstance(name, str) or not source_code(name) or len(name.strip()) > 200:
        return jsonify(error='Podaj nazwę źródła zawierającą litery lub cyfry, do 200 znaków.'), 400
    name = name.strip()
    url = data.get('zrodlo_url', '')
    if not isinstance(url, str) or len(url.strip()) > 2048 or (url.strip() and not valid_web_url(url.strip())):
        return jsonify(error='Podaj poprawny adres HTTP lub HTTPS albo pozostaw pole puste.'), 400
    creating = source_id is None
    try:
        administrator = read_integer(data, 'administrator_id', 1, None) if 'administrator_id' in data else None
    except ValueError as error:
        return jsonify(error=str(error)), 400
    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if administrator is not None and not conn.execute(
                    'SELECT 1 FROM users WHERE user_id = ?', (administrator,)).fetchone():
                return jsonify(error='Wybierz istniejącego użytkownika.'), 400
            code = source_code(name)
            for row in conn.execute('SELECT zrodla_nazwa FROM zrodla WHERE zrodlo_id IS NOT ?', (source_id,)):
                if source_code(row['zrodla_nazwa']).casefold() == code.casefold():
                    return jsonify(error=f'Źródło o kodzie &{code} już istnieje.'), 409
            values = (name, url.strip() or None)
            if creating:
                source_id = conn.execute(
                    'INSERT INTO zrodla (zrodla_nazwa, zrodlo_url) VALUES (?, ?)', values
                ).lastrowid
            elif not conn.execute('UPDATE zrodla SET zrodla_nazwa = ?, zrodlo_url = ? WHERE zrodlo_id = ?',
                                  (*values, source_id)).rowcount:
                return jsonify(error='Źródło nie istnieje.'), 404
            if 'administrator_id' in data:
                conn.execute('UPDATE zrodla SET administrator_id = ? WHERE zrodlo_id = ?',
                             (administrator, source_id))
        return jsonify(success=True, zrodlo_id=source_id), 201 if creating else 200
    except sqlite3.Error:
        app.logger.exception('Nie udało się zapisać źródła %s', source_id)
        return jsonify(error='Nie udało się zapisać źródła.'), 500


@app.route('/api/sources/<int:source_id>', methods=['DELETE'])
def delete_source(source_id):
    if not get_user_data().get('is_admin'):
        return jsonify(error='Usuwanie wymaga uprawnień administratora.'), 403
    if source_id == 1:
        return jsonify(error='Nie można usunąć domyślnego źródła kolekcji prywatnej.'), 409
    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute('SELECT 1 FROM wydanie WHERE zrodlo_id = ? LIMIT 1', (source_id,)).fetchone():
                return jsonify(error='Nie można usunąć źródła z przypisanymi pocztówkami.'), 409
            if not conn.execute('DELETE FROM zrodla WHERE zrodlo_id = ?', (source_id,)).rowcount:
                return jsonify(error='Źródło nie istnieje.'), 404
        return jsonify(success=True)
    except sqlite3.Error:
        app.logger.exception('Nie udało się usunąć źródła %s', source_id)
        return jsonify(error='Nie udało się usunąć źródła.'), 500


@app.route('/towns')
def towns():
    query = request.args.get('q', '').strip()
    rows = get_db().execute("""
        SELECT m.*, COUNT(DISTINCT w.wzor_id) AS pattern_count
        FROM miasta m
        LEFT JOIN wzory z ON z.miasto_id = m.miasto_id
        LEFT JOIN wydanie w ON w.wzor_id = z.wzor_id
        GROUP BY m.miasto_id
        ORDER BY m.miasto_nazwa, m.miasto_id
    """).fetchall()
    if query:
        term = query.casefold()
        rows = [row for row in rows if any(
            term in (row[field] or '').casefold()
            for field in ('miasto_nazwa', 'aliases') if field in row.keys()
        )]
    return render_template('towns.html', towns=rows, query=query, user=get_user_data())


@app.route('/towns/new', defaults={'town_id': None})
@app.route('/towns/<int:town_id>/edit')
def edit_town(town_id):
    user = get_user_data()
    if not user.get('is_admin'):
        abort(403)
    town = None
    if town_id is not None:
        town = get_db().execute('SELECT * FROM miasta WHERE miasto_id = ?', (town_id,)).fetchone()
        if town is None:
            abort(404)
    return render_template('town_edit.html', town=town, user=user)


@app.route('/api/towns/<int:town_id>', methods=['DELETE'])
def delete_town(town_id):
    if not get_user_data().get('is_admin'):
        return jsonify(error='Usuwanie wymaga uprawnień administratora.'), 403
    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("""
                SELECT 1 FROM wzory z JOIN wydanie w ON w.wzor_id = z.wzor_id
                WHERE z.miasto_id = ? LIMIT 1
            """, (town_id,)).fetchone():
                return jsonify(error='Nie można usunąć miejscowości z przypisanymi pocztówkami.'), 409
            if not conn.execute('SELECT 1 FROM miasta WHERE miasto_id = ?', (town_id,)).fetchone():
                return jsonify(error='Miejscowość nie istnieje.'), 404
            conn.execute('UPDATE wzory SET miasto_id = NULL WHERE miasto_id = ?', (town_id,))
            conn.execute('DELETE FROM miasta WHERE miasto_id = ?', (town_id,))
        return jsonify(success=True)
    except sqlite3.Error:
        app.logger.exception('Nie udało się usunąć miejscowości %s', town_id)
        return jsonify(error='Nie udało się usunąć miejscowości.'), 500


@app.route('/api/towns', methods=['POST'], defaults={'town_id': None})
@app.route('/api/towns/<int:town_id>', methods=['PUT'])
def update_town(town_id):
    if not get_user_data().get('is_admin'):
        return jsonify(error='Edycja wymaga uprawnień administratora.'), 403
    data = request.get_json(silent=True)
    name = data.get('miasto_nazwa') if isinstance(data, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200:
        return jsonify(error='Podaj nazwę miejscowości o długości od 1 do 200 znaków.'), 400
    name = name.strip()
    aliases = data.get('aliases', '')
    if not isinstance(aliases, str):
        return jsonify(error='Nazwy alternatywne muszą być tekstem.'), 400
    creating = town_id is None
    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if not creating and not conn.execute('SELECT 1 FROM miasta WHERE miasto_id = ?', (town_id,)).fetchone():
                return jsonify(error='Miejscowość nie istnieje.'), 404
            for row in conn.execute('SELECT miasto_nazwa FROM miasta WHERE miasto_id IS NOT ?', (town_id,)):
                if (row['miasto_nazwa'] or '').strip().casefold() == name.casefold():
                    return jsonify(error='Miejscowość o tej nazwie już istnieje.'), 409
            if creating:
                town_id = conn.execute('INSERT INTO miasta (miasto_nazwa) VALUES (?)', (name,)).lastrowid
            else:
                conn.execute('UPDATE miasta SET miasto_nazwa = ? WHERE miasto_id = ?', (name, town_id))
            if 'aliases' in data:
                if 'aliases' not in {row['name'] for row in conn.execute('PRAGMA table_info(miasta)')}:
                    conn.execute('ALTER TABLE miasta ADD COLUMN aliases TEXT')
                conn.execute('UPDATE miasta SET aliases = ? WHERE miasto_id = ?', (aliases.strip() or None, town_id))
        return jsonify(success=True, miasto_id=town_id), 201 if creating else 200
    except sqlite3.Error:
        app.logger.exception('Nie udało się zapisać miejscowości %s', town_id)
        return jsonify(error='Nie udało się zapisać miejscowości.'), 500


@app.route('/cenzura')
def censorship():
    return render_censorship_list(by_number=request.args.get('view') == 'number')


def render_censorship_list(*, by_number, error=None):
    query = request.args.get('q', '').strip()
    marks = get_db().execute("""
        SELECT c.*, COUNT(w.wydanie_id) AS card_count
        FROM cenzura c LEFT JOIN wydanie w ON w.cenzura_id = c.cenzura_id
        GROUP BY c.cenzura_id
        ORDER BY c.cenzura_numer COLLATE NOCASE, c.year_from, c.cenzura_id
    """).fetchall()
    if query:
        marks = [mark for mark in marks if query.casefold() in mark['cenzura_numer'].casefold()]
    user = get_user_data()
    if by_number and user.get('is_admin'):
        session.setdefault('censorship_token', secrets.token_urlsafe())
    return render_template('censorship.html', marks=marks, query=query, user=user,
                           by_number=by_number, error=error)


@app.route('/cenzura/<int:mark_id>/delete', methods=['POST'])
def delete_censorship(mark_id):
    if not get_user_data().get('is_admin'):
        abort(403)
    if not session.get('censorship_token') or request.form.get('token') != session['censorship_token']:
        abort(403)
    conn = get_db()
    with conn:
        result = conn.execute('''
            DELETE FROM cenzura WHERE cenzura_id = ?
            AND NOT EXISTS (SELECT 1 FROM wydanie WHERE cenzura_id = ?)
        ''', (mark_id, mark_id))
        if not result.rowcount:
            if not conn.execute('SELECT 1 FROM cenzura WHERE cenzura_id = ?', (mark_id,)).fetchone():
                abort(404)
            return render_censorship_list(by_number=True, error='Nie można usunąć znaku przypisanego do pocztówek.'), 409
    return redirect(url_for('censorship', view='number'))


@app.route('/cenzura/new', defaults={'mark_id': None}, methods=['GET', 'POST'])
@app.route('/cenzura/<int:mark_id>/edit', methods=['GET', 'POST'])
def edit_censorship(mark_id):
    user = get_user_data()
    if not user.get('is_admin'):
        abort(403)
    conn = get_db()
    creating = mark_id is None
    mark = {}
    if creating:
        session.setdefault('censorship_token', secrets.token_urlsafe())
        if request.method == 'POST' and request.form.get('token') != session['censorship_token']:
            abort(403)
    else:
        mark = conn.execute('SELECT * FROM cenzura WHERE cenzura_id = ?', (mark_id,)).fetchone()
        if mark is None:
            abort(404)
    error = None
    status = 200
    if request.method == 'POST':
        mark = {key: request.form.get(key, '').strip()
                for key in ('cenzura_numer', 'year_from', 'year_to')}
        start, end = mark['year_from'], mark['year_to']
        status = 400
        if not mark['cenzura_numer']:
            error = 'Podaj numer cenzury.'
        elif not re.fullmatch('[0-9]{4}', start) or (end and not re.fullmatch('[0-9]{4}', end)):
            error = 'Podaj rok początkowy i opcjonalnie końcowy w formacie RRRR.'
        elif end and end < start:
            error = 'Rok końcowy nie może być wcześniejszy niż początkowy.'
        else:
            try:
                with conn:
                    values = (mark['cenzura_numer'], start, end or None)
                    if creating:
                        conn.execute(
                            'INSERT INTO cenzura (cenzura_numer, year_from, year_to) VALUES (?, ?, ?)',
                            values,
                        )
                    else:
                        updated = conn.execute(
                            'UPDATE cenzura SET cenzura_numer = ?, year_from = ?, year_to = ? WHERE cenzura_id = ?',
                            (*values, mark_id),
                        )
                        if not updated.rowcount:
                            abort(404)
                return redirect(url_for('censorship', view='number'))
            except sqlite3.Error:
                app.logger.exception('Nie udało się zapisać znaku cenzury %s', mark_id)
                error = 'Nie udało się zapisać zmian.'
                status = 500
    return render_template('censorship_edit.html', mark=mark, creating=creating, user=user, error=error), status


@app.route('/kompletnosc')
def completeness():
    db = get_db()
    publishers = db.execute("""
        SELECT * FROM wydawcy
        ORDER BY wydawca_nazwa, wydawca_id
    """).fetchall()
    publisher_id = request.args.get('wydawca_id')
    if publisher_id is None and publishers:
        publisher_id = publishers[0]['wydawca_id']
    publisher = next((dict(p) for p in publishers if p['wydawca_id'] == publisher_id), None)
    if publisher_id is not None and publisher is None:
        abort(404)

    try:
        intervals = parse_pattern_ranges((publisher or {}).get('wydawca_wzory_zakres'))
    except ValueError as error:
        return render_template('completeness.html', publishers=publishers, publisher=publisher,
                               range_error=str(error), user=get_user_data())

    # Przedziały są rozłączne, więc zbiór zawiera najwyżej 99 999 numerów.
    selected = {n for start, end in intervals for n in range(start, end + 1)}
    patterns = {}
    if publisher:
        rows = db.execute("""
            SELECT z.wzor_numer, w.wydanie_id, w.awers_id, w.zrodlo_id
            FROM wzory z LEFT JOIN wydanie w ON w.wzor_id = z.wzor_id
            WHERE z.wydawca_id = ?
            ORDER BY w.wydanie_id IS NULL, w.zrodlo_id != 1, w.wydanie_id
        """, (publisher_id,))
        images = Path(IMAGE_FOLDER)
        for row in rows:
            number = row['wzor_numer']
            if isinstance(number, str) and re.fullmatch(r'[0-9]{1,19}', number):
                number = int(number)
            if not isinstance(number, int) or number < 1 or (selected and number not in selected):
                continue
            # Zapytanie zwraca najpierw wydania prywatne, na końcu wzory bez wydań.
            # Wybór dostępnej miniatury nie zmienia informacji o źródłach wzoru.
            pattern = patterns.setdefault(number, dict(
                wydanie_id=row['wydanie_id'], awers_id=None, external_only=row['zrodlo_id'] not in (None, 1)
            ))
            scan = row['awers_id']
            if pattern['awers_id'] is None and scan is not None and (images / f'{scan}.jpg').is_file():
                pattern.update(wydanie_id=row['wydanie_id'], awers_id=scan)

    total = len(selected) if selected else max(patterns, default=0)
    # Pojedynczy omyłkowo wysoki numer nie powinien generować milionów komórek.
    page_size = 5000
    last_page = max(1, (total + page_size - 1) // page_size)
    page = min(last_page, max(1, request.args.get('page', 1, type=int)))
    offset = (page - 1) * page_size
    all_numbers = sorted(selected) if selected else range(1, total + 1)
    numbers = all_numbers[offset:offset + page_size]
    return render_template('completeness.html', publishers=publishers, publisher=publisher,
                           patterns=patterns, total=total, numbers=numbers,
                           page=page, last_page=last_page, user=get_user_data())


@app.route('/statystyka')
def statistics():
    db = get_db()
    counts = db.execute("""
        SELECT (SELECT COUNT(*) FROM wzory) AS patterns,
               (SELECT COUNT(*) FROM wydanie) AS editions,
               (SELECT COUNT(*) FROM wydawcy) AS publishers,
               (SELECT COUNT(DISTINCT wzor_id) FROM wydanie WHERE zrodlo_id != 1) AS external_patterns,
               (SELECT COUNT(*) FROM wydanie WHERE zrodlo_id != 1) AS external_editions
    """).fetchone()
    return render_template('statistics.html', counts=counts, located=map_data.located_pattern_count(db),
                           user=get_user_data())


def author_signature_column(conn):
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(autorzy)')}
    return 'aliases' if 'aliases' in columns else 'alias'


@app.route('/photographers')
def photographers():
    query = request.args.get('q', '').strip()
    conn = get_db()
    signature = author_signature_column(conn)
    rows = conn.execute(
        f'SELECT autorzy.autor_id, autor_nazwa, {signature} AS aliases, autor_lata, autor_url, '
        'COUNT(DISTINCT wydanie.wzor_id) AS pattern_count FROM autorzy '
        'LEFT JOIN wzory ON wzory.autor_id = autorzy.autor_id '
        'LEFT JOIN wydanie ON wydanie.wzor_id = wzory.wzor_id '
        'GROUP BY autorzy.autor_id '
        'ORDER BY autor_nazwa, autorzy.autor_id'
    ).fetchall()
    if query:
        rows = [row for row in rows if any(
            query.casefold() in (row[field] or '').casefold()
            for field in ('autor_nazwa', 'aliases')
        )]
    return render_template('photographers.html', authors=rows, query=query,
                           user=get_user_data())


@app.route('/photographers/new', defaults={'author_id': None})
@app.route('/photographers/<int:author_id>/edit')
def edit_photographer(author_id):
    user = get_user_data()
    if not user.get('is_admin'):
        abort(403)
    author = None
    if author_id is not None:
        conn = get_db()
        signature = author_signature_column(conn)
        author = conn.execute(
            f'SELECT autor_id, autor_nazwa, {signature} AS aliases, autor_lata, autor_url '
            'FROM autorzy WHERE autor_id = ?', (author_id,)
        ).fetchone()
        if author is None:
            abort(404)
    return render_template('photographer_edit.html', author=author, user=user)


@app.route('/api/photographers/<int:author_id>', methods=['DELETE'])
def delete_photographer(author_id):
    if not get_user_data().get('is_admin'):
        return jsonify(error='Usuwanie wymaga uprawnień administratora.'), 403
    try:
        conn = get_db()
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            if not conn.execute('SELECT 1 FROM autorzy WHERE autor_id = ?', (author_id,)).fetchone():
                return jsonify(error='Fotograf nie istnieje.'), 404
            if conn.execute('''
                SELECT 1 FROM wzory z JOIN wydanie w ON w.wzor_id = z.wzor_id
                WHERE z.autor_id = ? LIMIT 1
            ''', (author_id,)).fetchone():
                return jsonify(error='Nie można usunąć fotografa z przypisanymi pocztówkami.'), 409
            conn.execute('UPDATE wzory SET autor_id = NULL WHERE autor_id = ?', (author_id,))
            conn.execute('DELETE FROM autorzy WHERE autor_id = ?', (author_id,))
        return jsonify(success=True)
    except sqlite3.Error:
        app.logger.exception('Nie udało się usunąć fotografa %s', author_id)
        return jsonify(error='Nie udało się usunąć fotografa.'), 500


@app.route('/api/photographers', methods=['POST'], defaults={'author_id': None})
@app.route('/api/photographers/<int:author_id>', methods=['PUT'])
def update_photographer(author_id):
    if not get_user_data().get('is_admin'):
        return jsonify({'error': 'Edycja wymaga uprawnień administratora.'}), 403
    data = request.get_json(silent=True)
    limits = {'autor_nazwa': 200, 'aliases': 200, 'autor_lata': 100, 'autor_url': 2048}
    if not isinstance(data, dict):
        return jsonify({'error': 'Oczekiwano obiektu JSON z danymi fotografa.'}), 400
    if 'aliases' not in data and 'alias' in data:
        data['aliases'] = data['alias']
    creating = author_id is None
    values = {}
    for field, limit in limits.items():
        value = data.get(field, '' if creating else None)
        if not isinstance(value, str) or len(value.strip()) > limit:
            return jsonify({'error': f'Pole {field} musi być tekstem do {limit} znaków.'}), 400
        values[field] = value.strip()
    if not values['autor_nazwa']:
        return jsonify({'error': 'Podaj imię i nazwisko fotografa.'}), 400
    if values['autor_url'] and not valid_web_url(values['autor_url']):
        return jsonify({'error': 'Link do biogramu musi być poprawnym adresem HTTP lub HTTPS.'}), 400
    try:
        conn = get_db()
        signature = author_signature_column(conn)
        params = (values['autor_nazwa'], values['aliases'] or ('' if signature == 'aliases' else None),
                  values['autor_lata'] or None, values['autor_url'] or None)
        with conn:
            if creating:
                author_id = conn.execute(
                    f'INSERT INTO autorzy (autor_nazwa, {signature}, autor_lata, autor_url) VALUES (?, ?, ?, ?)',
                    params,
                ).lastrowid
            else:
                updated = conn.execute(
                    f'UPDATE autorzy SET autor_nazwa = ?, {signature} = ?, autor_lata = ?, autor_url = ? '
                    'WHERE autor_id = ?', (*params, author_id),
                )
                if updated.rowcount != 1:
                    return jsonify(error='Fotograf nie istnieje.'), 404
        return jsonify(success=True, autor_id=author_id), 201 if creating else 200
    except sqlite3.Error:
        app.logger.exception('Nie udało się zapisać fotografa %s', author_id)
        return jsonify({'error': 'Nie udało się zapisać danych fotografa.'}), 500


@app.route('/api/card/<int:wydanie_id>', methods=['PUT'])
def api_card_update(wydanie_id):
    """Aktualizacja wydania z osobną kontrolą uprawnień do jego wzoru."""
    user = get_user_data()
    if not user.get('can_import'):
        return jsonify({'error': 'Edycja wymaga uprawnień administratora.'}), 403

    data = request.get_json(silent=True)
    text_fields = ('wydanie_numer', 'wzor_opis', 'wydanie_tag')
    reference_fields = (
        ('miasto_id', 'miasta'),
        ('autor_id', 'autorzy'),
        ('wydawca_id', 'wydawcy'),
    )
    if not isinstance(data, dict):
        return jsonify({'error': 'Oczekiwano obiektu JSON z danymi edycji.'}), 400
    if 'zrodlo_id' in data:
        reference_fields += (('zrodlo_id', 'zrodla'),)
    if 'cenzura_id' in data:
        reference_fields += (('cenzura_id', 'cenzura'),)

    try:
        for field in text_fields:
            if not isinstance(data.get(field), str):
                raise ValueError(f'Pole {field} jest wymagane i musi być tekstem.')
        for field in ('wydanie_cenzura', 'wzor_numer', 'wydanie_podsumowanie'):
            if field in data and not isinstance(data[field], str):
                raise ValueError(f'Pole {field} musi być tekstem.')
        year = read_integer(data, 'wydanie_rok', 0, 0)
        edition_values = {field: data[field] for field in ('wydanie_numer', 'wydanie_tag')}
        edition_values['wydanie_rok'] = year
        if 'wydanie_podsumowanie' in data:
            edition_values['wydanie_podsumowanie'] = data['wydanie_podsumowanie'].strip() or None
        if 'wydanie_markdown' in data:
            edition_values['wydanie_markdown'] = validate_markdown(data['wydanie_markdown']) or None
        if 'wydanie_naklad' in data:
            edition_values['wydanie_naklad'] = read_integer(data, 'wydanie_naklad', 0, None)
        if 'wydanie_cenzura' in data:
            edition_values['wydanie_cenzura'] = data['wydanie_cenzura']
        references = {
            field: read_integer(data, field, 0, None)
            for field, _ in reference_fields if field != 'wydawca_id'
        }
        if 'zrodlo_id' in references and not references['zrodlo_id']:
            raise ValueError('Wybierz źródło.')
        publisher = data.get('wydawca_id')
        if type(publisher) not in (str, int) or not str(publisher).strip():
            raise ValueError('Wybierz serię.')
        references['wydawca_id'] = str(publisher).strip()
    except KeyError as error:
        return jsonify({'error': f'Brak wymaganego pola {error.args[0]}.'}), 400
    except ValueError as error:
        return jsonify({'error': str(error)}), 400

    conn = None
    try:
        conn = get_db()
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute(
            'SELECT wzor_id, zrodlo_id, added_by FROM wydanie WHERE wydanie_id = ?', (wydanie_id,)
        ).fetchone()
        if row is None:
            return jsonify({'error': 'Nie znaleziono karty.'}), 404
        user = account_access(conn, user['sub'], admins)
        if not can_edit(user, row):
            return jsonify(error='Nie masz uprawnień do edycji tego wydania.'), 403
        if not user['is_admin'] and references.get('zrodlo_id', row['zrodlo_id']) != row['zrodlo_id']:
            return jsonify(error='Tylko główny administrator może zmienić źródło wydania.'), 403

        for field, table in reference_fields:
            value = references[field]
            if value is not None and conn.execute(
                f'SELECT 1 FROM {table} WHERE {field} = ?', (value,)
            ).fetchone() is None:
                if field == 'wydawca_id':
                    return jsonify(error='Nie znaleziono wybranej serii.'), 400
                return jsonify({'error': f'Nie znaleziono wpisu dla pola {field}.'}), 400

        for field in ('cenzura_id', 'zrodlo_id'):
            if field in references:
                edition_values[field] = references.pop(field)
        if 'wydanie_markdown' in edition_values or 'wydanie_podsumowanie' in edition_values:
            ensure_description_columns(conn)
        edition_assignments = ', '.join(f'{column} = ?' for column in edition_values)
        conn.execute(f'UPDATE wydanie SET {edition_assignments} WHERE wydanie_id = ?',
                     (*edition_values.values(), wydanie_id))

        pattern_values = {**references, 'wzor_opis': data['wzor_opis']}
        if 'wzor_numer' in data:
            pattern_values['wzor_numer'] = data['wzor_numer']
        if can_edit_pattern(conn, user, row):
            pattern_assignments = ', '.join(f'{column} = ?' for column in pattern_values)
            pattern_update = conn.execute(
                f'UPDATE wzory SET {pattern_assignments} WHERE wzor_id = ?',
                (*pattern_values.values(), row['wzor_id']),
            )
            if pattern_update.rowcount != 1:
                return jsonify({'error': 'Nie znaleziono spójnego wzoru dla wydania.'}), 409
        else:
            # Formularz przesyła też pola tylko do odczytu. Nigdy nie zapisuj ich do wspólnego wzoru.
            pattern = conn.execute('SELECT * FROM wzory WHERE wzor_id = ?', (row['wzor_id'],)).fetchone()
            if not pattern or any(str(pattern[key] if pattern[key] is not None else '') !=
                                  str(value if value is not None else '') for key, value in pattern_values.items()):
                return jsonify(error='Wzór jest wspólny z innymi wydaniami. Odśwież dane.'), 403
        conn.commit()
        return jsonify({'success': True})
    except sqlite3.Error:
        app.logger.exception('Nie udało się zapisać wydania %s', wydanie_id)
        return jsonify({'error': 'Nie udało się zapisać pocztówki.'}), 500
    finally:
        if conn is not None and conn.in_transaction:
            conn.rollback()


def read_markdown(file):
    if file is None:
        return None
    raw = file.read(MARKDOWN_LIMIT + 1)
    if len(raw) > MARKDOWN_LIMIT:
        raise ValueError(f'Plik {file.filename} przekracza 1 MiB.')
    try:
        text = validate_markdown(raw.decode('utf-8-sig'))
        return text if text.strip() else None
    except UnicodeDecodeError:
        raise ValueError(f'Zapisz plik {file.filename} w kodowaniu UTF-8.') from None


def import_reference(rows, field, value, label):
    identifiers = [row[0] for row in rows
                   if (row[field] or '').strip().casefold() == value.strip().casefold()]
    if len(identifiers) != 1:
        raise ValueError(f'Oczekiwano jednego wpisu dla {label}: {value}.')
    return identifiers[0]


def town_import_key(name):
    return re.sub(r'[\s_-]+', ' ', name.casefold()).strip()


def town_import_index(towns):
    # Nazwa główna zachowuje pierwszeństwo przy dokładnym dopasowaniu.
    exact, variants = {}, {}
    for town in towns:
        town_id = town['miasto_id']
        name = (town['miasto_nazwa'] or '').strip()
        aliases = town['aliases'] if 'aliases' in town.keys() else None
        if name:
            exact.setdefault(name.casefold(), set()).add(town_id)
        for variant in [name, *(aliases or '').split(',')]:
            key = town_import_key(variant)
            if key:
                variants.setdefault(key, set()).add(town_id)
    return exact, variants


def import_town(index, value):
    exact, variants = index
    matches = exact.get(value.strip().casefold()) or variants.get(town_import_key(value))
    if not matches:
        raise ValueError(f'Nie znaleziono miejscowości „{value}”. Sprawdź nazwę lub alias po +.')
    if len(matches) > 1:
        raise ValueError(f'Nazwa „{value}” pasuje do kilku miejscowości. Podaj nazwę główną po +.')
    return next(iter(matches))


def token_db():
    db = get_db()
    db.execute("""
        CREATE TABLE IF NOT EXISTS import_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            digest BLOB NOT NULL UNIQUE,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires TEXT NOT NULL DEFAULT (datetime('now', '+90 days'))
        )
    """)
    return db


@app.route('/tokens', methods=['GET', 'POST'])
def import_tokens():
    user = get_user_data()
    if not user.get('can_import'):
        abort(403)
    owner = user['sub']
    db = token_db()
    if request.method == 'POST':
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or request.headers.get('X-Token-Action') != 'manage':
            abort(400)
        with db:
            if 'revoke' in data:
                if type(data['revoke']) is not int:
                    abort(400)
                if not db.execute('DELETE FROM import_tokens WHERE id = ? AND owner = ?',
                                  (data['revoke'], owner)).rowcount:
                    abort(404)
                return '', 204
            name = data.get('name')
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
                return jsonify(error='Podaj nazwę o długości od 1 do 80 znaków.'), 400
            token = 'poc_' + secrets.token_urlsafe(32)
            db.execute('INSERT INTO import_tokens (owner, name, digest) VALUES (?, ?, ?)',
                       (owner, name.strip(), sha256(token.encode()).digest()))
        return jsonify(token=token), 201, {'Cache-Control': 'no-store'}
    tokens = db.execute("""
        SELECT id, name, created, expires FROM import_tokens
        WHERE owner = ? AND expires > CURRENT_TIMESTAMP ORDER BY id DESC
    """, (owner,)).fetchall()
    return render_template('tokens.html', user=user, tokens=tokens), 200, {'Cache-Control': 'no-store'}


def import_token_owner(header):
    match = re.fullmatch(r'(?i:Bearer) +(poc_[A-Za-z0-9_-]{43})', header)
    if not match:
        return None
    row = token_db().execute(
        'SELECT owner FROM import_tokens WHERE digest = ? AND expires > CURRENT_TIMESTAMP',
        (sha256(match[1].encode()).digest(),)
    ).fetchone()
    return row['owner'] if row else None


def find_duplicate_edition(conn, metadata):
    # Pełne oznaczenie cenzury może zawierać więcej członów niż numer słownikowy.
    return conn.execute(f"""
        SELECT wydanie_id FROM wydanie
        WHERE ({EDITION_KEY_SQL}) IS (
            :zrodlo_id, :wydanie_numer, :wydanie_naklad, :wydanie_cenzura, :wydanie_zamowienie, CAST(:wydanie_rok AS TEXT)
        )
        ORDER BY wydanie_id LIMIT 1
    """, metadata).fetchone()


class ImportForbidden(Exception):
    pass


@app.route('/api/cards/import', methods=['POST'])
def import_cards():
    by_token = 'Authorization' in request.headers
    if by_token:
        owner = import_token_owner(request.headers['Authorization'])
        if not owner or not account_access(get_db(), owner, admins)['can_import']:
            return jsonify(error='Nieprawidłowy lub wygasły token importu.'), 401, {
                'WWW-Authenticate': 'Bearer realm="import"'
            }
    else:
        user = get_user_data()
        if not user.get('can_import'):
            return jsonify({'error': 'Import wymaga uprawnień administratora.'}), 403
        owner = user['sub']

    try:
        pairs = pair_scans(request.files.getlist('files'), lambda file: file.filename, SQLITE_MAX_INTEGER)
        conn = get_db()
        image_folder = Path(IMAGE_FOLDER)
        image_folder.mkdir(parents=True, exist_ok=True)
        saved = []
        editions = []
        warnings = []
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            # Uprawnienia i właściciel tokenu mogą się zmienić podczas przesyłania plików.
            if by_token and import_token_owner(request.headers['Authorization']) != owner:
                return jsonify(error='Token importu stracił ważność.'), 401
            access = account_access(conn, owner, admins)
            managed = access['managed_sources']
            if not access['can_import']:
                return jsonify(error='Brak uprawnień do importu.'), 403
            if access['user_id'] is None:
                # Token głównego administratora utworzony przed migracją.
                register_user(conn, {'sub': owner})
                access = account_access(conn, owner, admins)
            default_source = 1 if access['is_admin'] else next(iter(managed))
            if 'zrodlo_id' in request.form:
                default_source = read_integer(request.form, 'zrodlo_id', 1, None)
                if not conn.execute('SELECT 1 FROM zrodla WHERE zrodlo_id = ?', (default_source,)).fetchone():
                    raise ValueError('Wybierz istniejące źródło.')
                if not access['is_admin'] and default_source not in managed:
                    return jsonify(error='Brak uprawnień do wybranego źródła.'), 403
            try:
                existing_max = conn.execute(
                    'SELECT max(coalesce(max(awers_id), 0), coalesce(max(rewers_id), 0)) FROM wydanie'
                ).fetchone()[0]
                disk_max = max((int(path.stem) for path in image_folder.iterdir()
                                if re.fullmatch(r'[0-9]+\.jpg', path.name, re.IGNORECASE)), default=0)
                next_id = max(existing_max, disk_max) + 1
                alias = author_signature_column(conn)
                authors = conn.execute(f'SELECT autor_id, {alias} FROM autorzy').fetchall()
                towns = conn.execute('SELECT * FROM miasta').fetchall()
                town_index = town_import_index(towns)
                censorship = conn.execute('SELECT cenzura_id, cenzura_numer FROM cenzura').fetchall()

                sources = {
                    source_code(name).casefold(): source_id
                    for source_id, name in conn.execute('SELECT zrodlo_id, zrodla_nazwa FROM zrodla')
                }
                ensure_description_columns(conn)
                for pair in pairs:
                    front, reverse, metadata = pair.front, pair.reverse, pair.metadata
                    metadata['zrodlo_id'] = default_source
                    if metadata['zrodlo'] is not None:
                        code = metadata['zrodlo']
                        source_id = sources.get(source_code(code).casefold())
                        if source_id is None:
                            raise ValueError(f'Nieznany kod &{code}. Sprawdź kod na stronie „Źródła”.')
                        if not access['is_admin'] and source_id not in managed:
                            raise ImportForbidden('Brak uprawnień do źródła z nazwy rewersu.')
                        metadata['zrodlo_id'] = source_id
                    # Korespondencja wyróżnia egzemplarz nawet przy identycznych danych wydania.
                    description = read_markdown(pair.markdown)
                    existing = None if description else find_duplicate_edition(conn, metadata)
                    if existing is not None:
                        warnings.append({
                            'code': 'duplicate',
                            'wydanie_id': existing['wydanie_id'],
                            'wydanie_numer': metadata['wydanie_numer'],
                            'awers': front.filename,
                            'rewers': reverse.filename,
                        })
                        continue
                    if next_id + 1 > SQLITE_MAX_INTEGER:
                        raise ValueError('Brak wolnych numerów skanów.')
                    tags = metadata['wydanie_tag']
                    if description:
                        tags = [tag for tag in tags if tag.casefold() != 'text'] + ['text']
                    print_run = metadata['wydanie_naklad']
                    publisher = metadata['wydawca_id']
                    if conn.execute('SELECT 1 FROM wydawcy WHERE wydawca_id = ?', (publisher,)).fetchone() is None:
                        raise ValueError(f'Nie znaleziono serii o ID do importu „{publisher}”.')
                    if metadata['autor'] is not None:
                        author = import_reference(authors, alias, metadata['autor'], 'podpisu fotografa')
                    else:
                        author = None
                    if metadata['cenzura_numer'] is not None:
                        censor = import_reference(censorship, 'cenzura_numer', metadata['cenzura_numer'], 'znaku cenzury')
                    else:
                        censor = None
                    if metadata['miasto'] is None:
                        defaults = [row['miasto_id'] for row in towns
                                    if 'default' in row.keys() and row['default'] in (True, '1', 'true')]
                        if len(defaults) != 1:
                            raise ValueError('Ustaw dokładnie jedną domyślną miejscowość lub podaj ją po +.')
                        town = defaults[0]
                    else:
                        town = import_town(town_index, metadata['miasto'])

                    number = int(metadata['wzor_numer'])
                    pattern = conn.execute(
                        'SELECT wzor_id FROM wzory WHERE wydawca_id = ? AND wzor_numer = ? '
                        'ORDER BY wzor_id LIMIT 1', (publisher, number),
                    ).fetchone()
                    pattern_id = pattern['wzor_id'] if pattern else conn.execute(
                        'INSERT INTO wzory (wydawca_id, wzor_numer, autor_id, miasto_id, wzor_opis) '
                        'VALUES (?, ?, ?, ?, ?)', (publisher, number, author, town, pair.description),
                    ).lastrowid
                    edition = conn.execute(
                        'INSERT INTO wydanie (wzor_id, cenzura_id, wydanie_naklad, awers_id, rewers_id, '
                        'wydanie_numer, wydanie_rok, wydanie_cenzura, wydanie_zamowienie, wydanie_tag, '
                        'wydanie_markdown, zrodlo_id, added_by, added_at) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)',
                        (pattern_id, censor, print_run, next_id, next_id + 1, metadata['wydanie_numer'],
                         metadata['wydanie_rok'], metadata['wydanie_cenzura'], metadata['wydanie_zamowienie'],
                         ",".join(tags), description, metadata['zrodlo_id'], access['user_id']),
                    )
                    editions.append(edition.lastrowid)
                    for file in (front, reverse):
                        path = image_folder / f'{next_id}.jpg'
                        with NamedTemporaryFile(dir=image_folder) as temp:
                            file.save(temp)
                            temp.flush()
                            os.link(temp.name, path)
                            saved.append(path)
                        next_id += 1
                conn.commit()
            except BaseException:
                for path in saved:
                    path.unlink(missing_ok=True)
                raise
        return jsonify(wydania=editions, warnings=warnings), 201 if editions else 200
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except ImportForbidden as error:
        return jsonify(error=str(error)), 403
    except (sqlite3.Error, OSError):
        app.logger.exception('Nie udało się zaimportować pocztówek')
        return jsonify({'error': 'Nie udało się zapisać importu.'}), 500


@app.route('/mapa')
def pattern_map():
    user = get_user_data()
    if request.args.get('tryb') == 'oznaczanie' and not user.get('can_import'):
        abort(403)
    return render_template('map.html', user=user)


@app.errorhandler(map_data.SpatialiteUnavailable)
def missing_spatialite(error):
    app.logger.error('Brak modułu SpatiaLite', exc_info=True)
    return jsonify(error='Mapa wymaga instalacji modułu mod_spatialite na serwerze.'), 503


def editable_pattern(db, user, pattern_id):
    card = db.execute('SELECT wzor_id, zrodlo_id, added_by FROM wydanie WHERE wzor_id = ? LIMIT 1',
                      (pattern_id,)).fetchone()
    if card is None:
        abort(404)
    return can_edit_pattern(db, user, card)


@app.get('/api/mapa')
def map_patterns():
    queue = request.args.get('bez_lokalizacji') == '1'
    queue_user = get_user_data() if queue else None
    if queue and not queue_user.get('can_import'):
        abort(403)
    db = get_db()
    map_data.open_map(db)
    try:
        pattern_id = read_integer(request.args, 'wzor_id', 1, None) if 'wzor_id' in request.args else None
        if queue and pattern_id is not None:
            raise ValueError('Wybierz listę braków lub pojedynczy wzór.')
        offset = read_integer(request.args, 'offset', 0, 0) if queue and 'offset' in request.args else 0
        editable = pattern_id is not None and editable_pattern(db, get_user_data(), pattern_id)
        rows = map_data.map_rows(db, pattern_id, None if pattern_id else request.args,
                                 queue_user=queue_user, offset=offset)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    patterns = {}
    for row in rows:
        key = row['wzor_id']
        if key not in patterns:
            patterns[key] = {field: row[field] for field in (
                'wzor_id', 'wzor_numer', 'wzor_opis', 'wydawca_key', 'wydawca_nazwa', 'autor_nazwa',
                'miasto_nazwa', 'wydanie_id', 'awers_id', 'rok_od', 'rok_do')}
            patterns[key]['locations'] = []
        if row['id'] is not None:
            patterns[key]['locations'].append({field: row[field] for field in (
                'id', 'lat', 'lon', 'opis', 'azymut', 'kat', 'zasieg')})
    result = dict(patterns=list(patterns.values()), can_edit=editable)
    if queue:
        result.update(total=rows[0]['total'] if rows else 0, limit=map_data.QUEUE_LIMIT)
    if pattern_id and rows and rows[0]['id'] is None:
        result['center'] = map_data.initial_center(db, rows[0]['miasto_id'])
    return jsonify(result), 200, {'Cache-Control': 'no-store'}


@app.put('/api/wzory/<int:pattern_id>/lokalizacje')
def update_locations(pattern_id):
    user = get_user_data()
    if not user.get('can_import'):
        return jsonify(error='Brak uprawnień do edycji wzoru.'), 403
    if pattern_id > SQLITE_MAX_INTEGER:
        abort(404)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('original_ids'), list):
        return jsonify(error='Brak listy pierwotnych lokalizacji.'), 400
    try:
        locations = map_data.validate_locations(data.get('locations'))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    db = get_db()
    map_data.open_map(db)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not editable_pattern(db, account_access(db, user['sub'], admins), pattern_id):
            return jsonify(error='Nie masz uprawnień do edycji wszystkich wydań wzoru.'), 403
        # Każdy zapis zastępuje cały zestaw. Identyfikatory AUTOINCREMENT wykrywają nieaktualny formularz.
        ids = [row[0] for row in db.execute(
            'SELECT id FROM wzor_geometria WHERE wzor_id = ? ORDER BY id', (pattern_id,))]
        if ids != data['original_ids']:
            return jsonify(error='Lokalizacje zmieniły się podczas edycji. Odśwież stronę.'), 409
        map_data.replace_locations(db, pattern_id, locations)
    return jsonify(success=True)


# --- Widoki HTML ---


@app.route('/transkrybcja')
def transcriptions():
    return render_template('index.html', user=get_user_data(), transcriptions=True)


@app.route('/wzory')
def patterns():
    return render_template('index.html', user=get_user_data(), patterns=True)


@app.route('/')
def index():
    return render_template('index.html', user=get_user_data(), tags=AVAILABLE_TAGS)


@app.route('/view/<int:card_id>')
def view_card(card_id):
    # ID jest w URL, frontend wyciągnie je z window.location lub przekażemy je jako prostą zmienną JS
    return render_template('detail.html', card_id=card_id, user=get_user_data())


if __name__ == '__main__':
    if not os.path.exists(IMAGE_FOLDER):
        os.makedirs(IMAGE_FOLDER)
    app.logger.info("Pocztowki aplication starting")
    # app.run(host="0.0.0.0", port=env.get("PORT", 3000), debug=True)
    serve(app, host="0.0.0.0", port=5000)
