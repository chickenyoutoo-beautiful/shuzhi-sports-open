import json
import threading
import unittest
import urllib.request

from shuzhi_profile import SchoolProfile
from shuzhi_server import create_server


class _FakeWatcher:
    def snapshot(self, limit=400):
        return {'points': [[39.9087, 116.3975, 2.0, 1.0]], 'distance': 123.4, 'speed': 2.0, 'alive': True}


class _FakeRuns:
    def list(self, limit=50):
        return []

    def summary(self, days=30):
        return {'total': 0}


class _FakeRunner:
    def __init__(self):
        self.profile = SchoolProfile(data={'school_name': '单元测试大学', 'app': {'pkg': 'uni.UNITEST99'}})
        self.pkg = self.profile.pkg
        self.serial = '127.0.0.1:16384'
        self.state = 'HOME'
        self.campus_key = self.profile.default_campus
        self.venue = self.profile.campus_info(self.campus_key)['venue']
        self.route_params = self.profile.campus_fill_params({})
        self.track = _FakeWatcher()
        self.runs = _FakeRuns()

    def status_cached(self):
        return {'ok': True, 'state': self.state, 'adb_ok': True, 'pkg': self.pkg}

    def reload_profile(self):
        return self.profile.public_config()

    def lsposed_status(self):
        return {'ok': True, 'hooked': True}

    def set_campus(self, campus_key='', venue=''):
        return {'ok': True, 'campus': campus_key or self.campus_key, 'venue': self.venue, 'params': self.route_params}

    def track_apply(self, params):
        return {'ok': True, 'applied': True, 'count': 100}

    def track_speed(self, spd):
        return {'ok': True, 'speed': float(spd)}

    def set_stop_km(self, km):
        return {'ok': True, 'stop_km': float(km)}

    def start_run(self, venue=None):
        self.state = 'RUNNING'
        return {'ok': True, 'state': self.state}

    def finish_run(self, reason='manual'):
        self.state = 'HOME'
        return {'ok': True, 'state': self.state, 'reason': reason}

    def close(self):
        pass


class TestStandaloneServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = _FakeRunner()
        cls.srv, _ = create_server('127.0.0.1', 0, runner=cls.runner)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _req(self, path, method='GET', body=None):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        headers = {'Content-Type': 'application/json'} if data is not None else {}
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()

    def test_health_config_and_pages(self):
        code, raw = self._req('/health')
        self.assertEqual(code, 200)
        j = json.loads(raw)
        self.assertTrue(j['ok'])
        self.assertEqual(j['pkg'], 'uni.UNITEST99')

        code, raw = self._req('/api/config')
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)['config']['school_name'], '单元测试大学')

        code, html = self._req('/')
        self.assertEqual(code, 200)
        self.assertIn('单模拟器自用控制台', html.decode('utf-8'))

        code, html2 = self._req('/tracker.html')
        self.assertEqual(code, 200)
        self.assertIn('leaflet', html2.decode('utf-8').lower())

    def test_run_and_sim_endpoints(self):
        code, raw = self._req('/sim/apply', 'POST', {'params': {'mode': 'stadium'}})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw)['applied'])

        code, raw = self._req('/sim/speed', 'POST', {'speed': 2.3})
        self.assertEqual(json.loads(raw)['speed'], 2.3)

        code, raw = self._req('/run/start', 'POST', {})
        self.assertEqual(json.loads(raw)['state'], 'RUNNING')

        code, raw = self._req('/run/finish', 'POST', {'reason': 'manual'})
        self.assertEqual(json.loads(raw)['state'], 'HOME')


if __name__ == '__main__':
    unittest.main()
