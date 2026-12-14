import unittest

from shuzhi_route import gen_route


class TestRouteGen(unittest.TestCase):
    def test_stadium_deterministic_vs_seeded(self):
        base = {'mode': 'stadium', 'a': 84, 'b': 38, 'rot': 15, 'laps': 3, 'center': [39.9087, 116.3975]}
        p1 = gen_route(base)
        p2 = gen_route(base)
        self.assertGreater(len(p1), 200)
        self.assertEqual(p1, p2)

        s1 = gen_route(dict(base, seed=101))
        s2 = gen_route(dict(base, seed=202))
        self.assertNotEqual(s1, s2)
        self.assertEqual(s1, gen_route(dict(base, seed=101)))

    def test_ellipse_rect_and_fence_modes(self):
        ctr = [31.2000, 121.4000]
        for mode in ('ellipse', 'rect'):
            pts = gen_route({'mode': mode, 'a': 70, 'b': 35, 'laps': 2, 'center': ctr})
            self.assertGreater(len(pts), 50)
        poly = [
            [31.1995, 121.3995],
            [31.1995, 121.4005],
            [31.2005, 121.4005],
            [31.2005, 121.3995],
        ]
        fpts = gen_route({'mode': 'fence', 'poly': poly, 'laps': 2, 'center': ctr})
        self.assertGreater(len(fpts), 50)


if __name__ == '__main__':
    unittest.main()
