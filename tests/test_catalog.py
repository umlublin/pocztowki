import io
import os
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

import local_import
import server
from demo_data import create_demo_data
from migrate_authors import migrate
from migrate_sources import ensure_sources


class CatalogTest(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        root = Path(cleanup.enter_context(TemporaryDirectory())) / 'demo'
        create_demo_data(root)
        self.database = root / 'instance' / 'pocztowki.db'
        self.images = root / 'images'
        self.thumbs = self.images / 'thumbnails'
        cleanup.enter_context(patch.multiple(
            server, DATABASE=self.database, IMAGE_FOLDER=self.images,
            THUMB_FOLDER=self.thumbs, admins={'demo-admin'},
        ))
        cleanup.enter_context(patch.dict(server.app.config, TESTING=True, SECRET_KEY='test-only'))
        self.client = server.app.test_client()
        self.edit = {
            'wydanie_numer': 'Nowy numer', 'wzor_opis': 'Nowy opis', 'wydanie_tag': 'kolor',
            'wydanie_rok': '1970', 'miasto_id': '2', 'autor_id': '2', 'wydawca_id': '1',
        }

    def test_patterns_show_edition_tags_without_edition_filters(self):
        patterns = self.client.get('/wzory').get_data(as_text=True)
        cards = self.client.get('/').get_data(as_text=True)
        for field in ('tag', 'rok', 'cenzura_id'):
            self.assertNotIn(f'name="{field}"', patterns)
            self.assertIn(f'name="{field}"', cards)
        first = self.client.get('/api/search?group=wzor').get_json()[0]
        self.assertEqual(first['wydania'][0]['wydanie_tag'], 'panorama')

    def test_patterns_default_to_number_and_exclude_year_sort(self):
        options = self.client.get('/api/filters?group=wzor').get_json()['sort']
        self.assertEqual(options[0]['field_id'], 'wzor_numer')
        self.assertNotIn('wydanie_rok', [option['field_id'] for option in options])
        self.assertEqual(self.client.get('/api/filters').get_json()['sort'][0]['field_id'], 'wydanie_rok')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wydanie SET wydanie_rok = 1950 WHERE wzor_id = 2')
            db.execute('UPDATE wzory SET wzor_numer = 2 WHERE wzor_id = 1')
        for suffix in ('', '&sort=wydanie_rok', '&sort=', '&sort=nieznany'):
            rows = self.client.get('/api/search?group=wzor' + suffix).get_json()
            self.assertEqual([row['wzor_numer'] for row in rows], [2, 13])
        cities = self.client.get('/api/search?group=wzor&sort=miasto_nazwa').get_json()
        self.assertEqual([row['wzor_numer'] for row in cities], [13, 2])
        self.assertEqual(self.client.get('/api/search').get_json()[0]['wydanie_rok'], 1950)

    def test_patterns_group_before_pagination_and_keep_duplicate_edition_numbers(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydanie SET wydanie_numer = 'I', wydanie_rok = 1960 WHERE wydanie_id <= 2")
            db.execute("UPDATE wzory SET wzor_numer = 1")
        self.assertIn('Wydania', self.client.get('/wzory').get_data(as_text=True))
        first, second = self.client.get('/api/search?group=wzor').get_json()
        self.assertEqual((first['liczba_wydan'], len(first['wydania']), first['awers_id']), (10, 5, 1))
        self.assertEqual([e['wydanie_numer'] for e in first['wydania'][:2]], ['I', 'I'])
        self.assertEqual(len(second['wydania']), 2)
        self.assertEqual(self.client.get('/api/search?group=wzor&offset=1').get_json(), [second])
        self.assertEqual(self.client.get('/api/search?group=wzor&rok=1960').get_json(), [first])
        cards = self.client.get('/api/search?wzor_id=2').get_json()
        self.assertEqual([card['wydanie_id'] for card in cards], [11, 12])

    def login(self, user_id):
        with self.client.session_transaction() as session:
            session['user'] = {'userinfo': {'sub': user_id, 'nickname': 'Jan & Ola'}}

    def post_scans(self, *names):
        return self.client.post('/api/cards/import', data={
            'files': [(io.BytesIO((self.images / '1.jpg').read_bytes()), name) for name in names],
        })

    def test_patterns_mark_duplicates_across_filters_and_beyond_five_only_when_logged_in(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""UPDATE wydanie SET wydanie_numer='1-1', wydanie_cenzura='A-43-X'
                          WHERE wydanie_id IN (1, 10, 11)""")
            db.execute("""UPDATE wydanie SET wydanie_naklad=0, wydanie_zamowienie='', wydanie_tag='kolor'
                          WHERE wydanie_id=10""")
        url = '/api/search?group=wzor&autor_id=1'
        public = self.client.get(url).get_json()[0]
        self.assertEqual(len(public['wydania']), 5)
        self.assertNotIn('duplicate_id', public['wydania'][0])
        self.assertNotIn('duplicateTile', self.client.get('/wzory').get_data(as_text=True))
        self.login('other')
        pattern = self.client.get(url).get_json()[0]
        self.assertEqual(pattern['liczba_wydan'], 10)
        matches = [e for e in pattern['wydania'] if 'duplicate_id' in e]
        self.assertEqual([e['wydanie_id'] for e in matches], [1, 10])
        self.assertEqual(matches[0]['wydanie_cenzura'], 'A-43-X')
        other = self.client.get('/api/search?group=wzor&miasto_id=2').get_json()[0]
        self.assertEqual(other['wydania'][0]['duplicate_id'], 1)
        html = self.client.get('/wzory').get_data(as_text=True)
        self.assertIn('duplicateTile', html)
        self.assertNotIn('Usuń duplikat', html)

    def test_delete_duplicate_requires_admin_and_preserves_peer_pattern_and_scans(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydanie SET wydanie_numer='D1' WHERE wydanie_id=2")
        path = '/api/card/1/duplicate'
        self.assertEqual(self.client.delete(path, json={'keep_id': 2}).status_code, 403)
        self.login('other')
        self.assertEqual(self.client.delete(path, json={'keep_id': 2}).status_code, 403)
        self.login('demo-admin')
        self.assertIn('Usuń duplikat', self.client.get('/wzory').get_data(as_text=True))
        for invalid in [None, 1, '2', True, 2**63]:
            self.assertEqual(self.client.delete(path, json={'keep_id': invalid}).status_code, 400)
        for peer in [3, 500]:
            self.assertEqual(self.client.delete(path, json={'keep_id': peer}).status_code, 409)
        image = (self.images / '1.jpg').read_bytes()
        self.assertEqual(self.client.delete(path, json={'keep_id': 2}).status_code, 200)
        self.assertEqual(self.client.delete('/api/card/2/duplicate', json={'keep_id': 1}).status_code, 409)
        self.assertEqual(self.client.get('/api/card/1').status_code, 404)
        self.assertEqual(self.client.get('/api/card/2').get_json()['wzor_id'], 1)
        self.assertEqual((self.images / '1.jpg').read_bytes(), image)
        pattern = self.client.get('/api/search?group=wzor&wzor_id=1').get_json()[0]
        self.assertEqual(pattern['liczba_wydan'], 9)
        self.assertNotIn('duplicate_id', pattern['wydania'][0])

    def test_duplicate_check_revalidates_all_five_fields_after_edit(self):
        self.login('demo-admin')
        original = dict(wydanie_numer='1-2', wydanie_naklad=500, wydanie_cenzura='A-43-X',
                        wydanie_zamowienie='Z1', wydanie_rok=1971)
        changed = dict(wydanie_numer='1-2-I', wydanie_naklad=501, wydanie_cenzura='A-43-Y',
                       wydanie_zamowienie='Z2', wydanie_rok=1972)
        url = '/api/search?group=wzor&wzor_id=1'
        for field, value in changed.items():
            with self.subTest(field=field):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("""UPDATE wydanie SET wydanie_numer=:wydanie_numer, wydanie_naklad=:wydanie_naklad,
                                  wydanie_cenzura=:wydanie_cenzura, wydanie_zamowienie=:wydanie_zamowienie,
                                  wydanie_rok=:wydanie_rok, cenzura_id=1 WHERE wydanie_id IN (1, 2)""", original)
                result = self.client.get(url).get_json()[0]
                self.assertEqual([e['duplicate_id'] for e in result['wydania'] if 'duplicate_id' in e], [2, 1])
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(f'UPDATE wydanie SET {field} = ? WHERE wydanie_id = 1', (value,))
                self.assertEqual(self.client.delete('/api/card/2/duplicate', json={'keep_id': 1}).status_code, 409)
                self.assertNotIn('duplicate_id', self.client.get(url).get_data(as_text=True))

    def test_crop_scan(self):
        path = '/api/card/1/scan/1/crop'
        data = dict(width=240, height=144, left=20, top=10, right=180, bottom=90)
        scan = self.images / '1.jpg'
        original = scan.read_bytes()
        reverse = (self.images / '2.jpg').read_bytes()
        self.assertEqual(self.client.post(path, json=data).status_code, 403)
        self.login('demo-admin')
        self.assertEqual(self.client.post('/api/card/2/scan/1/crop', json=data).status_code, 404)
        for value in [-1, 180, 181, True, 1.5]:
            self.assertEqual(self.client.post(path, json={**data, 'left': value}).status_code, 400)
        self.client.get('/images/1_mini.jpg').close()
        self.assertEqual(self.client.post(path, json=data).status_code, 200)
        with Image.open(scan) as result:
            self.assertEqual(result.size, (160, 80))
        thumb = self.client.get('/images/1_mini.jpg')
        with Image.open(io.BytesIO(thumb.data)) as result:
            self.assertEqual(result.size, (120, 60))
        thumb.close()
        self.assertEqual(self.client.post(path, json=data).status_code, 409)
        first = scan.read_bytes()
        data.update(width=160, height=80, right=140, bottom=70)
        self.assertEqual(self.client.post(path, json=data).status_code, 200)
        backups = [p.read_bytes() for p in (self.images / 'backups').glob('1_*.jpg')]
        self.assertCountEqual(backups, [original, first])
        self.assertEqual((self.images / '2.jpg').read_bytes(), reverse)

    def test_crop_backup_failure(self):
        self.login('demo-admin')
        scan = self.images / '2.jpg'
        original = scan.read_bytes()
        data = dict(width=240, height=144, left=0, top=0, right=150, bottom=100)
        with patch('server.os.link', side_effect=OSError), self.assertLogs(server.app.logger):
            self.assertEqual(self.client.post('/api/card/1/scan/2/crop', json=data).status_code, 500)
        self.assertEqual(scan.read_bytes(), original)
        self.assertFalse(list(self.images.glob('tmp*')))

    def test_censorship_by_year(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany('INSERT INTO cenzura VALUES (?, ?, ?, ?)', [
                (2, 'Z-17', '1959', '1960'), (3, 'a-21', '1959', '1961'),
                (4, 'B-10', '1962', None),
            ])
            db.execute('UPDATE wydanie SET cenzura_id = 2 WHERE wydanie_id <= 3')
        self.login('demo-admin')
        page = self.client.get('/cenzura').get_data(as_text=True)
        self.assertIn('href="/cenzura?view=number">wg. numeru</a>', page)
        self.assertNotIn('Edytuj', page)
        self.assertNotIn('/cenzura/new', page)
        self.assertNotIn('/delete', page)
        self.assertNotIn('1961', page)
        self.assertEqual(page.count('scope="row">1959'), 1)
        self.assertEqual(page.count('Z-17</a>'), 1)
        self.assertIn('href="/?cenzura_id=2">Z-17</a> (3)', page)
        labels = ['1959', 'a-21</a> (0)', 'Z-17</a>', '1960', 'D1</a>', '1962', 'B-10</a>']
        positions = [page.index(label) for label in labels]
        self.assertEqual(positions, sorted(positions))
        numeric = self.client.get('/cenzura?view=number&q=z-17').get_data(as_text=True)
        self.assertIn('href="/cenzura?q=z-17">wg. roku</a>', numeric)
        self.assertIn('name="view" value="number"', numeric)
        self.assertIn('/cenzura/2/edit', numeric)
        self.assertNotIn('D1</a>', numeric)

    def test_censorship_zero_filter(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wydanie SET cenzura_id = 1 WHERE wydanie_id <= 9')
        url = '/api/search?cenzura_id=0'
        self.assertEqual([r['wydanie_id'] for r in self.client.get(url).get_json()], [10, 11, 12])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO cenzura VALUES (0, '--brak--', '1960', NULL)")
            db.execute('UPDATE wydanie SET cenzura_id = 0 WHERE wydanie_id IN (10, 11)')
        self.assertEqual([r['wydanie_id'] for r in self.client.get(url).get_json()], [10, 11])
        self.assertEqual([r['wydanie_id'] for r in self.client.get(url + '&miasto_id=2').get_json()], [11])
        self.assertEqual(len(self.client.get('/api/search?cenzura_id=').get_json()), 10)
        for path in ('/cenzura', '/cenzura?view=number'):
            self.assertIn('href="/?cenzura_id=0">--brak--</a> (2)', self.client.get(path).get_data(as_text=True))

    def test_censorship_catalog(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO cenzura VALUES (2, 'A-43', '1961', '1968')")
            db.execute('UPDATE wydanie SET cenzura_id = 2 WHERE wydanie_id <= 2')
        html = self.client.get('/cenzura?view=number').get_data(as_text=True)
        self.assertIn('href="/?cenzura_id=2">A-43</a> (2)', html)
        self.assertIn('D1</a> (0)', html)
        self.assertIn('<td>1968</td>', html)
        self.assertNotIn('Edytuj', html)
        self.assertEqual(len(self.client.get('/api/search?cenzura_id=2').get_json()), 2)
        filtered = self.client.get('/cenzura?q=a-4').get_data(as_text=True)
        self.assertIn('A-43', filtered)
        self.assertNotIn('D1</a>', filtered)

    def test_censorship_create_and_delete(self):
        new = '/cenzura/new'
        delete = '/cenzura/2/delete'
        data = dict(cenzura_numer='A-43', year_from='1960', year_to='1968')
        self.assertNotIn(new, self.client.get('/cenzura?view=number').get_data(as_text=True))
        self.assertEqual(self.client.post(new, data=data).status_code, 403)
        self.assertEqual(self.client.post('/cenzura/1/delete').status_code, 403)
        self.login('demo-admin')
        self.assertIn(new, self.client.get('/cenzura?view=number').get_data(as_text=True))
        self.assertEqual(self.client.get(new).status_code, 200)
        with self.client.session_transaction() as session:
            data['token'] = session['censorship_token']
        self.assertEqual(self.client.post(new, data={**data, 'year_to': '1959'}).status_code, 400)
        html = self.client.post(new, data=data, follow_redirects=True).get_data(as_text=True)
        self.assertIn('A-43</a> (0)', html)
        self.assertIn(delete, html)
        self.assertEqual(self.client.post(delete).status_code, 403)
        result = self.client.post(delete, data={'token': data['token']}, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('A-43', result.get_data(as_text=True))

    def test_censorship_delete_after_card_added(self):
        self.login('demo-admin')
        delete = '/cenzura/1/delete'
        self.assertIn(delete, self.client.get('/cenzura?view=number').get_data(as_text=True))
        with self.client.session_transaction() as session:
            token = session['censorship_token']
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wydanie SET cenzura_id = 1 WHERE wydanie_id = 1')
        response = self.client.post(delete, data={'token': token})
        self.assertEqual(response.status_code, 409)
        html = response.get_data(as_text=True)
        self.assertIn('D1</a> (1)', html)
        self.assertNotIn(delete, html)

    def test_censorship_edit(self):
        path = '/cenzura/1/edit'
        data = dict(cenzura_numer='X-1', year_from='1970', year_to='')
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.post(path, data=data).status_code, 403)
        self.login('demo-admin')
        self.assertIn(path, self.client.get('/cenzura?view=number').get_data(as_text=True))
        self.assertEqual(self.client.get(path).status_code, 200)
        for invalid in [dict(year_to='1969'), dict(year_from='abc'), dict(cenzura_numer=' ')]:
            self.assertEqual(self.client.post(path, data={**data, **invalid}).status_code, 400)
        saved = self.client.post(path, data=data, follow_redirects=True)
        self.assertIn('X-1</a>', saved.get_data(as_text=True))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT * FROM cenzura').fetchone(), (1, 'X-1', '1970', None))

    def test_import_tokens(self):
        headers = {'X-Token-Action': 'manage'}
        def create():
            return self.client.post('/tokens', json={'name': 'Skaner'}, headers=headers)

        self.assertEqual(create().status_code, 403)
        self.login('other')
        self.assertEqual(create().status_code, 403)
        self.assertNotIn('/tokens', self.client.get('/').get_data(as_text=True))
        self.login('demo-admin')
        for path in ('/', '/view/1', '/towns', '/cenzura', '/tokens'):
            self.assertIn('href="/tokens"', self.client.get(path).get_data(as_text=True))
        self.assertEqual(self.client.post('/tokens', json={'name': 'X'}).status_code, 400)
        response = create()
        self.assertEqual(response.status_code, 201)
        token = response.get_json()['token']
        self.assertNotIn(token, self.client.get('/tokens').get_data(as_text=True))
        auth = {'Authorization': 'Bearer ' + token}
        client = server.app.test_client()
        path = '/api/cards/import'
        self.assertEqual(client.post(path, headers=auth).status_code, 400)
        self.assertEqual(client.put('/api/card/1', headers=auth, json=self.edit).status_code, 403)
        self.assertEqual(self.client.post(path, headers={'Authorization': 'Bearer bad'}).status_code, 401)
        with patch.object(server, 'admins', {'another-admin'}):
            self.assertEqual(client.post(path, headers=auth).status_code, 401)
            self.login('another-admin')
            self.assertNotIn('>Skaner<', self.client.get('/tokens').get_data(as_text=True))
            self.assertEqual(self.client.post('/tokens', json={'revoke': 1}, headers=headers).status_code, 404)
        self.login('demo-admin')
        self.assertEqual(self.client.post('/tokens', json={'revoke': 1}, headers=headers).status_code, 204)
        self.assertEqual(client.post(path, headers=auth).status_code, 401)
        second = create().get_json()['token']
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE import_tokens SET expires = '2000-01-01'")
        self.assertEqual(client.post(path, headers={'Authorization': 'Bearer ' + second}).status_code, 401)

    def test_import_pairs_reuses_pattern_and_numbers_files(self):
        front = 'prl_1337 Fragment parku.jpg'
        reverse = 'prl_1338 27-6 0 A-43 +Puławy @E.Hartwig.jpg'
        self.assertEqual(self.post_scans(front, reverse).status_code, 403)
        self.login('demo-admin')
        self.database.unlink()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript((Path(server.app.root_path) / 'schema.sql').read_text(encoding='utf-8'))
            db.execute("INSERT INTO autorzy (autor_id, autor_nazwa, aliases) VALUES (1, 'Edward Hartwig', 'E.Hartwig')")
            db.execute("""INSERT INTO miasta (miasto_id, miasto_nazwa, "default")
                          VALUES (1, 'Lublin', 1), (3, 'Puławy', 0)""")
            db.execute("INSERT INTO wydawcy (wydawca_id, wydawca_key, wydawca_nazwa) VALUES ('27', 'W27', 'Seria')")
            db.execute("INSERT INTO cenzura (cenzura_id, cenzura_numer, year_from) VALUES (2, 'A-43', '1960')")
        (self.images / '9.jpg').write_bytes(b'existing scan')
        response = self.post_scans(
            'inne_1342 27-7 5k A-43 @E.Hartwig.jpg', reverse,
            'inne_1341 Panorama.jpg', front,
        )
        self.assertEqual(response.status_code, 201, response.get_json())
        first, second = response.get_json()['wydania']
        first_card = self.client.get(f'/api/card/{first}').get_json()
        second_card = self.client.get(f'/api/card/{second}').get_json()
        self.assertEqual(
            [first_card[key] for key in ('wzor_numer', 'wzor_opis', 'miasto_id', 'autor_id',
                                         'wydawca_id', 'cenzura_id', 'wydanie_naklad', 'awers_id', 'rewers_id')],
            [6, 'Fragment parku', 3, 1, '27', 2, 0, 10, 11],
        )
        self.assertEqual((second_card['miasto_id'], second_card['wydanie_naklad']), (1, 5000))
        self.assertEqual((self.images / '9.jpg').read_bytes(), b'existing scan')
        self.assertTrue(all((self.images / f'{number}.jpg').exists() for number in range(10, 14)))
        token = self.client.post('/tokens', json={'name': 'Import'},
                                 headers={'X-Token-Action': 'manage'}).get_json()['token']
        response = server.app.test_client().post('/api/cards/import', headers={
            'Authorization': 'Bearer ' + token,
        }, data={'files': [(io.BytesIO((self.images / '1.jpg').read_bytes()), name)
                           for name in ('prl_1337 Inny opis.jpg', reverse)]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'wydania': [], 'warnings': [{
            'code': 'duplicate', 'wydanie_id': first, 'wydanie_numer': '27-6',
            'awers': 'prl_1337 Inny opis.jpg', 'rewers': reverse,
        }]})
        self.assertFalse((self.images / '14.jpg').exists())
        changed = self.post_scans('prl_1337 Inny opis.jpg', reverse.replace(' 0 ', ' 1000 '))
        self.assertEqual(changed.status_code, 201)
        sibling = self.client.get(f"/api/card/{changed.get_json()['wydania'][0]}").get_json()
        self.assertEqual(sibling['wzor_id'], first_card['wzor_id'])
        self.assertEqual(sibling['wzor_opis'], 'Fragment parku')
        self.assertEqual(sibling['awers_id'], 14)

    def test_import_town_aliases_and_filename_separators(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""
                INSERT INTO miasta (miasto_id, miasto_nazwa, aliases)
                VALUES (3, 'Kazimierz Dolny', 'Kazimierz,  Kazimierz nad Wisłą , , Kazimierz NAD WISŁĄ,')
            """)
        names = ['Kazimierz', 'Kazimierz nad Wisłą', 'KAZIMIERZ_NAD_WISŁĄ', 'Kazimierz-nad-Wisłą',
                 'Kazimierz_nad-Wisłą', 'Kazimierz_Dolny', 'Kazimierz-Dolny']
        files = []
        for i, town in enumerate(names):
            files.extend([f'st{2*i+1} Rynek.jpg', f'st{2*i+2} 1-{70+i} +{town} %1960.jpg'])
        response = self.post_scans(*files)
        self.assertEqual(response.status_code, 201, response.json)
        self.assertEqual(len(response.json['wydania']), len(names))
        for edition_id in response.json['wydania']:
            card = self.client.get(f'/api/card/{edition_id}').json
            self.assertEqual((card['miasto_id'], card['miasto_nazwa']), (3, 'Kazimierz Dolny'))

    def test_import_ambiguous_town_does_not_choose_arbitrary_id(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE miasta SET aliases = 'Stare Miasto, Kraków' WHERE miasto_id = 1")
            db.execute("UPDATE miasta SET aliases = 'Stare Miasto' WHERE miasto_id = 2")
        invalid = self.post_scans('p1 A.jpg', 'p2 1-71 +Kraków.jpg', 'p3 B.jpg', 'p4 1-72 +Stare_Miasto.jpg')
        self.assertEqual(invalid.status_code, 400)
        self.assertIn('kilku miejscowości', invalid.json['error'])
        self.assertEqual(self.client.get('/api/search?wzor_numer=71').json, [])
        self.assertEqual(self.post_scans('p1 A.jpg', 'p2 1-71 +Stare.jpg').status_code, 400)
        response = self.post_scans('p1 A.jpg', 'p2 1-71 +KRAKÓW.jpg')
        self.assertEqual(response.status_code, 201)
        card = self.client.get('/api/card/' + str(response.json['wydania'][0])).json
        self.assertEqual(card['miasto_id'], 2)

    def test_import_markdown_matches_either_scan_in_mixed_batch(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO wydawcy (wydawca_id, wydawca_key, wydawca_nazwa) VALUES ('STENG', 'ST', 'Stengel')")
        text = '## Transkrypcja\n\n> Droga Elżuniu  \n> Pozdrowienia z Lublina!\n'
        jpg = (self.images / '1.jpg').read_bytes()
        files = [
            (io.BytesIO(text.encode('utf-8-sig')), 'st1001.md'),
            (io.BytesIO(jpg), 'st1006 STENG-87414-gM1 %1944.jpg'),
            (io.BytesIO(jpg), 'st1001 Deutches Haus.jpg'),
            (io.BytesIO(jpg), 'st1004 STENG-87414-gM1 %1943.jpg'),
            (io.BytesIO(jpg), 'st1002 STENG-87414-gM1 %1942.jpg'),
            (io.BytesIO(jpg), 'st1005 Teatr.jpg'),
            (io.BytesIO(b'**Drugi opis**'), 'ST1004.MD'),
            (io.BytesIO(jpg), 'st1003 Rynek.jpg'),
        ]
        response = self.client.post('/api/cards/import', data={'files': files})
        self.assertEqual(response.status_code, 201, response.get_json())
        first, second, third = [self.client.get(f'/api/card/{i}').get_json() for i in response.json['wydania']]
        self.assertEqual([card['wydanie_markdown'] for card in (first, second, third)],
                         [text, '**Drugi opis**', None])
        self.assertEqual(first['wzor_opis'], 'Deutches Haus')
        self.assertEqual(first['wzor_id'], second['wzor_id'])
        self.assertEqual(first['wydanie_rok'], 1942)
        self.assertIn('<blockquote>', first['wydanie_markdown_html'])
        self.assertIn('<br', first['wydanie_markdown_html'])
        self.assertEqual(third['wydanie_markdown_html'], '')
        self.assertEqual(len(list(self.images.glob('*.jpg'))), 8)
        retry = self.client.post('/api/cards/import', data={'files': [
            (io.BytesIO(jpg), 'st1001 Deutches Haus.jpg'),
            (io.BytesIO(jpg), 'st1002 STENG-87414-gM1 %1942.jpg'),
            (io.BytesIO(b'Nie nadpisuj'), 'st1001.md'),
        ]})
        self.assertEqual(retry.status_code, 201)
        self.assertEqual(retry.json['warnings'], [])
        copy_id, = retry.json['wydania']
        self.assertNotEqual(copy_id, first['wydanie_id'])
        copy = self.client.get(f'/api/card/{copy_id}').json
        self.assertEqual(copy['wydanie_markdown'], 'Nie nadpisuj')
        self.assertEqual(copy['wydanie_tag'], 'text')
        self.assertEqual(self.client.get(f"/api/card/{first['wydanie_id']}").json['wydanie_markdown'], text)

    def test_import_of_written_copy_keeps_blank_original_and_skips_empty_markdown(self):
        self.login('demo-admin')
        original = self.post_scans('p1 Teatr.jpg', 'p2 1-8 5k D1 Z14 %1942.jpg').json['wydania'][0]
        before = self.client.get(f'/api/card/{original}').json
        files = []
        for i, tags, text in [(3, '#kolor #TEXT #text', 'List do domu'), (5, '', ' \n '),
                              (7, '#text', None), (9, '#ramka', 'Kartka z wakacji')]:
            files.extend([(io.BytesIO(b'awers'), f'p{i} Teatr.jpg'),
                          (io.BytesIO(b'rewers'), f'p{i+1} 1-8 5k D1 Z14 %1942 {tags}.jpg')])
            if text is not None:
                files.append((io.BytesIO(text.encode()), f'p{i}.md'))
        token = self.client.post('/tokens', json={'name': 'Import'},
                                 headers={'X-Token-Action': 'manage'}).json['token']
        result = server.app.test_client().post('/api/cards/import', headers={
            'Authorization': 'Bearer ' + token,
        }, data={'files': files})
        self.assertEqual(result.status_code, 201, result.json)
        written, other = result.json['wydania']
        self.assertEqual([w['wydanie_id'] for w in result.json['warnings']], [original, original])
        after = self.client.get(f'/api/card/{original}').json
        for field in ('awers_id', 'rewers_id', 'wydanie_tag', 'wydanie_markdown'):
            self.assertEqual(after[field], before[field])
        self.assertEqual((self.images / f"{before['awers_id']}.jpg").read_bytes(),
                         (self.images / '1.jpg').read_bytes())
        card = self.client.get(f'/api/card/{written}').json
        self.assertEqual(card['wzor_id'], before['wzor_id'])
        self.assertNotEqual(card['awers_id'], before['awers_id'])
        self.assertEqual(card['wydanie_markdown'], 'List do domu')
        self.assertEqual(card['wydanie_tag'], 'kolor,text')
        self.assertEqual(self.client.get(f'/api/card/{other}').json['wydanie_tag'], 'ramka,text')
        self.assertEqual([r['wydanie_id'] for r in self.client.get('/api/search?tag=text').json],
                         [written, other])

    def test_transcriptions_page_and_summary_are_specific_to_edition(self):
        page = self.client.get('/transkrybcja').get_data(as_text=True)
        self.assertIn('href="/transkrybcja" aria-current="page">Transkrybcja', page)
        self.assertIn("params.set('tag', 'text')", page)
        self.assertNotIn('name="tag"', page)
        self.assertIn('Dane wzoru', page)
        self.assertNotIn('Dane szczegółowe', page)
        self.assertNotIn('<td class="edition-details">', page)
        self.assertIn('Dane szczegółowe', self.client.get('/').get_data(as_text=True))
        self.assertIn('text', self.client.get('/api/filters').json['tagi'])
        summary = 'List pielęgniarki do domu'
        data = {**self.edit, 'wydanie_tag': 'kolor, Text ', 'wydanie_podsumowanie': summary}
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 403)
        self.login('demo-admin')
        self.assertIn('id="editSummary"', self.client.get('/view/1').get_data(as_text=True))
        self.assertEqual(self.client.put('/api/card/1', json={**data, 'wydanie_podsumowanie': []}).status_code, 400)
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 200)
        # Zapis pozostałych pól przez starszego klienta nie może wyczyścić podsumowania.
        del data['wydanie_podsumowanie']
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 200)
        self.assertIsNone(self.client.get('/api/card/2').json['wydanie_podsumowanie'])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydanie SET wydanie_tag='tekst,textile' WHERE wydanie_id=2")
        public = server.app.test_client()
        rows = public.get('/api/search?tag=text').json
        self.assertEqual([row['wydanie_id'] for row in rows], [1])
        self.assertEqual(rows[0]['wydanie_podsumowanie'], summary)
        self.assertEqual(public.get('/api/search?tag=text&q=domu').json, rows)
        self.assertEqual(public.get('/api/search?tag=text&rok=1965').json, [])
        self.assertEqual(self.client.put('/api/card/1', json={**data, 'wydanie_podsumowanie': ' '}).status_code, 200)
        self.assertIsNone(public.get('/api/card/1').json['wydanie_podsumowanie'])

    def test_summary_upgrade_preserves_existing_markdown(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('ALTER TABLE wydanie RENAME COLUMN wydanie_podsumowanie TO legacy_column')
            db.execute("UPDATE wydanie SET wydanie_tag='text', wydanie_markdown='List' WHERE wydanie_id=1")
        self.assertEqual(self.client.get('/api/search?tag=text').json[0]['wydanie_id'], 1)
        self.login('demo-admin')
        data = {**self.edit, 'wydanie_tag': 'text', 'wydanie_podsumowanie': 'Do rodziny'}
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 200)
        card = self.client.get('/api/card/1').json
        self.assertEqual(card['wydanie_markdown'], 'List')
        self.assertEqual(card['wydanie_podsumowanie'], 'Do rodziny')

    def test_invalid_markdown_import_does_not_save_partial_batch(self):
        self.login('demo-admin')
        for descriptions in (
            [('st10.md', b'Brak dopasowania')],
            [('st1001.md', b'X'), ('ST1001.MD', b'Y')],
            [('st1001.md', b'X'), ('st1002.md', b'Y')],
            [('st1004.md', b'\xff')],
            [('st1004.md', b'\xef\xbb\xbf' + b'A' * server.MARKDOWN_LIMIT)],
        ):
            with self.subTest(names=[name for name, _ in descriptions]):
                files = [(io.BytesIO(b'jpg'), name) for name in (
                    'st1001 A.jpg', 'st1002 1-17.jpg', 'st1003 B.jpg', 'st1004 1-18.jpg')]
                files.extend((io.BytesIO(content), name) for name, content in descriptions)
                result = self.client.post('/api/cards/import', data={'files': files})
                self.assertEqual(result.status_code, 400, result.get_json())
                self.assertEqual(len(list(self.images.glob('*.jpg'))), 2)
                self.assertEqual(self.client.get('/api/card/13').status_code, 404)

    def test_edit_and_preview_markdown_are_safe_and_scoped_to_edition(self):
        text = ('# Rok 1942\n\n**Lublin** [źródło](https://example.org)\n\n'
                '<script>alert(1)</script> [link](javascript:alert(1)) ![obraz](https://example.org/1.jpg)')
        data = {**self.edit, 'wydanie_markdown': text}
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 403)
        self.assertEqual(self.client.post('/api/markdown/preview', json=text).status_code, 403)
        self.login('demo-admin')
        preview = self.client.post('/api/markdown/preview', json=text).json['html']
        self.assertIn('<h1>Rok 1942</h1>', preview)
        self.assertIn('<strong>Lublin</strong>', preview)
        self.assertIn('href="https://example.org"', preview)
        for tag in ('<script', 'href="javascript:', '<img'):
            self.assertNotIn(tag, preview)
        self.assertIsNone(self.client.get('/api/card/1').json['wydanie_markdown'])
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 200)
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 200)
        public = server.app.test_client().get('/api/card/1').json
        self.assertEqual(public['wydanie_markdown'], text)
        self.assertEqual(public['wydanie_markdown_html'], preview)
        self.assertIsNone(self.client.get('/api/card/2').json['wydanie_markdown'])
        self.assertEqual(self.client.put('/api/card/1', json={**self.edit, 'wydanie_markdown': []}).status_code, 400)
        self.assertEqual(self.client.put('/api/card/1', json={**self.edit, 'wydanie_markdown': ''}).status_code, 200)
        self.assertIsNone(self.client.get('/api/card/1').json['wydanie_markdown'])

    def test_markdown_upgrade_for_existing_database(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('ALTER TABLE wydanie RENAME COLUMN wydanie_markdown TO legacy_column')
        self.assertEqual(self.client.get('/api/card/1').json['wydanie_markdown_html'], '')
        data = {**self.edit, 'wydanie_markdown': 'Opis w starej bazie'}
        self.assertEqual(self.client.put('/api/card/1', json=data).status_code, 200)
        self.assertEqual(self.post_scans('p1 Teatr.jpg', 'p2 1-233.jpg').status_code, 201)
        self.assertEqual(self.client.get('/api/card/1').json['wydanie_markdown'], data['wydanie_markdown'])

    def test_local_import_sends_markdown_only_with_matching_pair(self):
        with TemporaryDirectory() as folder, patch.object(local_import, 'IMPORT_PATH', folder), \
                patch.object(local_import.requests, 'post') as post, patch('sys.stdout', new_callable=io.StringIO):
            for name in ('st9 Opis.JPG', 'st10 1-3.jpg', 'st11 Inny.jpg', 'st12 1-4.jpg', 'st10.md'):
                (Path(folder) / name).write_bytes(b'test')
            post.return_value.status_code = 201
            post.return_value.json.return_value = {'wydania': [42]}
            local_import.import_scans(folder)
            self.assertEqual([[file[0] for _, file in call.kwargs['files']] for call in post.call_args_list],
                             [['st9 Opis.JPG', 'st10 1-3.jpg', 'st10.md'], ['st11 Inny.jpg', 'st12 1-4.jpg']])

    def test_import_skips_existing_and_same_batch_duplicates_without_saving_scans(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""UPDATE wydanie SET wydanie_numer = '1-1', wydanie_cenzura = '',
                          wydanie_zamowienie = '' WHERE wydanie_id = 1""")
        response = self.post_scans(
            'scan1 Inny opis.jpg', 'scan2 1-1 0 %1965 @Inny.jpg',
            'scan3 Nowy.jpg', 'scan4 1-2 5k #kolor.jpg',
            'scan5 Powtórka.jpg', 'scan6 1-2 5000.jpg',
            'scan7 Ostatni.jpg', 'scan8 1-3 100.jpg',
        )
        self.assertEqual(response.status_code, 201, response.get_json())
        result = response.get_json()
        first, last = result['wydania']
        self.assertEqual([(w['code'], w['wydanie_id'], w['awers']) for w in result['warnings']], [
            ('duplicate', 1, 'scan1 Inny opis.jpg'), ('duplicate', first, 'scan5 Powtórka.jpg'),
        ])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM wydanie').fetchone()[0], 14)
            self.assertEqual(db.execute('SELECT count(*) FROM wzory').fetchone()[0], 4)
            self.assertEqual(db.execute('SELECT wydanie_id, awers_id, rewers_id FROM wydanie '
                                        'WHERE wydanie_id > 12 ORDER BY wydanie_id').fetchall(),
                             [(first, 3, 4), (last, 5, 6)])
        self.assertEqual({p.name for p in self.images.glob('*.jpg')}, {f'{i}.jpg' for i in range(1, 7)})

    def test_import_requires_all_five_fields_to_match(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO cenzura VALUES (2, 'A-43', '1960', NULL)")
        base = '1-2 5000 A-43-X Z15 %1965'
        values = [base, base.replace('1-2', '1-2-I'), base.replace('5000', '1000'),
                  base.replace('A-43-X', 'A-43-Y'), base.replace('Z15', 'Z16'),
                  base.replace('1965', '1966'), base]
        scans = []
        for i, value in enumerate(values):
            scans.extend([f'scan{i*2+1} Awers.jpg', f'scan{i*2+2} {value}.jpg'])
        response = self.post_scans(*scans)
        self.assertEqual(response.status_code, 201, response.get_json())
        result = response.get_json()
        self.assertEqual(len(result['wydania']), 6)
        self.assertEqual([w['wydanie_id'] for w in result['warnings']], [result['wydania'][0]])

    def test_concurrent_imports_only_create_one_edition(self):
        self.login('demo-admin')
        token = self.client.post('/tokens', json={'name': 'Import'},
                                 headers={'X-Token-Action': 'manage'}).get_json()['token']

        def send():
            return server.app.test_client().post('/api/cards/import', headers={
                'Authorization': 'Bearer ' + token,
            }, data={'files': [(io.BytesIO((self.images / '1.jpg').read_bytes()), name)
                               for name in ('scan1 Opis.jpg', 'scan2 1-4 500.jpg')]})

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send) for _ in range(2)]
            skipped, created = sorted([future.result() for future in futures], key=lambda r: r.status_code)
        self.assertEqual((skipped.status_code, created.status_code), (200, 201))
        self.assertEqual(created.get_json()['warnings'], [])
        self.assertEqual(skipped.get_json()['warnings'][0]['wydanie_id'], created.get_json()['wydania'][0])

    def test_local_import_records_duplicate_id_and_skips_retry(self):
        with TemporaryDirectory() as folder, patch.object(local_import, 'IMPORT_PATH', folder), \
                patch.object(local_import.requests, 'post') as post, patch('sys.stdout', new_callable=io.StringIO) as log:
            for name in ('scan1 Opis.jpg', 'scan2 1-3 100.jpg'):
                (Path(folder) / name).write_bytes((self.images / '1.jpg').read_bytes())
            post.return_value.status_code = 200
            post.return_value.json.return_value = {
                'wydania': [], 'warnings': [{'code': 'duplicate', 'wydanie_id': 87}],
            }
            local_import.import_scans(folder)
            self.assertEqual(local_import.read_status('scan1.json')['id'], 87)
            self.assertIn('duplikat', log.getvalue())
            local_import.import_scans(folder)
            post.assert_called_once()

    def test_import_rolls_back_batch_when_later_pair_fails(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE autorzy SET alias = 'J.K.' WHERE autor_id = 1")
        response = self.post_scans(
            'scan1 Opis.jpg', 'scan2 1-1 1000 D1 @J.K..jpg',
            'scan3 Opis.jpg', 'scan4 1-2 0 D1 @Brak.jpg',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('Brak', response.get_json()['error'])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM wydanie').fetchone()[0], 12)
            self.assertEqual(db.execute('SELECT count(*) FROM wzory').fetchone()[0], 2)
        self.assertEqual({path.name for path in self.images.glob('*.jpg')}, {'1.jpg', '2.jpg'})

    def test_series_labels_and_columns(self):
        catalog = self.client.get('/').get_data(as_text=True)
        self.assertIn('href="/publishers">Serie</a>', catalog)
        self.assertIn('Dowolna seria', catalog)
        self.assertIn({'field_id': 'wydawca_nazwa', 'field_name': 'Seria'},
                      self.client.get('/api/filters').get_json()['sort'])
        self.assertNotIn('Dodaj serię', self.client.get('/view/1').get_data(as_text=True))
        page = self.client.get('/publishers').get_data(as_text=True)
        headings = [cell.split('</th>')[0] for cell in page.split('<th scope="col">')[1:]]
        self.assertEqual(headings, ['ID do importu', 'Numer serii', 'Nazwa serii', 'Daty skrajne', 'Zakres wzorów'])
        cells = [cell.split('</td>')[0].strip() for cell in page.split('<td>')[1:]]
        self.assertEqual(cells, ['1', '01', '<a href="/?wydawca_id=1">Seria demonstracyjna</a> (12)', '—', '—'])

        self.login('demo-admin')
        self.assertIn('Dodaj serię', self.client.get('/view/1').get_data(as_text=True))

    def test_series_date_range_and_edit_fields(self):
        self.login('demo-admin')
        for start, end, expected in [(1950, None, 'od 1950'), (None, 1970, 'do 1970'), (1950, 1970, '1950–1970')]:
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute('UPDATE wydawcy SET wydawca_rok_od = ?, wydawca_rok_do = ?', (start, end))
            self.assertIn(f'<td>{expected}</td>', self.client.get('/publishers').get_data(as_text=True))
        form = self.client.get('/publishers/edit?id=1').get_data(as_text=True)
        self.assertIn('Daty skrajne', form)
        for field, year in [('wydawca_rok_od', 1950), ('wydawca_rok_do', 1970)]:
            self.assertRegex(form, f'name="{field}"[^>]+value="{year}"')

    def test_series_pattern_range_edit_and_validation(self):
        self.login('demo-admin')
        data = dict(wydawca_id='ABC', wydawca_key='A', wydawca_nazwa='Nowa seria')
        api = '/api/publishers'
        for invalid in ['870-834', '0', '-1', '1.5', '100000', '1-100000', '1,,3', '1,', '1-',
                        '5-7-8', '1,1', '1-34,34-36', '45,40-50', '1a', '1 2', 42, [1]]:
            with self.subTest(invalid=invalid):
                response = self.client.post(api, json=dict(data, wydawca_wzory_zakres=invalid))
                self.assertEqual(response.status_code, 400)
        response = self.client.post(api, json=dict(data, wydawca_wzory_zakres=' 70 - 89, 045,1-34 '))
        self.assertEqual(response.status_code, 201)
        form = self.client.get('/publishers/edit?id=ABC').get_data(as_text=True)
        self.assertRegex(form, 'name="wydawca_wzory_zakres"[^>]+value="1-34,45,70-89"')
        self.assertIn('<td>1-34,45,70-89</td>', self.client.get('/publishers').get_data(as_text=True))
        edit = api + '?id=ABC'
        self.assertEqual(self.client.put(edit, json=dict(data, wydawca_wzory_zakres='9-3')).status_code, 400)
        page = self.client.get('/kompletnosc?wydawca_id=ABC').get_data(as_text=True)
        self.assertIn('0 z 55', page)
        self.assertEqual(page.count('class="missing"'), 55)
        for value, expected in [('99999', '99999'), ('834-870', '834-870'), ('  ', None)]:
            result = self.client.put(edit, json=dict(data, wydawca_wzory_zakres=value))
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()['wydawca_wzory_zakres'], expected)
            self.assertIn(f'<td>{expected or "—"}</td>', self.client.get('/publishers?q=ABC').get_data(as_text=True))

    def test_publisher_management(self):
        data = dict(wydawca_id='007', wydawca_key='P. 07', wydawca_nazwa='Nowa seria',
                    wydawca_rok_od='1950', wydawca_rok_do=1970)
        api = '/api/publishers'
        self.assertIn('Seria demonstracyjna</a> (12)', self.client.get('/publishers').get_data(as_text=True))
        self.assertNotIn(b'/publishers/new', self.client.get('/publishers').data)
        self.assertEqual(self.client.get('/publishers/new').status_code, 403)
        self.assertEqual(self.client.post(api, json=data).status_code, 403)
        self.assertEqual(self.client.put(api + '?id=1', json=data).status_code, 403)
        self.assertEqual(self.client.delete(api + '?id=1').status_code, 403)
        self.login('demo-admin')
        for change in ({'wydawca_rok_do': 1949}, {'wydawca_id': ''}, {'wydawca_key': ' '},
                       {'wydawca_nazwa': ''}, {'wydawca_rok_od': 'abc'}):
            self.assertEqual(self.client.post(api, json={**data, **change}).status_code, 400)
        self.assertEqual(self.client.post(api, json=data).status_code, 201)
        self.assertEqual(self.client.post(api, json=data).status_code, 409)
        page = self.client.get('/publishers?q=p.+07').get_data(as_text=True)
        self.assertIn('Nowa seria</a> (0)', page)
        self.assertIn('data-delete="/api/publishers?id=007"', page)
        self.assertEqual(self.client.put(api + '?id=1', json=data).status_code, 409)
        self.assertEqual(self.client.delete(api + '?id=007').status_code, 200)
        self.assertEqual(self.client.delete(api + '?id=007').status_code, 404)
        self.assertEqual(self.client.put(api + '?id=1', json=data).status_code, 200)
        self.assertEqual(self.client.delete(api + '?id=007').status_code, 409)
        self.assertNotIn(b'data-delete="/api/publishers?id=007"', self.client.get('/publishers').data)
        self.assertEqual(self.client.get('/api/search?wydawca_id=1').get_json(), [])
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT wydawca_rok_od, wydawca_rok_do FROM wydawcy').fetchone(),
                             (1950, 1970))
            self.assertEqual(db.execute('SELECT DISTINCT wydawca_id FROM wzory').fetchall(), [('007',)])
        self.assertEqual(self.client.put('/api/card/1', json={**self.edit, 'wydawca_id': '007'}).status_code, 200)
        cards = self.client.get('/api/search?wydawca_id=007').get_json()
        self.assertEqual({c['wydawca_wzor_numer'] for c in cards}, {'P. 07-1', 'P. 07-13'})
        self.assertEqual(self.client.get('/api/card/1').get_json()['wydawca_key'], 'P. 07')

    def test_publisher_delete_preserves_unused_patterns(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO wydawcy (wydawca_id, wydawca_key, wydawca_nazwa) VALUES ('ABC', 'A.B.C.', 'Test')")
            db.execute("INSERT INTO wzory VALUES (3, 'Park', 'C1', 1, 1, 'ABC')")
        self.assertEqual(self.client.delete('/api/publishers?id=ABC').status_code, 200)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT wydawca_id FROM wzory WHERE wzor_id=3').fetchone(), ('',))

    def test_town_create_aliases_and_delete(self):
        data = {'miasto_nazwa': 'Wrocław', 'aliases': ' Breslau, Wroc. '}
        self.assertEqual(self.client.get('/towns/new').status_code, 403)
        self.assertEqual(self.client.post('/api/towns', json=data).status_code, 403)
        self.assertEqual(self.client.delete('/api/towns/1').status_code, 403)
        self.login('demo-admin')
        self.assertEqual(self.client.get('/towns/new').status_code, 200)
        created = self.client.post('/api/towns', json=data)
        self.assertEqual(created.status_code, 201)
        town_id = created.get_json()['miasto_id']
        path = f'/api/towns/{town_id}'
        self.assertEqual(self.client.post('/api/towns', json=data).status_code, 409)
        page = self.client.get('/towns?q=BRESLAU').get_data(as_text=True)
        self.assertIn('Wrocław</a> (0)', page)
        self.assertIn(f'data-delete="{path}"', page)
        self.assertNotIn('Lublin</a>', page)
        self.assertEqual(self.client.put(path, json={'miasto_nazwa': 'Wrocław'}).status_code, 200)
        self.assertIn('value="Breslau, Wroc."', self.client.get(f'/towns/{town_id}/edit').get_data(as_text=True))
        self.assertEqual(self.client.put(path, json={**data, 'aliases': ''}).status_code, 200)
        self.assertNotIn('Wrocław', self.client.get('/towns?q=Breslau').get_data(as_text=True))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO wzory VALUES (3, 'Park', 'C1', ?, 1, 1)", (town_id,))
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertEqual(self.client.delete(path).status_code, 404)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT miasto_id FROM wzory WHERE wzor_id=3').fetchone(), (None,))

    def test_town_counts_and_delete_guard(self):
        self.login('demo-admin')
        page = self.client.get('/towns').get_data(as_text=True)
        self.assertIn('href="/wzory?miasto_id=1">Lublin</a> (1)', page)
        self.assertIn('Kraków</a> (1)', page)
        self.assertNotIn('data-delete="/api/towns/1"', page)
        self.assertEqual(self.client.delete('/api/towns/1').status_code, 409)
        self.assertEqual(len(self.client.get('/api/search?miasto_id=1').get_json()), 10)

    def test_town_permissions_and_shared_data(self):
        data = {'miasto_nazwa': ' Nowy Lublin '}
        self.assertEqual(self.client.get('/towns').status_code, 200)
        self.assertNotIn(b'/towns/1/edit', self.client.get('/towns').data)
        for user in (None, 'other'):
            if user:
                self.login(user)
            self.assertEqual(self.client.get('/towns/1/edit').status_code, 403)
            self.assertEqual(self.client.put('/api/towns/1', json=data).status_code, 403)
        self.login('demo-admin')
        self.assertIn(b'/towns/1/edit', self.client.get('/towns').data)
        self.assertEqual(self.client.get('/towns/1/edit').status_code, 200)
        self.assertEqual(self.client.put('/api/towns/1', json=data).status_code, 200)
        for card_id in (1, 2):
            card = self.client.get(f'/api/card/{card_id}').get_json()
            self.assertEqual((card['miasto_id'], card['miasto_nazwa']), (1, 'Nowy Lublin'))
        self.assertIn({'miasto_id': 1, 'miasto_nazwa': 'Nowy Lublin'},
                      self.client.get('/api/filters').get_json()['miasta'])
        self.assertEqual(self.client.get('/api/card/12').get_json()['miasto_nazwa'], 'Kraków')
        self.assertEqual(len(self.client.get('/api/search?miasto_id=1').get_json()), 10)
        for path in ('/', '/view/1', '/photographers'):
            self.assertIn(b'href="/towns"', self.client.get(path).data)

    def test_town_search_escaping_and_validation(self):
        self.login('demo-admin')
        for data in (None, [], {}, {'miasto_nazwa': None}, {'miasto_nazwa': 1},
                     {'miasto_nazwa': ''}, {'miasto_nazwa': ' '}, {'miasto_nazwa': 'x'*201}):
            self.assertEqual(self.client.put('/api/towns/1', json=data).status_code, 400)
        self.assertEqual(self.client.put('/api/towns/1', json={'miasto_nazwa': ' kRAKÓW '}).status_code, 409)
        self.assertEqual(self.client.get('/api/card/1').get_json()['miasto_nazwa'], 'Lublin')
        self.assertEqual(self.client.get('/towns/999/edit').status_code, 404)
        self.assertEqual(self.client.put('/api/towns/999', json={'miasto_nazwa': 'Test'}).status_code, 404)
        self.assertEqual(self.client.put('/api/towns/1', json={'miasto_nazwa': 'Łódź'}).status_code, 200)
        # Ponowny zapis własnej nazwy nie jest duplikatem.
        self.assertEqual(self.client.put('/api/towns/1', json={'miasto_nazwa': 'Łódź'}).status_code, 200)
        page = self.client.get('/towns', query_string={'q': ' łÓDŹ '}).get_data(as_text=True)
        self.assertIn('Łódź', page)
        self.assertNotIn('Kraków', page)
        self.assertIn('/wzory?miasto_id=1', page)
        self.assertIn('Nie znaleziono miejscowości.', self.client.get('/towns?q=brak').get_data(as_text=True))
        name = '<script>alert(1)</script>'
        self.assertEqual(self.client.put('/api/towns/1', json={'miasto_nazwa': name}).status_code, 200)
        for path in ('/towns', '/towns/1/edit'):
            page = self.client.get(path).get_data(as_text=True)
            self.assertIn('&lt;script&gt;', page)
            self.assertNotIn(name, page)

    def test_town_write_failure_preserves_data(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TRIGGER reject_town BEFORE UPDATE ON miasta BEGIN SELECT RAISE(ABORT, 'test'); END;")
        self.assertEqual(self.client.put('/api/towns/1', json={'miasto_nazwa': 'Test'}).status_code, 500)
        self.assertEqual(self.client.get('/api/card/1').get_json()['miasto_nazwa'], 'Lublin')

    def test_delete_unused_photographer(self):
        path = '/api/photographers/3'
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO autorzy (autor_id, autor_nazwa) VALUES (3, 'Jan Test')")
            db.execute("INSERT INTO wzory (wzor_id, autor_id) VALUES (3, 3)")
        for user in (None, 'other'):
            if user:
                self.login(user)
            self.assertEqual(self.client.delete(path).status_code, 403)
            self.assertNotIn(b'data-delete=', self.client.get('/photographers').data)
        self.login('demo-admin')
        page = self.client.get('/photographers').get_data(as_text=True)
        self.assertIn('Jan Test</a> (0)', page)
        self.assertIn('data-delete="/api/photographers/3"', page)
        self.assertIn('href="/wzory?autor_id=1">Jan Kowalski</a> (1)', page)
        self.assertNotIn('data-delete="/api/photographers/1"', page)
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertEqual(self.client.delete(path).status_code, 404)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT autor_id FROM wzory WHERE wzor_id=3').fetchone(), (None,))

    def test_photographer_delete_after_card_added(self):
        self.login('demo-admin')
        created = self.client.post('/api/photographers', json={'autor_nazwa': 'Jan Test'})
        author_id = created.get_json()['autor_id']
        path = f'/api/photographers/{author_id}'
        self.assertIn(f'data-delete="{path}"', self.client.get('/photographers').get_data(as_text=True))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wzory SET autor_id = ? WHERE wzor_id = 1', (author_id,))
        self.assertEqual(self.client.delete(path).status_code, 409)
        self.assertEqual(self.client.get('/api/card/1').get_json()['autor_nazwa'], 'Jan Test')
        self.assertNotIn(f'data-delete="{path}"', self.client.get('/photographers').get_data(as_text=True))

    def test_create_photographer(self):
        path = '/api/photographers'
        data = {'autor_nazwa': ' Maria Nowak ', 'aliases': 'M. Nowak'}
        self.assertEqual(self.client.get('/photographers/new').status_code, 403)
        self.assertEqual(self.client.post(path, json=data).status_code, 403)
        self.assertNotIn(b'/photographers/new', self.client.get('/photographers').data)
        self.login('demo-admin')
        self.assertEqual(self.client.get('/photographers/new').status_code, 200)
        self.assertEqual(self.client.post(path, json={'autor_nazwa': ' '}).status_code, 400)
        created = self.client.post(path, json=data)
        self.assertEqual(created.status_code, 201)
        author_id = created.get_json()['autor_id']
        html = self.client.get('/photographers?q=M.+Nowak').get_data(as_text=True)
        self.assertIn(f'/wzory?autor_id={author_id}">Maria Nowak</a> (0)', html)
        self.assertIn({'autor_id': author_id, 'autor_nazwa': 'Maria Nowak'},
                      self.client.get('/api/filters').get_json()['autorzy'])

    def test_completeness_shows_one_cell_per_number_including_gaps(self):
        self.assertIn('href="/kompletnosc"', self.client.get('/').get_data(as_text=True))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydanie SET awers_id = 99 WHERE wydanie_id = 1")
            db.execute("UPDATE wydanie SET awers_id = 1, wydanie_numer = '01-1b' WHERE wydanie_id = 3")
            db.execute("INSERT INTO wzory VALUES (3, 'Duplikat', 1, 1, 1, '1')")
            db.execute("INSERT INTO wzory VALUES (4, 'Zero', 0, 1, 1, '1')")
            db.execute("INSERT INTO wzory VALUES (5, 'Błędny numer', '99a', 1, 1, '1')")
        page = self.client.get('/kompletnosc').get_data(as_text=True)
        self.assertIn('2 z 13', page)
        self.assertEqual([row.count('<td') for row in page.split('<tr>')[1:]], [10, 3])
        self.assertEqual(page.count('class="missing"'), 11)
        self.assertEqual(page.count('<img '), 1)
        self.assertIn('src="/images/1_mini.jpg"', page)
        self.assertIn('href="/view/3"', page)
        self.assertNotIn('01-1b', page)
        self.assertIn('href="/view/11"', page)
        self.assertIn('Brak skanu', page.split('<td>')[-1])
        for number, cell in enumerate(page.split('<td')[1:], 1):
            self.assertIn(f'01-{number}\n', cell)

    def test_completeness_scopes_numbers_to_publisher_and_handles_empty_series(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO wydawcy (wydawca_id, wydawca_key, wydawca_nazwa) VALUES ('007', '7', 'Seria')")
            db.execute("INSERT INTO wzory VALUES (3, 'Park', 26, 1, 1, '007')")
            db.execute("INSERT INTO wydawcy (wydawca_id, wydawca_key, wydawca_nazwa) VALUES ('0', 'Z', 'Pusta')")
        page = self.client.get('/kompletnosc?wydawca_id=007').get_data(as_text=True)
        self.assertIn('value="007" selected', page)
        self.assertIn('1 z 26', page)
        self.assertEqual(page.count('class="missing"'), 25)
        self.assertIn('7-1\n', page)
        self.assertIn('7-26', page)
        self.assertNotIn('01-13', page)
        self.assertNotIn('7-27', page)
        empty = self.client.get('/kompletnosc?wydawca_id=0').get_data(as_text=True)
        self.assertIn('nie ma jeszcze wzorów', empty)
        self.assertNotIn('<table>', empty)
        self.assertEqual(self.client.get('/kompletnosc?wydawca_id=404').status_code, 404)

    def test_completeness_uses_inclusive_series_limits_and_counts_only_matching_patterns(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO wzory (wydawca_id, wzor_numer) VALUES ('1', 834), ('1', 870), ('1', 875)")
            db.execute("UPDATE wydawcy SET wydawca_wzory_zakres = '834-870'")
        page = self.client.get('/kompletnosc').get_data(as_text=True)
        self.assertIn('2 z 37', page)
        self.assertIn('<progress value="2" max="37"', page)
        self.assertIn('Brakuje <strong>35</strong>', page)
        self.assertEqual(page.count('<td'), 37)
        self.assertIn('01-834', page)
        self.assertIn('01-870', page)
        self.assertNotIn('01-875', page)
        self.assertNotIn('01-13', page)

    def test_completeness_skips_gaps_between_ranges(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydawcy SET wydawca_wzory_zakres = '1-34,45,70-89'")
            db.execute("INSERT INTO wzory (wydawca_id, wzor_numer) VALUES ('1', 35), ('1', 45), ('1', 89)")
        page = self.client.get('/kompletnosc').get_data(as_text=True)
        self.assertIn('4 z 55', page)
        self.assertEqual(page.count('class="missing"'), 51)
        cells = page.split('<td')[1:]
        expected = [*range(1, 35), 45, *range(70, 90)]
        self.assertEqual(len(cells), len(expected))
        for number, cell in zip(expected, cells):
            self.assertIn(f'01-{number}\n', cell)

    def test_completeness_single_empty_and_invalid_ranges(self):
        for value, expected in [('13', '1 z 1'), ('99999', '0 z 1'), ('', '2 z 13'),
                                ('   ', '2 z 13'), ('3-1', 'Nieprawidłowy zakres wzorów')]:
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute('UPDATE wydawcy SET wydawca_wzory_zakres = ?', (value,))
            self.assertIn(expected, self.client.get('/kompletnosc').get_data(as_text=True))

    def test_completeness_pagination_skips_gaps(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydawcy SET wydawca_wzory_zakres = '834-5833,7000,99998-99999'")
        page = self.client.get('/kompletnosc?page=2').get_data(as_text=True)
        self.assertIn('0 z 5003', page)
        self.assertIn('01-7000', page)
        self.assertIn('01-99999', page)
        self.assertEqual(page.count('<td'), 3)

    def test_completeness_bounds_large_ranges(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wzory SET wzor_numer = 5001 WHERE wzor_id = 2')
        first = self.client.get('/kompletnosc').get_data(as_text=True)
        self.assertIn('wydawca_id=1&amp;page=2', first)
        self.assertIn('01-5000', first)
        self.assertNotIn('01-5001', first)
        last = self.client.get('/kompletnosc?wydawca_id=1&page=2').get_data(as_text=True)
        self.assertIn('01-5001', last)
        self.assertEqual(last.count('<td'), 1)
        self.assertIn('2 z 5001', last)

    def test_source_migration_defaults_and_preserves_assignments(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript("""
                PRAGMA foreign_keys = ON;
                CREATE TABLE wydanie (wydanie_id INTEGER PRIMARY KEY, wzor_id INTEGER);
                INSERT INTO wydanie (wzor_id) VALUES (10);
            """)
            ensure_sources(db)
            self.assertEqual(db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT * FROM zrodla').fetchall(),
                             [(1, 'Kolekcja prywatna', 'https://pocztowki.online', None)])
            self.assertEqual(db.execute('SELECT zrodlo_id FROM wydanie').fetchone(), (1,))
            with db:
                db.execute("INSERT INTO zrodla (zrodla_nazwa) VALUES ('Muzeum')")
                db.execute('UPDATE wydanie SET zrodlo_id = 2')
                db.execute('INSERT INTO wydanie (wzor_id) VALUES (20)')
            ensure_sources(db)
            self.assertEqual(db.execute('SELECT zrodlo_id FROM wydanie ORDER BY wydanie_id').fetchall(),
                             [(2,), (1,)])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute('DELETE FROM zrodla WHERE zrodlo_id = 2')

    def test_source_permissions_validation_and_card_assignment(self):
        data = dict(zrodla_nazwa='Muzeum Narodowe', zrodlo_url='https://example.org')
        self.assertIn('Kolekcja prywatna', self.client.get('/sources').get_data(as_text=True))
        self.login('other')
        self.assertEqual(self.client.get('/sources/new').status_code, 403)
        self.assertEqual(self.client.post('/api/sources', json=data).status_code, 403)
        self.assertEqual(self.client.delete('/api/sources/2').status_code, 403)
        self.login('demo-admin')
        for change in [dict(zrodla_nazwa='  '), dict(zrodlo_url='javascript:alert(1)')]:
            self.assertEqual(self.client.post('/api/sources', json={**data, **change}).status_code, 400)
        created = self.client.post('/api/sources', json=data)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json['zrodlo_id'], 2)
        self.assertIn(b'&amp;Muzeum_Narodowe', self.client.get('/sources?q=muzeum').data)
        self.assertEqual(self.client.post('/api/sources', json={'zrodla_nazwa': 'muzeum_narodowe'}).status_code, 409)
        for invalid in [0, None, 100]:
            self.assertEqual(self.client.put('/api/card/1', json=dict(self.edit, zrodlo_id=invalid)).status_code, 400)
        self.assertEqual(self.client.put('/api/card/1', json=dict(self.edit, zrodlo_id='2')).status_code, 200)
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 200)
        card = self.client.get('/api/card/1').json
        self.assertEqual({key: card[key] for key in data}, data)
        self.assertEqual(self.client.get('/api/card/2').json['zrodlo_id'], 1)
        self.assertEqual([c['wydanie_id'] for c in self.client.get('/api/search?zrodlo_id=2').json], [1])
        self.assertEqual(self.client.delete('/api/sources/1').status_code, 409)
        self.assertEqual(self.client.delete('/api/sources/2').status_code, 409)
        self.assertEqual(self.client.put('/api/sources/2', json={'zrodla_nazwa': 'Biblioteka'}).status_code, 200)
        self.assertEqual(self.client.get('/api/card/1').json['zrodla_nazwa'], 'Biblioteka')
        self.assertEqual(self.client.put('/api/card/1', json=dict(self.edit, zrodlo_id=1)).status_code, 200)
        self.assertEqual(self.client.delete('/api/sources/2').status_code, 200)

    def test_import_resolves_source_and_compares_duplicates_within_source(self):
        self.login('demo-admin')
        self.client.post('/api/sources', json={'zrodla_nazwa': 'Muzeum Narodowe'})
        for code in ['&Nieznane', '&', '&Muzeum_Narodowe &Muzeum_Narodowe']:
            response = self.post_scans('p1 Teatr.jpg', 'p2 1-30.jpg', 'p3 Rynek.jpg', f'p4 1-31 {code}.jpg')
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.client.get('/api/card/13').status_code, 404)
            self.assertFalse((self.images / '3.jpg').exists())
        response = self.post_scans(
            'p1 Teatr.jpg', 'p2 1-30 &Muzeum_Narodowe %1942 #kolor.jpg',
            'p3 Teatr.jpg', 'p4 1-30 %1942.jpg',
            'p5 Teatr.jpg', 'p6 1-30 %1942 &muzeum_narodowe.jpg',
        )
        self.assertEqual(response.status_code, 201, response.json)
        museum, private = response.json['wydania']
        self.assertEqual([w['wydanie_id'] for w in response.json['warnings']], [museum])
        cards = [self.client.get(f'/api/card/{i}').json for i in [museum, private]]
        self.assertEqual([c['zrodlo_id'] for c in cards], [2, 1])
        self.assertEqual(cards[0]['wzor_id'], cards[1]['wzor_id'])
        self.assertEqual(cards[0]['wydanie_tag'], 'kolor')
        self.assertEqual(self.client.delete(f'/api/card/{museum}/duplicate', json={'keep_id': private}).status_code, 409)

    def test_external_only_frame_and_mixed_pattern_statistics(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO zrodla (zrodla_nazwa) VALUES ('Muzeum')")
            db.execute('UPDATE wydanie SET zrodlo_id = 2 WHERE wzor_id = 1 OR wydanie_id = 11')
        page = self.client.get('/kompletnosc').get_data(as_text=True)
        self.assertEqual(page.count('class="thumbnail external-only"'), 1)
        self.assertIn('thumbnail external-only', page.split('<td>')[1])
        totals, external = self.client.get('/statystyka').get_data(as_text=True).split('W tym z innych źródeł')
        self.assertIn('<dt>Wydania</dt><dd>12</dd>', totals)
        self.assertIn('<dt>Wzory</dt><dd>2</dd>', external)
        self.assertIn('<dt>Wydania</dt><dd>11</dd>', external)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wydanie SET zrodlo_id = 1 WHERE wydanie_id = 2')
        page = self.client.get('/kompletnosc').get_data(as_text=True)
        self.assertNotIn('class="thumbnail external-only"', page)
        self.assertIn('href="/view/1"', page)

    def test_statistics_and_new_author_on_catalog_schema(self):
        page = self.client.get('/statystyka').get_data(as_text=True)
        self.assertIn('href="/statystyka"', self.client.get('/').get_data(as_text=True))
        for label, count in [('Wzory', 2), ('Wydania', 12), ('Serie', 1)]:
            self.assertIn(f'<dt>{label}</dt><dd>{count}</dd>', page)
        self.database.unlink()
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript((Path(server.app.root_path) / 'schema.sql').read_text(encoding='utf-8'))
        self.assertEqual(self.client.get('/statystyka').data.count(b'<dd>0</dd>'), 6)
        self.assertIn('nie ma jeszcze serii', self.client.get('/kompletnosc').get_data(as_text=True))
        self.login('demo-admin')
        result = self.client.post('/api/photographers', json={'autor_nazwa': 'Jan Test'})
        self.assertEqual(result.status_code, 201)
        self.assertIn(b'Jan Test</a> (0)', self.client.get('/photographers').data)

    def test_photographer_edit_permissions_and_shared_data(self):
        data = {'autor_nazwa': 'Jan Fotograf', 'alias': 'J. Fotograf',
                'autor_lata': '1890–1965', 'autor_url': 'https://example.org/biogram'}
        self.assertEqual(self.client.get('/photographers').status_code, 200)
        self.assertNotIn(b'/photographers/1/edit', self.client.get('/photographers').data)
        for user in (None, 'other'):
            if user:
                self.login(user)
            self.assertEqual(self.client.get('/photographers/1/edit').status_code, 403)
            self.assertEqual(self.client.put('/api/photographers/1', json=data).status_code, 403)
        self.login('demo-admin')
        self.assertIn(b'/photographers/1/edit', self.client.get('/photographers').data)
        self.assertEqual(self.client.get('/photographers/1/edit').status_code, 200)
        self.assertEqual(self.client.put('/api/photographers/1', json=data).status_code, 200)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute(
                'SELECT autor_nazwa, alias, autor_lata, autor_url FROM autorzy WHERE autor_id=1'
            ).fetchone(), tuple(data.values()))
            self.assertEqual(db.execute('SELECT autor_nazwa FROM autorzy WHERE autor_id=2').fetchone()[0], 'Anna Nowak')
        for card_id in (1, 2):
            card = self.client.get(f'/api/card/{card_id}').get_json()
            self.assertEqual(card['autor_nazwa'], data['autor_nazwa'])
            self.assertEqual(card['autor_lata'], data['autor_lata'])
            self.assertEqual(card['autor_url'], data['autor_url'])
        page = self.client.get('/photographers?q=j.+FOTOGRAF').get_data(as_text=True)
        self.assertIn('Jan Fotograf', page)
        self.assertNotIn('Anna Nowak', page)
        self.assertIn('https://example.org/biogram', page)
        self.assertIn('/wzory?autor_id=1', page)
        for path in ('/', '/view/1'):
            self.assertIn(b'href="/photographers"', self.client.get(path).data)

    def test_photographer_validation_and_clear_optional_fields(self):
        self.login('demo-admin')
        data = {'autor_nazwa': ' Jan ', 'alias': '', 'autor_lata': '', 'autor_url': ''}
        for invalid in (None, [], {}, {**data, 'autor_nazwa': ' '},
                        {**data, 'alias': 123}, {**data, 'autor_lata': 'x'*101},
                        {**data, 'autor_nazwa': 'x'*201}, {**data, 'autor_url': 'x'*2049}):
            self.assertEqual(self.client.put('/api/photographers/1', json=invalid).status_code, 400)
        for url in ('javascript:alert(1)', '//example.org', 'https://', 'https://[bad',
                    'https://example.org:bad', 'https://user:pass@example.org', 'https://exa mple.org'):
            self.assertEqual(self.client.put('/api/photographers/1', json={**data, 'autor_url': url}).status_code, 400)
        self.assertEqual(self.client.get('/photographers/999/edit').status_code, 404)
        self.assertEqual(self.client.put('/api/photographers/999', json=data).status_code, 404)
        self.assertEqual(self.client.put('/api/photographers/1', json=data).status_code, 200)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('SELECT autor_nazwa, alias, autor_lata, autor_url FROM autorzy WHERE autor_id=1').fetchone(), ('Jan', None, None, None))

    def test_photographer_html_escaping_and_empty_search(self):
        self.login('demo-admin')
        data = {'autor_nazwa': '<script>alert(1)</script>', 'alias': '<img src=x onerror=alert(1)>',
                'autor_lata': '1900–?', 'autor_url': ''}
        self.assertEqual(self.client.put('/api/photographers/1', json=data).status_code, 200)
        for path in ('/photographers', '/photographers/1/edit'):
            page = self.client.get(path).get_data(as_text=True)
            self.assertIn('&lt;script&gt;', page)
            self.assertNotIn('<script>alert(1)</script>', page)
            self.assertNotIn('<img src=x', page)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE autorzy SET autor_url='javascript:alert(1)' WHERE autor_id=1")
        self.assertNotIn(b'href="javascript:', self.client.get('/photographers').data)
        self.assertIn('Nie znaleziono fotografów.', self.client.get('/photographers?q=brak').get_data(as_text=True))

    def test_author_alias_migration_preserves_legacy_database(self):
        legacy = self.database.parent / 'legacy.db'
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute('CREATE TABLE autorzy (autor_id INTEGER PRIMARY KEY, autor_nazwa TEXT, autor_lata TEXT, autor_url TEXT)')
            db.execute("INSERT INTO autorzy VALUES (7, 'Fotograf', '1900–1980', 'https://example.org')")
        migrate(legacy)
        migrate(legacy)
        with closing(sqlite3.connect(legacy)) as db:
            self.assertEqual(db.execute('SELECT * FROM autorzy').fetchall(),
                             [(7, 'Fotograf', '1900–1980', 'https://example.org', None)])
        missing = legacy.parent / 'missing.db'
        with self.assertRaises(sqlite3.OperationalError):
            migrate(missing)
        self.assertFalse(missing.exists())

    def test_search_pages_filters_and_ties(self):
        page = self.client.get('/api/search?sort=').get_json()
        self.assertEqual([row['wydanie_id'] for row in page], list(range(1, 11)))
        page = self.client.get('/api/search?offset=10').get_json()
        self.assertEqual([row['wydanie_id'] for row in page], [11, 12])
        page = self.client.get('/api/search?wydawca_id=1&wzor_numer=13&miasto_id=2').get_json()
        self.assertEqual([row['wydanie_id'] for row in page], [11, 12])
        page = self.client.get('/api/search?q=Panorama&autor_id=1&rok=1965').get_json()
        self.assertEqual(len(page), 10)
        self.assertEqual(self.client.get('/api/filters').get_json()['miasta'][0]['miasto_nazwa'], 'Kraków')

    def test_details_have_neighbours_at_both_boundaries(self):
        first = self.client.get('/api/card/1').get_json()
        last = self.client.get('/api/card/12').get_json()
        self.assertEqual((first['prev_id'], first['next_id']), (None, 2))
        self.assertEqual((last['prev_id'], last['next_id']), (11, None))
        self.assertEqual(self.client.get('/api/card/13').status_code, 404)

    def test_profile_is_private_and_available_from_the_login(self):
        self.assertNotIn(b'href="/profile"', self.client.get('/').data)
        self.assertEqual(self.client.get('/profile').status_code, 403)
        self.login('google-oauth2|123')
        for path in ('/', '/view/1', '/wzory', '/sources'):
            self.assertIn(b'href="/profile"', self.client.get(path).data)
        response = self.client.get('/profile?sub=demo-admin')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        self.assertIn(b'<dd>Google</dd>', response.data)
        self.assertIn(b'<dd>google-oauth2|123</dd>', response.data)
        self.assertIn(b'Jan &amp; Ola', response.data)
        self.assertNotIn(b'Administrator', response.data)
        self.assertNotIn(b'demo-admin', response.data)
        self.assertEqual(server.app.test_client().get('/profile').status_code, 403)
        self.client.get('/logout')
        self.assertEqual(self.client.get('/profile').status_code, 403)

    def test_profile_shows_custom_claims_and_escapes_values_from_old_sessions(self):
        with self.client.session_transaction() as session:
            session['user'] = {
                'id_token': 'private-id', 'access_token': 'private-access',
                'userinfo': {
                    'sub': 'facebook|234', 'email': 'ola@example.org', 'email_verified': False,
                    'https://example.org/<custom>': ['Łódź', {'bio': '<script>example()</script>'}],
                    'identities': [{'provider': 'facebook', 'access_token': 'private-nested'}],
                    'https://example.org/accessToken': 'private-namespaced',
                    'refresh_token': 'private-refresh', 'is_admin': True,
                },
            }
        self.assertIn(b'ola@example.org', self.client.get('/').data)
        html = self.client.get('/profile').get_data(as_text=True)
        for expected in ('<dd>Facebook</dd>', '<dd>Użytkownik</dd>', 'email_verified', 'Nie (false)',
                         'https://example.org/&lt;custom&gt;', 'Łódź', '&lt;script&gt;example()'):
            self.assertIn(expected, html)
        self.assertNotIn('<script>example()', html)
        self.assertNotIn('private-', html)
        self.assertNotIn('href="/tokens"', html)
        api = self.client.get('/api/userdata.json')
        self.assertTrue(api.cache_control.no_store)
        self.assertNotIn(b'private-', api.data)
        self.assertFalse(api.json['is_admin'])

    def test_profile_provider_fallbacks_and_missing_nickname(self):
        for extra, expected in [
            ({}, 'Nieustalony'),
            ({'email': 'person@gmail.com'}, 'Nieustalony'),
            ({'provider': 'facebook'}, 'Facebook'),
            ({'connection': 'google-oauth2'}, 'Google'),
            ({'identities': [{'provider': 'facebook'}]}, 'Facebook'),
            ({'identities': [{'provider': 'google-oauth2'}, {'provider': 'facebook'}]}, 'Nieustalony'),
        ]:
            with self.subTest(extra=extra):
                with self.client.session_transaction() as session:
                    session['user'] = {'userinfo': {'sub': 'demo-admin', **extra}}
                html = self.client.get('/profile').get_data(as_text=True)
                self.assertIn(f'<dd>{expected}</dd>', html)
                self.assertIn('<dd>Administrator</dd>', html)
                self.assertIn('href="/tokens"', html)
                self.assertIn(extra.get('email', 'Mój profil'), html)

    def test_callback_keeps_profile_without_credentials(self):
        with patch.object(server, 'oauth') as oauth:
            oauth.auth0.authorize_access_token.return_value = {
                'id_token': 'private-id', 'access_token': 'private-access',
                'userinfo': {'sub': 'facebook|456', 'name': 'Adam',
                             'identities': [{'provider': 'facebook', 'access_token': 'private-nested'}]},
            }
            self.assertEqual(self.client.get('/callback').status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session['user'], {'userinfo': {
                'sub': 'facebook|456', 'name': 'Adam', 'identities': [{'provider': 'facebook'}],
            }})
        self.assertIn(b'Adam', self.client.get('/').data)
        self.assertIn(b'<dd>Facebook</dd>', self.client.get('/profile').data)

    def test_existing_source_migration_and_legacy_admin_token(self):
        # Stan bazy z wersji obsługującej źródła, bez użytkowników i metadanych.
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO zrodla (zrodla_nazwa) VALUES ('Biblioteka')")
            db.execute('UPDATE wydanie SET zrodlo_id = 2 WHERE wydanie_id = 1')
            db.execute('ALTER TABLE zrodla DROP COLUMN administrator_id')
            for field in ('added_by', 'added_at', 'visits'):
                db.execute(f'ALTER TABLE wydanie DROP COLUMN {field}')
            db.execute('DROP TABLE users')
            db.execute("""CREATE TABLE import_tokens (
                id INTEGER PRIMARY KEY, owner TEXT, name TEXT, digest BLOB, expires TEXT)""")
            secret = 'poc_' + 's' * 43
            db.execute("INSERT INTO import_tokens (owner, digest, expires) VALUES (?, ?, '2099-01-01')",
                       ('demo-admin', server.sha256(secret.encode()).digest()))
        old = self.client.get('/api/card/1').json
        self.assertEqual((old['zrodlo_id'], old['added_at'], old['visits']), (2, None, 0))
        result = self.client.post('/api/cards/import', headers={'Authorization': 'Bearer ' + secret}, data={
            'files': [(io.BytesIO(b'a'), 'p1 Rynek.jpg'), (io.BytesIO(b'b'), 'p2 1-30.jpg')]
        })
        self.assertEqual(result.status_code, 201)
        with closing(sqlite3.connect(self.database)) as db:
            ensure_sources(db)
            row = db.execute("""SELECT u.sub, w.zrodlo_id, w.added_at FROM wydanie w
                                JOIN users u ON u.user_id = w.added_by WHERE wydanie_id = 13""").fetchone()
            self.assertEqual(row[:2], ('demo-admin', 1))
            self.assertIsNotNone(row[2])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_source_manager_cannot_delete_duplicate_or_its_pattern(self):
        self.assign_source()
        self.post_scans('p1 Teatr.jpg', 'p2 1-30.jpg', 'p3 Rynek.jpg', 'p4 1-31.jpg')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE wydanie SET wydanie_numer = '1-30' WHERE wydanie_id = 14")
            pattern = db.execute('SELECT wzor_id FROM wydanie WHERE wydanie_id = 13').fetchone()[0]
        self.assertNotIn('Usuń duplikat', self.client.get('/wzory').get_data(as_text=True))
        path = '/api/card/13/duplicate'
        self.assertEqual(self.client.delete(path, json={'keep_id': 14}).status_code, 403)
        self.assertEqual(self.client.get('/api/card/13').status_code, 200)
        self.login('demo-admin')
        self.assertEqual(self.client.delete(path, json={'keep_id': 14}).status_code, 200)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM wzory WHERE wzor_id = ?', (pattern,)).fetchone())

    def test_google_profile_photo_time_and_account_sync(self):
        claims = dict(sub='google-oauth2|103', name='Maria', email='m@example.org',
                      picture='https://example.org/avatar.jpg', iat=1704067200, exp='1719792000',
                      nonce='private-nonce', sid='private-sid')
        with patch.object(server, 'oauth') as oauth:
            oauth.auth0.authorize_access_token.return_value = {'userinfo': claims}
            self.client.get('/callback')
            page = self.client.get('/profile').get_data(as_text=True)
            self.assertEqual(page.count('<img src="https://example.org/avatar.jpg"'), 2)
            self.assertIn('01.01.2024, 01:00:00 CET', page)
            self.assertIn('01.07.2024, 02:00:00 CEST', page)
            self.assertNotIn('private-', page)
            self.assertNotIn('nonce', page)
            self.assertNotIn('<code>sid</code>', page)
            account = self.client.get('/api/userdata.json').json
            claims.update(email='new@example.org', picture='javascript:alert(1)')
            self.client.get('/callback')
            self.assertNotIn(b'javascript:', self.client.get('/profile').data)
            with closing(sqlite3.connect(self.database)) as db:
                self.assertEqual(db.execute('SELECT user_id, sub, name, email FROM users').fetchall(),
                                 [(account['user_id'], claims['sub'], 'Maria', 'new@example.org')])

    def assign_source(self):
        self.login('google-oauth2|owner')
        account = self.client.get('/api/userdata.json').json
        self.login('demo-admin')
        data = dict(zrodla_nazwa='Muzeum', administrator_id=str(account['user_id']))
        created = self.client.post('/api/sources', json=data)
        self.assertEqual(created.status_code, 201)
        self.login('google-oauth2|owner')
        return account['user_id']

    def test_administrator_selection_and_revocation(self):
        owner = self.assign_source()
        self.assertEqual(self.client.get('/sources/2/edit').status_code, 403)
        self.assertEqual(self.client.put('/api/sources/2', json={'zrodla_nazwa': 'X'}).status_code, 403)
        self.assertIn(b'id="importSource"', self.client.get('/').data)
        self.assertIn('Administrator źródła', self.client.get('/profile').get_data(as_text=True))
        self.assertIn(b'&amp;Muzeum', self.client.get('/sources').data)
        self.login('demo-admin')
        self.assertIn(f'value="{owner}" selected', self.client.get('/sources/2/edit').get_data(as_text=True))
        self.assertIn(b'<td data-label="Administrator">Jan &amp; Ola</td>', self.client.get('/sources').data)
        self.assertNotIn(b'Jan &amp; Ola', server.app.test_client().get('/sources').data)
        for value in (0, True, 999, 'abc'):
            response = self.client.put('/api/sources/2', json=dict(zrodla_nazwa='Muzeum', administrator_id=value))
            self.assertEqual(response.status_code, 400)
        self.client.put('/api/sources/2', json={'zrodla_nazwa': 'Archiwum'})
        self.assertIn(f'value="{owner}" selected', self.client.get('/sources/2/edit').get_data(as_text=True))
        self.client.put('/api/sources/2', json=dict(zrodla_nazwa='Archiwum', administrator_id=''))
        self.login('google-oauth2|owner')
        self.assertNotIn(b'id="importSource"', self.client.get('/').data)
        self.assertEqual(self.post_scans('p1 Teatr.jpg', 'p2 1-30.jpg').status_code, 403)

    def test_source_import_limits_and_token_attribution(self):
        owner = self.assign_source()
        response = self.post_scans('p1 Teatr.jpg', 'p2 1-30.jpg',
                                   'p3 Rynek.jpg', 'p4 1-31 &Kolekcja_prywatna.jpg')
        self.assertEqual(response.status_code, 403)
        self.assertFalse((self.images / '3.jpg').exists())
        self.assertEqual(self.client.get('/api/card/13').status_code, 404)
        token = self.client.post('/tokens', json={'name': 'Skaner'},
                                 headers={'X-Token-Action': 'manage'}).json['token']
        self.login('demo-admin')
        self.client.post('/api/sources', json=dict(zrodla_nazwa='Filia', administrator_id=owner))
        def send(**params):
            return self.client.post('/api/cards/import', headers={'Authorization': 'Bearer ' + token},
                                    data=dict(files=[(io.BytesIO(b'a'), 'p1 Test.jpg'),
                                                     (io.BytesIO(b'b'), 'p2 1-30.jpg')], **params))
        self.assertEqual(send(zrodlo_id='1').status_code, 403)
        self.assertEqual(send().status_code, 201)
        self.assertEqual(send(zrodlo_id='3').status_code, 201)
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute('SELECT added_by, zrodlo_id FROM wydanie WHERE wydanie_id > 12 ORDER BY wydanie_id')
            self.assertEqual(rows.fetchall(), [(owner, 2), (owner, 3)])
        for source in (2, 3):
            self.client.put(f'/api/sources/{source}', json=dict(zrodla_nazwa=f'M{source}', administrator_id=None))
        self.assertEqual(send().status_code, 401)

    def test_own_edition_permissions_shared_pattern_and_scans(self):
        self.assign_source()
        result = self.post_scans('p1 Teatr.jpg', 'p2 1-30.jpg', 'p3 Rynek.jpg', 'p4 1-1 &Muzeum.jpg')
        self.assertEqual(result.status_code, 201, result.json)
        own = self.client.get('/api/card/13').json
        self.assertEqual(own['zrodlo_id'], 2)
        self.assertTrue(own['can_edit_pattern'])
        self.assertEqual(self.client.put('/api/card/13', json=self.edit).status_code, 200)
        self.assertEqual(self.client.put('/api/card/13', json=dict(self.edit, zrodlo_id=1)).status_code, 403)
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 403)
        self.assertEqual(self.client.post('/api/markdown/preview', json='test').status_code, 200)
        self.assertEqual(self.client.delete('/api/card/13/duplicate', json={'keep_id': 14}).status_code, 403)
        crop = dict(width=240, height=144, left=20, top=10, right=180, bottom=90)
        self.assertEqual(self.client.post('/api/card/1/scan/1/crop', json=crop).status_code, 403)
        self.assertEqual(self.client.post('/api/card/13/scan/3/crop', json=crop).status_code, 200)
        shared = self.client.get('/api/card/14').json
        self.assertTrue(shared['can_edit'])
        self.assertFalse(shared['can_edit_pattern'])
        self.assertEqual(self.client.put('/api/card/14', json=self.edit).status_code, 403)
        self.assertEqual(self.client.get('/api/card/14').json['wydanie_numer'], shared['wydanie_numer'])
        edit = dict(self.edit, miasto_id=1, autor_id=1, wzor_opis='Panorama Lublina', wydanie_markdown='Tekst')
        self.assertEqual(self.client.put('/api/card/14', json=edit).status_code, 200)
        self.assertEqual(self.client.get('/api/card/1').json['wzor_opis'], 'Panorama Lublina')
        self.login('demo-admin')
        self.assertEqual(self.client.put('/api/card/14', json=self.edit).status_code, 200)
        self.assertEqual(self.client.put('/api/card/1', json=dict(self.edit, zrodlo_id=2)).status_code, 200)
        self.login('google-oauth2|owner')
        self.assertFalse(self.client.get('/api/card/1').json['can_edit'])
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 403)

    def test_visits_creator_privacy_and_legacy_cards(self):
        self.assign_source()
        self.post_scans('p1 Teatr.jpg', 'p2 1-30.jpg')
        url = '/api/card/13'
        def visit(client):
            return client.post(url + '/visit', headers={'X-Card-View': '1'}).json['visits']
        own = self.client.get(url).json
        self.assertEqual(own['added_by_name'], 'Jan & Ola')
        self.assertIsNotNone(own['added_at'])
        self.assertEqual(visit(self.client), 0)
        self.login('demo-admin')
        self.assertEqual(self.client.get(url).json['added_by_name'], 'Jan & Ola')
        self.assertEqual(visit(self.client), 0)
        self.client.put('/api/sources/2', json=dict(zrodla_nazwa='Muzeum', administrator_id=None))
        self.login('google-oauth2|owner')
        self.assertEqual(visit(self.client), 0)
        self.assertFalse(self.client.get(url).json['can_edit'])
        self.assertEqual(self.client.put(url, json=self.edit).status_code, 403)
        self.login('other')
        guest = server.app.test_client()
        for client in (guest, self.client):
            response = client.get(url)
            self.assertTrue(response.cache_control.no_store)
            self.assertNotIn('added_by_name', response.json)
            self.assertNotIn('added_by', response.json)
            self.assertEqual(response.json['visits'], 0)
        self.assertEqual(visit(guest), 1)
        self.assertEqual(visit(self.client), 2)
        self.assertEqual(guest.get(url).json['visits'], 2)
        self.assertIsNone(guest.get('/api/card/1').json['added_at'])
        self.assertEqual(guest.post('/api/card/1/visit', headers={'X-Card-View': '1'}).json['visits'], 1)
        self.assertEqual(guest.post(url + '/visit').status_code, 400)

    def test_auth0_redirect_urls(self):
        with patch.multiple(
            server, MY_URL='http://localhost:5000', AUTH0_DOMAIN='test.example',
            AUTH0_CLIENT_ID='client', AUTH0_CLIENT_SECRET='secret',
        ), patch.object(server, 'oauth') as oauth:
            oauth.auth0.authorize_redirect.return_value = ('', 302)
            self.assertEqual(self.client.get('/login').status_code, 302)
            oauth.auth0.authorize_redirect.assert_called_once_with(
                redirect_uri='http://localhost:5000/callback', connection='google-oauth2'
            )
            response = self.client.get('/logout')
            url = urlsplit(response.location)
            self.assertEqual(url.netloc, 'test.example')
            self.assertEqual(parse_qs(url.query)['returnTo'], ['http://localhost:5000/'])

    def test_permissions_and_valid_update(self):
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 403)
        self.assertIn(b'href="/login"', self.client.get('/').data)
        self.login('other')
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 403)
        self.assertIn(b'btn-edit-toggle" hidden', self.client.get('/view/1').data)
        self.login('demo-admin')
        for path in ('/', '/view/1'):
            self.assertIn(b'Jan &amp; Ola', self.client.get(path).data)
        self.assertNotIn(b'btn-edit-toggle" hidden', self.client.get('/view/1').data)
        self.assertEqual(self.client.put('/api/card/1', json={**self.edit, 'miasto_id': 99}).status_code, 400)
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 200)
        updated = self.client.get('/api/card/1').get_json()
        sibling = self.client.get('/api/card/2').get_json()
        self.assertEqual((updated['wydanie_numer'], updated['wydanie_rok']), ('Nowy numer', 1970))
        self.assertEqual((sibling['wydanie_numer'], sibling['wzor_opis']), ('D2', 'Nowy opis'))

    def test_edit_rolls_back_when_pattern_update_fails(self):
        self.login('demo-admin')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""
                CREATE TRIGGER reject_edit BEFORE UPDATE ON wzory
                BEGIN SELECT RAISE(ABORT, 'test rejected update'); END;
            """)
        response = self.client.put('/api/card/1', json=self.edit)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('test rejected update', response.get_json()['error'])
        self.assertEqual(self.client.get('/api/card/1').get_json()['wydanie_numer'], 'D1')

    def test_dictionary_create_reuses_existing_name(self):
        path = '/api/dictionaries/miasta'
        self.assertEqual(self.client.post(path, json={'name': 'Łódź'}).status_code, 403)
        self.login('demo-admin')
        self.assertEqual(self.client.post(path, json={'name': '  '}).status_code, 400)
        result = self.client.post(path, json={'name': ' Łódź '})
        self.assertEqual(result.status_code, 201)
        entry = result.get_json()
        duplicate = self.client.post(path, json={'name': 'ŁÓDŹ'})
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.get_json(), entry)
        self.assertIn(entry, self.client.get('/api/filters').get_json()['miasta'])
        self.assertEqual(self.client.put('/api/card/1', json={
            **self.edit, 'miasto_id': entry['miasto_id'],
        }).status_code, 200)
        self.assertEqual(self.client.get('/api/card/2').get_json()['miasto_nazwa'], 'Łódź')

    def test_search_and_edit_share_available_tags(self):
        tags = [*server.AVAILABLE_TAGS, 'nocne']
        with patch.object(server, 'AVAILABLE_TAGS', tags):
            html = self.client.get('/').get_data(as_text=True)
            self.assertIn('<select id="tag" name="tag"', html)
            self.assertIn('<option value="">-- Dowolny tag --</option>', html)
            for tag in tags:
                self.assertIn(f'<option value="{tag}">{tag}</option>', html)
            self.assertEqual(self.client.get('/api/filters').get_json()['tagi'], tags)

    def test_extended_fields_and_exact_filters(self):
        self.login('demo-admin')
        extra = {
            'wydanie_naklad': '1000', 'wydanie_cenzura': 'Zatwierdzona', 'cenzura_id': '1',
            'wzor_numer': 'A2',
        }
        self.assertEqual(self.client.put('/api/card/1', json={
            **self.edit, **extra, 'cenzura_id': '99',
        }).status_code, 400)
        self.assertEqual(self.client.put('/api/card/1', json={
            **self.edit, **extra, 'wydanie_tag': 'panoramiczny, Kolor  , ramka',
        }).status_code, 200)
        self.assertEqual(self.client.get('/api/search?tag=panorama&cenzura_id=1').get_json(), [])
        result = self.client.get('/api/search?tag=KOLOR&rok=1970&cenzura_id=1').get_json()
        self.assertEqual([row['wydanie_id'] for row in result], [1])
        self.assertEqual(result[0]['wydanie_naklad'], 1000)
        self.assertEqual(result[0]['cenzura_numer'], 'D1')
        self.assertEqual(result[0]['wydawca_wzor_numer'], '01-A2')
        patterns = self.client.get('/api/search', query_string={
            'group': 'wzor', 'wzor_id': result[0]['wzor_id'],
        }).get_json()
        self.assertEqual([row['wydawca_wzor_numer'] for row in patterns], ['01-A2'])
        self.assertEqual(self.client.get('/api/card/2').get_json()['wzor_numer'], 'A2')
        # Aktualizacja starym formatem żądania zachowuje pola dodane później.
        self.assertEqual(self.client.put('/api/card/1', json=self.edit).status_code, 200)
        saved = self.client.get('/api/card/1').get_json()
        self.assertEqual((saved['wydanie_naklad'], saved['cenzura_numer'], saved['wzor_numer']),
                         (1000, 'D1', 'A2'))

    def test_thumbnail_cache_concurrency_refresh_and_missing_image(self):
        def read_thumbnail():
            with server.app.test_client() as client, client.get('/images/1_mini.jpg') as response:
                self.assertEqual(response.status_code, 200)
                return response.data

        with ThreadPoolExecutor(max_workers=4) as pool:
            images = list(pool.map(lambda _: read_thumbnail(), range(4)))
        self.assertTrue(all(image == images[0] for image in images))
        self.assertEqual(len(list(self.thumbs.iterdir())), 1)
        with Image.open(io.BytesIO(images[0])) as image:
            self.assertEqual(image.size, (120, 72))
        replacement = self.images / 'replacement.jpg'
        with Image.new('RGB', (144, 240), 'orange') as image:
            image.save(replacement)
        os.replace(replacement, self.images / '1.jpg')
        with Image.open(io.BytesIO(read_thumbnail())) as image:
            self.assertEqual(image.size, (72, 120))
        (self.images / '1.jpg').unlink()
        self.assertEqual(self.client.get('/images/1_mini.jpg').status_code, 404)
        with self.client.get('/icons/icons8-login-32.png') as response:
            self.assertEqual(response.status_code, 200)
