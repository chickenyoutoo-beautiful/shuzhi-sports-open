import unittest
from datetime import datetime

from shuzhi_profile import SchoolProfile, derive_uni_appid


class TestSchoolProfile(unittest.TestCase):
    def test_derive_uni_appid(self):
        self.assertEqual(derive_uni_appid('uni.UNIABCDEF1'), '__UNI__ABCDEF1')
        self.assertEqual(derive_uni_appid('uni.UNIABCDEF1', '__UNI__CUSTOM'), '__UNI__CUSTOM')
        self.assertEqual(derive_uni_appid('com.example.sports'), '')

    def test_custom_school_campuses_and_fence(self):
        data = {
            'school_name': '测试大学',
            'app': {'pkg': 'uni.UNITEST01'},
            'api': {'base_url': 'https://ty.test.edu.cn/app', 'valid_min_km': 2.0},
            'default_campus': 'north',
            'campuses': {
                'north': {
                    'label': '北校区操场',
                    'short': '北校',
                    'venue': '北校区田径场',
                    'venue_id': 11,
                    'center': [31.2000, 121.4000],
                    'fence': [
                        [31.1990, 121.3990],
                        [31.1990, 121.4010],
                        [31.2010, 121.4010],
                        [31.2010, 121.3990],
                    ],
                },
                'south': {
                    'label': '南校区操场',
                    'short': '南校',
                    'venue': '南校区运动场',
                    'venue_id': 22,
                    'center': [31.1000, 121.3000],
                    'fence': [],
                },
            },
            'exercise_windows': [['06:30', '22:00']],
        }
        p = SchoolProfile(data=data)
        self.assertEqual(p.pkg, 'uni.UNITEST01')
        self.assertEqual(p.uni_appid, '__UNI__TEST01')
        self.assertEqual(p.valid_min_km, 2.0)
        self.assertEqual(p.campus_by_venue(venue='南校区运动场'), 'south')
        self.assertEqual(p.campus_by_venue(venue_id=11), 'north')
        self.assertEqual(p.route_outside_fence_count([[31.2000, 121.4000]], 'north'), 0)
        self.assertEqual(p.route_outside_fence_count([[31.2500, 121.4500]], 'north'), 1)

        w_in = p.window_info(datetime(2026, 10, 1, 8, 0, 0))
        self.assertTrue(w_in['in_window'])
        w_out = p.window_info(datetime(2026, 10, 1, 23, 0, 0))
        self.assertFalse(w_out['in_window'])


if __name__ == '__main__':
    unittest.main()
