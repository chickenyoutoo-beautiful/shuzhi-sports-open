import os
import tempfile
import unittest

import shuzhi_runs as RUNS


class TestRuns(unittest.TestCase):
    def test_store_lifecycle(self):
        fd, path = tempfile.mkstemp(prefix='sz_test_runs_', suffix='.json')
        os.close(fd)
        os.unlink(path)
        try:
            store = RUNS.RunLedger(path=path)
            rec = store.open_run(account='20260001', campus='main', venue='主校区运动场', target_km=2.0)
            self.assertTrue(rec['run_id'])
            store.heartbeat(rec['run_id'], km=1.2, app_km=1.18, force=True)
            done = store.close(rec['run_id'], reason='target_reached', outcome='completed', km=2.05)
            self.assertEqual(done['outcome'], 'completed')
            items = store.list(limit=10)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]['run_id'], rec['run_id'])
        finally:
            for suf in ('', '.bak', '.tmp'):
                if os.path.exists(path + suf):
                    os.unlink(path + suf)

    def test_session_expired_detection(self):
        expired, _ = RUNS.is_session_expired_payload({'statusCode': -3, 'message': '登录已失效'})
        self.assertTrue(expired)
        ok, _ = RUNS.is_session_expired_payload({'statusCode': 1, 'obj': {}})
        self.assertFalse(ok)

    def test_safe_base_url_blocks_ssrf_and_allows_generic_https(self):
        self.assertFalse(RUNS.AppClient._safe_base_url('http://127.0.0.1:8080/app', resolve_dns=False))
        self.assertFalse(RUNS.AppClient._safe_base_url('https://localhost/app', resolve_dns=False))
        self.assertFalse(RUNS.AppClient._safe_base_url('https://192.168.1.1/app', resolve_dns=False))
        self.assertTrue(RUNS.AppClient._safe_base_url('https://ty.example.edu.cn/app', resolve_dns=False))


if __name__ == '__main__':
    unittest.main()
