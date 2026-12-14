# -*- coding: utf-8 -*-
"""学校与 App 适配配置统一加载器（school_profile.json）。

所有与具体高校绑定的信息（包名、UniApp ID、平台域名、校区/场地/围栏、
页面路由、UI 关键字、点击坐标、视觉阈值、锻炼时段、模拟器路径）都集中在这里，
方便分支开发者通过修改单个 JSON 文件适配其他学校的《数智体育》软件。
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
from datetime import datetime

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PROFILE_PATH = (
    os.environ.get('SHUZHI_PROFILE_FILE')
    or os.path.join(ROOT_DIR, 'school_profile.json')
)
EXAMPLE_PROFILE_PATH = os.path.join(ROOT_DIR, 'school_profile.example.json')

DEFAULT_PROFILE = {
    'version': '1.0',
    'school_name': '未配置学校（请复制 school_profile.example.json 为 school_profile.json）',
    'app': {
        'pkg': 'uni.UNIEXAMPLE',
        'uni_appid': '',
        'activity': 'io.dcloud.PandoraEntry',
    },
    'api': {
        'base_url': '',
        'prefix': '/tyapi/mobile',
        'valid_min_km': 1.5,
    },
    'pages': {
        'home': 'pages/index',
        'login': 'pages/login',
        'exercise': 'pages/student/exercise/index',
        'map': 'pages/map/map',
    },
    'texts': {
        'exercise_entry': '课外锻炼',
        'exercise_ready': '点击一项运动',
        'venue_list_hint': '运动场',
        'place_confirm_title': '请确定您的跑步地点',
        'notice_title': '锻炼须知',
        'face_keywords': ['人脸', '刷脸', '签到', '身份'],
        'out_of_window': '请在规定锻炼时段',
        'session_expired': '登录信息已过期',
        'emulator_blocked': '应用不能运行到模拟器',
    },
    'coords': {
        'go_btn': [540, 1795],
        'login_submit': [540, 1062],
        'agree_checkbox': [286, 1732],
        'exercise_entry': [195, 660],
        'run_entry': [70, 226],
        'venue_item': [540, 1729],
        'venue_item2': [540, 1806],
        'venue_ok': [1028, 1500],
        'place_ok': [775, 1146],
        'place_reselect': [306, 1146],
        'notice_ok': [726, 1646],
        'face_dismiss': [540, 1118],
        'gate_modal_ok': [540, 1186],
        'pause_btn': [540, 1795],
        'stop_btn': [620, 1764],
        'dialog_ok': [778, 1058],
        'net_dialog_ok': [843, 1046],
        'dialog_cancel': [294, 1058],
        'cancel_btn': [944, 1046],
        'ok_btn': [812, 1046],
    },
    'thresholds': {
        'go_yellow': {'r_min': 200, 'g_min': 120, 'g_max': 215, 'b_max': 90},
        'go_min_pixels': 80,
        'go_scan_pixels': 200,
        'timer_diff': 0.0012,
        'timer_diff_max': 0.25,
        'timer_diff_strong': 0.004,
        'modal_out_of_window': [0.22, 0.45],
        'modal_need_face': [0.08, 0.22],
        'white_ratio': 0.45,
        'face_timeout': 8.0,
    },
    'default_campus': 'main',
    'campuses': {
        'main': {
            'key': 'main',
            'label': '主校区操场',
            'short': '主校区',
            'venue': '主校区运动场',
            'venue_id': 1,
            'event_id': 1,
            'center': [39.908700, 116.397500],
            'default_route': {
                'mode': 'stadium',
                'a': 84,
                'b': 38,
                'rot': 0,
                'irr': 0.06,
                'laps': 6,
                'spd': 2.1,
                'vary': 0.14,
                'cadence': 170,
            },
            'fence': [],
        },
    },
    'exercise_windows': [['06:00', '22:30']],
    'semester': {'start': '', 'end': ''},
    'runtime': {
        'serial': '127.0.0.1:16384',
        'mumu_index': 0,
        'mumu_manager': '',
        'profile_dir': '/sdcard/shuzhi_profiles',
        'status_cache_ttl': 1.2,
    },
}


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    if not isinstance(override, dict):
        return out
    for k, v in override.items():
        if k == 'campuses' and isinstance(v, dict) and v:
            # 校区列表以用户配置为主，不混入占位主校区
            out[k] = copy.deepcopy(v)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def derive_uni_appid(pkg, explicit=''):
    """从包名推断 UniApp 内部 ID（例如 uni.UNIABCDEF -> __UNI__ABCDEF）。"""
    ex = str(explicit or '').strip()
    if ex:
        return ex
    p = str(pkg or '').strip()
    m = re.match(r'^uni\.UNI([A-Za-z0-9_]+)$', p)
    if m:
        return '__UNI__' + m.group(1)
    return ''


def detect_mumu_manager(configured=''):
    """自动探测常见 MuMu 模拟器 MuMuManager.exe 路径。"""
    c = str(configured or os.environ.get('SHUZHI_MUMU_MANAGER') or '').strip()
    if c:
        return c
    if os.name != 'nt':
        return ''
    candidates = []
    for drive in ('C:', 'D:', 'E:', 'F:', 'G:'):
        candidates.extend([
            os.path.join(drive, os.sep, 'Program Files', 'Netease', 'MuMu', 'nx_main', 'MuMuManager.exe'),
            os.path.join(drive, os.sep, 'Program Files', 'Netease', 'MuMuPlayer-12.0', 'shell', 'MuMuManager.exe'),
            os.path.join(drive, os.sep, 'Program Files', 'Netease', 'MuMuPlayerGlobal-12.0', 'shell', 'MuMuManager.exe'),
            os.path.join(drive, os.sep, 'MuMu', 'nx_main', 'MuMuManager.exe'),
        ])
    for p in candidates:
        if os.path.exists(p):
            return p
    return ''


class SchoolProfile:
    """加载并封装单个学校的全部适配配置。"""

    def __init__(self, path=None, data=None):
        self.path = path or DEFAULT_PROFILE_PATH
        raw = data
        if raw is None:
            for cand in (self.path, EXAMPLE_PROFILE_PATH):
                if cand and os.path.exists(cand):
                    with open(cand, 'r', encoding='utf-8') as f:
                        raw = json.load(f)
                    self.loaded_from = cand
                    break
            else:
                raw = {}
                self.loaded_from = ''
        else:
            self.loaded_from = '<memory>'

        self.raw = _deep_merge(DEFAULT_PROFILE, raw)
        self._normalize()

    def _normalize(self):
        app = self.raw['app']
        if os.environ.get('SHUZHI_PKG'):
            app['pkg'] = os.environ['SHUZHI_PKG'].strip()
        app['pkg'] = str(app.get('pkg') or 'uni.UNIEXAMPLE').strip()
        app['uni_appid'] = derive_uni_appid(app['pkg'], app.get('uni_appid'))
        app['activity'] = str(app.get('activity') or 'io.dcloud.PandoraEntry').strip()

        rt = self.raw['runtime']
        if os.environ.get('SHUZHI_SERIAL'):
            rt['serial'] = os.environ['SHUZHI_SERIAL'].strip()
        if os.environ.get('SHUZHI_MUMU_INDEX'):
            try:
                rt['mumu_index'] = int(os.environ['SHUZHI_MUMU_INDEX'])
            except Exception:
                pass
        rt['mumu_manager'] = detect_mumu_manager(rt.get('mumu_manager'))

        # 规范化校区表
        norm_campuses = {}
        raw_campuses = self.raw.get('campuses') or {}
        if isinstance(raw_campuses, list):
            for idx, item in enumerate(raw_campuses):
                if not isinstance(item, dict):
                    continue
                k = str(item.get('key') or f'campus_{idx + 1}').strip()
                norm_campuses[k] = self._norm_campus(k, item)
        elif isinstance(raw_campuses, dict):
            for k, item in raw_campuses.items():
                if not isinstance(item, dict):
                    continue
                key = str(item.get('key') or k).strip()
                norm_campuses[key] = self._norm_campus(key, item)
        if not norm_campuses:
            norm_campuses['main'] = self._norm_campus('main', DEFAULT_PROFILE['campuses']['main'])
        self.raw['campuses'] = norm_campuses

        dc = str(self.raw.get('default_campus') or '').strip()
        if dc not in norm_campuses:
            dc = next(iter(norm_campuses.keys()))
        self.raw['default_campus'] = dc

    @staticmethod
    def _norm_campus(key, item):
        c = copy.deepcopy(item)
        c['key'] = key
        c['label'] = str(c.get('label') or c.get('venue') or key)
        c['short'] = str(c.get('short') or c['label'][:4])
        c['venue'] = str(c.get('venue') or c['label'])
        try:
            c['venue_id'] = int(c.get('venue_id') or 0)
        except Exception:
            c['venue_id'] = 0
        try:
            c['event_id'] = int(c.get('event_id') or 1)
        except Exception:
            c['event_id'] = 1
        ctr = c.get('center')
        if not (isinstance(ctr, (list, tuple)) and len(ctr) >= 2):
            ctr = [39.908700, 116.397500]
        c['center'] = [float(ctr[0]), float(ctr[1])]
        dr = dict(DEFAULT_PROFILE['campuses']['main']['default_route'])
        if isinstance(c.get('default_route'), dict):
            dr.update(c['default_route'])
        dr['center'] = list(c['center'])
        dr['campus'] = key
        c['default_route'] = dr
        fence = []
        for pt in (c.get('fence') or []):
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                try:
                    fence.append([float(pt[0]), float(pt[1])])
                except Exception:
                    pass
        c['fence'] = fence
        return c

    # ---- 快捷属性 ----
    @property
    def school_name(self):
        return str(self.raw.get('school_name') or '')

    @property
    def pkg(self):
        return self.raw['app']['pkg']

    @property
    def uni_appid(self):
        return self.raw['app']['uni_appid']

    @property
    def activity(self):
        return self.raw['app']['activity']

    @property
    def api_base_url(self):
        return str(self.raw['api'].get('base_url') or '').strip().rstrip('/')

    @property
    def api_prefix(self):
        p = str(self.raw['api'].get('prefix') or '/tyapi/mobile').strip()
        if p and not p.startswith('/'):
            p = '/' + p
        return p.rstrip('/')

    @property
    def valid_min_km(self):
        try:
            return float(self.raw['api'].get('valid_min_km', 1.5))
        except Exception:
            return 1.5

    @property
    def pages(self):
        return self.raw['pages']

    @property
    def texts(self):
        return self.raw['texts']

    @property
    def coords(self):
        return self.raw['coords']

    @property
    def thresholds(self):
        return self.raw['thresholds']

    @property
    def campuses(self):
        return self.raw['campuses']

    @property
    def campus_order(self):
        return list(self.raw['campuses'].keys())

    @property
    def default_campus(self):
        return self.raw['default_campus']

    @property
    def runtime(self):
        return self.raw['runtime']

    @property
    def dc_storage_path(self):
        return '/data/data/%s/databases/DCStorage' % self.pkg

    @property
    def rundata_path(self):
        if self.uni_appid:
            return '/storage/emulated/0/Android/data/%s/apps/%s/doc/rundata.db' % (
                self.pkg, self.uni_appid
            )
        return ''

    @property
    def app_service_js_path(self):
        if self.uni_appid:
            return '/data/data/%s/files/apps/%s/www/app-service.js' % (
                self.pkg, self.uni_appid
            )
        return ''

    @property
    def track_on_path(self):
        return '/data/data/%s/files/track_on' % self.pkg

    @property
    def track_cfg_path(self):
        return '/data/data/%s/files/track.txt' % self.pkg

    def coord(self, name, fallback=(540, 960)):
        v = self.coords.get(name)
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            return int(v[0]), int(v[1])
        return int(fallback[0]), int(fallback[1])

    def campus_info(self, key=None):
        k = str(key or '').strip()
        if k in self.campuses:
            return self.campuses[k]
        return self.campuses[self.default_campus]

    def campus_by_venue(self, venue='', venue_id=None):
        if venue_id not in (None, ''):
            try:
                vid = int(venue_id)
                for k, c in self.campuses.items():
                    if int(c.get('venue_id') or 0) == vid:
                        return k
            except Exception:
                pass
        v = str(venue or '').strip()
        if not v:
            return ''
        if v in self.campuses:
            return v
        for k, c in self.campuses.items():
            if v == c['venue'] or v == c['label'] or v == c['short']:
                return k
        for k, c in self.campuses.items():
            if (c['short'] and c['short'] in v) or (c['venue'] and c['venue'] in v):
                return k
        return ''

    def campus_of_params(self, params):
        if not isinstance(params, dict):
            return ''
        ck = str(params.get('campus') or '').strip()
        if ck in self.campuses:
            return ck
        ctr = params.get('center')
        if isinstance(ctr, (list, tuple)) and len(ctr) >= 2:
            try:
                lat, lng = float(ctr[0]), float(ctr[1])
                best_k, best_d = '', 1e18
                for k, c in self.campuses.items():
                    d = _dist_m(lat, lng, c['center'][0], c['center'][1])
                    if d < best_d:
                        best_d, best_k = d, k
                if best_k and best_d < 3000.0:
                    return best_k
            except Exception:
                pass
        return ''

    def campus_fill_params(self, params, campus_key=None):
        p = dict(params or {})
        ck = campus_key or self.campus_of_params(p) or self.default_campus
        c = self.campus_info(ck)
        p['campus'] = c['key']
        if not p.get('center'):
            p['center'] = list(c['center'])
        if c.get('fence') and not p.get('fence'):
            p['fence'] = [list(pt) for pt in c['fence']]
        for k, v in c['default_route'].items():
            p.setdefault(k, copy.deepcopy(v))
        return p

    def route_outside_fence_count(self, pts, campus_key=None):
        """统计轨迹点中落在校区围栏之外的点数。"""
        c = self.campus_info(campus_key)
        fence = c.get('fence') or []
        if not pts or len(fence) < 3:
            return 0
        lat0, lng0 = c['center']
        mlat = 111320.0
        mlon = max(1e-3, 111320.0 * math.cos(math.radians(lat0)))
        poly = [((la - lat0) * mlat, (ln - lng0) * mlon) for la, ln in fence]
        out = 0
        for la, ln in pts:
            if not _point_in_poly(((la - lat0) * mlat, (ln - lng0) * mlon), poly):
                out += 1
        return out

    def window_info(self, now=None):
        """检查当前是否在配置的锻炼时段与学期时间窗内。"""
        dt = now or datetime.now()
        sem = self.raw.get('semester') or {}
        for field, label in (('start', '尚未开学'), ('end', '本学期锻炼已截止')):
            s = str(sem.get(field) or '').strip()
            if not s:
                continue
            try:
                bound = datetime.strptime(s, '%Y-%m-%d %H:%M:%S')
            except Exception:
                try:
                    bound = datetime.strptime(s, '%Y-%m-%d %H:%M')
                except Exception:
                    continue
            if field == 'start' and dt < bound:
                return {'in_window': False, 'term_ended': False, 'service_paused': True,
                        'pause_reason': f'{label}（开始时间：{s}）', 'windows': [], 'next': s}
            if field == 'end' and dt > bound:
                return {'in_window': False, 'term_ended': True, 'service_paused': True,
                        'pause_reason': f'{label}（截止时间：{s}）', 'windows': [], 'next': ''}

        wins = self.raw.get('exercise_windows') or []
        if not wins:
            return {'in_window': True, 'term_ended': False, 'service_paused': False,
                    'windows': ['全天'], 'next': ''}

        cur_hm = dt.strftime('%H:%M')
        labels = []
        next_open = ''
        for pair in wins:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            s, e = str(pair[0]).strip(), str(pair[1]).strip()
            labels.append(f'{s}-{e}')
            if s <= cur_hm <= e:
                return {'in_window': True, 'term_ended': False, 'service_paused': False,
                        'windows': labels, 'next': ''}
            if not next_open and cur_hm < s:
                next_open = s
        if not next_open and wins:
            next_open = '次日 ' + str(wins[0][0])
        return {'in_window': False, 'term_ended': False, 'service_paused': False,
                'windows': labels, 'next': next_open}

    def public_config(self):
        """暴露给前端页面的非敏感学校配置。"""
        return {
            'school_name': self.school_name,
            'pkg': self.pkg,
            'uni_appid': self.uni_appid,
            'valid_min_km': self.valid_min_km,
            'default_campus': self.default_campus,
            'campus_order': self.campus_order,
            'campuses': self.campuses,
            'serial': self.runtime.get('serial') or '127.0.0.1:16384',
            'mumu_index': int(self.runtime.get('mumu_index') or 0),
            'loaded_from': os.path.basename(self.loaded_from) if self.loaded_from else '',
        }


def _dist_m(lat1, lng1, lat2, lng2):
    mlat = 111320.0
    mlon = 111320.0 * math.cos(math.radians((lat1 + lat2) * 0.5))
    return math.hypot((lat2 - lat1) * mlat, (lng2 - lng1) * mlon)


def _point_in_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


_ACTIVE_PROFILE = None


def get_profile(reload=False):
    global _ACTIVE_PROFILE
    if _ACTIVE_PROFILE is None or reload:
        _ACTIVE_PROFILE = SchoolProfile()
    return _ACTIVE_PROFILE
