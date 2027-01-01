import sqlite3
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import map_data
import server
from demo_data import create_demo_data
from export_schema import export_schema


class MapTestCase(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory())) / 'demo'
        create_demo_data(root)
        self.database = root / 'instance' / 'pocztowki.db'
        stack.enter_context(patch.multiple(server, DATABASE=self.database, admins={'admin'}))
        stack.enter_context(patch.dict(server.app.config, TESTING=True, SECRET_KEY='test-only'))
        self.client = server.app.test_client()
        self.east = dict(lat=51, lon=22, opis=' Wieża ', azymut=90, kat=45, zasieg=200)
        self.other = dict(lat=51.01, lon=22.01)


class MapAvailabilityTest(MapTestCase):
    def test_map_unavailable_does_not_break_catalogue(self):
        with patch.object(map_data, 'open_map', side_effect=map_data.SpatialiteUnavailable):
            with self.assertLogs(server.app.logger, level='ERROR'):
                self.assertEqual(self.client.get('/api/mapa').status_code, 503)
            self.assertEqual(self.client.get('/api/search?group=wzor').status_code, 200)


class PatternMapTest(MapTestCase):
    @classmethod
    def setUpClass(cls):
        with closing(sqlite3.connect(':memory:')) as db:
            try:
                db.enable_load_extension(True)
                db.load_extension('mod_spatialite')
            except (AttributeError, sqlite3.Error) as exc:
                raise unittest.SkipTest('Testy integracyjne wymagają mod_spatialite') from exc

    def login(self, sub='admin'):
        with self.client.session_transaction() as session:
            session['user'] = {'userinfo': {'sub': sub}}
        return self.client.get('/api/userdata.json').get_json()['user_id']

    def save(self, locations, ids=None):
        return self.client.put('/api/wzory/1/lokalizacje', json={
            'original_ids': ids or [], 'locations': locations,
        })

    def patterns(self, **filters):
        response = self.client.get('/api/mapa', query_string=filters)
        self.assertEqual(response.status_code, 200, response.data)
        return response.get_json()['patterns']

    def test_multiple_locations_per_pattern_and_indexes(self):
        self.assertEqual(self.patterns(), [])
        self.assertEqual(self.patterns(wzor_id=1)[0]['locations'], [])
        self.login()
        self.assertEqual(self.save([self.east, self.other]).status_code, 200)
        pattern, = self.patterns()
        self.assertEqual(pattern['awers_id'], 1)
        east, other = pattern['locations']
        self.assertEqual(east['opis'], 'Wieża')
        self.assertIsNone(other['azymut'])
        with closing(sqlite3.connect(self.database)) as db:
            map_data.open_map(db)
            self.assertEqual(db.execute("""
                SELECT X(punkt), Y(punkt), ST_Srid(punkt), ST_Srid(widok), ST_IsValid(widok)
                FROM wzor_geometria WHERE id = ?
            """, (east['id'],)).fetchone(), (22, 51, 4326, 4326, 1))
            for col in ('punkt', 'widok'):
                self.assertEqual(db.execute(
                    "SELECT CheckSpatialIndex('wzor_geometria', ?)", (col,)).fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM miasta').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wydanie').fetchone()[0], 12)

    def test_target_inside_cone_or_near_camera(self):
        self.login()
        self.assertEqual(self.save([self.east, self.other]).status_code, 200)
        points = self.patterns(lat=51, lon=22.001)[0]['locations']
        self.assertEqual([p['opis'] for p in points], ['Wieża'])
        self.assertEqual(self.patterns(lat=51, lon=21.999), [])
        self.assertEqual(self.patterns(lat=51, lon=22.005), [])
        self.assertEqual(self.patterns(lat=51, lon=21.999, promien=50), [])
        self.assertEqual(len(self.patterns(lat=51, lon=21.999, promien=200)[0]['locations']), 1)
        self.assertEqual(len(self.patterns(lat=51.01, lon=22.01, promien=50)[0]['locations']), 1)

    def test_filters_match_one_edition_and_do_not_duplicate_locations(self):
        self.login()
        self.save([self.east, self.other])
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wydanie SET wydanie_rok = 1940 WHERE wydanie_id = 2')
            db.execute('UPDATE wydanie SET wydanie_rok = 0 WHERE wydanie_id = 3')
        self.assertEqual(self.patterns(od=1941, do=1964), [])
        self.assertEqual(self.patterns(do=1939), [])
        self.assertEqual(self.patterns(autor_id=2), [])
        self.assertEqual(self.patterns(wydawca_id='2'), [])
        pattern, = self.patterns(q='WIEŻA', od=1940, do=1940, autor_id=1, wydawca_id='1')
        self.assertEqual(pattern['wydanie_id'], 2)
        self.assertEqual(len(pattern['locations']), 1)
        self.assertEqual(len(self.patterns(q='01-1')[0]['locations']), 2)

    def test_stale_and_invalid_updates_do_not_erase_locations(self):
        self.login()
        self.save([self.east])
        original = self.patterns()
        ids = [original[0]['locations'][0]['id']]
        for invalid in [dict(lat=91), dict(lon=-181), dict(azymut=-1), dict(kat=0),
                        dict(zasieg=50001), dict(opis='x' * 251), dict(lat=True)]:
            with self.subTest(invalid=invalid):
                self.assertEqual(self.save([self.other, self.east | invalid], ids).status_code, 400)
        self.assertEqual(self.save([], []).status_code, 409)
        self.assertEqual(self.patterns(), original)
        self.assertEqual(self.save([self.other], ids).status_code, 200)
        self.assertEqual(self.save([], ids).status_code, 409)
        new_id = self.patterns()[0]['locations'][0]['id']
        self.assertEqual(self.save([], [new_id]).status_code, 200)
        self.assertEqual(self.patterns(wzor_id=1)[0]['locations'], [])

    def test_source_manager_needs_all_editions(self):
        self.assertEqual(self.save([self.other]).status_code, 403)
        owner = self.login('owner')
        self.assertEqual(self.save([self.other]).status_code, 403)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE zrodla SET administrator_id = ? WHERE zrodlo_id = 1', (owner,))
            db.execute('UPDATE wydanie SET added_by = ? WHERE wzor_id = 1', (owner,))
        self.assertTrue(self.client.get('/api/mapa?wzor_id=1').get_json()['can_edit'])
        self.assertEqual(self.save([self.other]).status_code, 200)
        ids = [self.patterns()[0]['locations'][0]['id']]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('UPDATE wydanie SET added_by = NULL WHERE wydanie_id = 2')
        self.assertFalse(self.client.get('/api/mapa?wzor_id=1').get_json()['can_edit'])
        self.assertEqual(self.save([], ids).status_code, 403)
        self.login()
        self.assertEqual(self.save([], ids).status_code, 200)

    def test_invalid_queries(self):
        for query in ('lat=51', 'lat=NaN&lon=22', 'promien=200', 'lat=51&lon=22&promien=-1',
                      'od=2000&do=1990', 'od=x', 'wzor_id=-1'):
            with self.subTest(query=query):
                self.assertEqual(self.client.get('/api/mapa?' + query).status_code, 400)
        self.assertEqual(self.client.get('/api/mapa?wzor_id=123').status_code, 404)

    def test_schema_export_can_be_reloaded(self):
        self.patterns()
        path = self.database.with_suffix('.sql')
        export_schema(self.database, path)
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(path.read_text(encoding='utf-8'))
            map_data.open_map(db)
            self.assertEqual(map_data.map_rows(db), [])
