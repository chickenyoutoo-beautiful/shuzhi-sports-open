# -*- coding: utf-8 -*-
"""单模拟器核心自动化引擎（shuzhi_core.py）。

职责：
1. Ui：基于 uiautomator2 + adb 的页面解析与点击（兼容 WebView/UniApp 节点）。
2. TrackWatcher：常驻读取 LSPosed 日志，实时采集轨迹点与模块里程。
3. SingleRunner：单台模拟器的完整自动化闭环：
   - 模拟器连接与 MuMu 自启动
   - LSPosed 注入检测与自愈、app-service.js 模拟器检测补丁
   - 登录 / 退出 / 切换账号 / 本机档案快速恢复
   - 校区切换、路线生成、定点/热重载、实时调速与波动
   - 开跑、刷脸检测（NetHook 优先 + 白卡/计时区兜底）、刷脸重试、暂停/继续、自动/手动结束
   - OCR 顶部里程校准与 shuzhi_runs 账本/平台成绩单对账
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import shlex
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque

try:
    import uiautomator2 as u2
except Exception:
    u2 = None

from shuzhi_profile import SchoolProfile, get_profile
from shuzhi_route import gen_route
import shuzhi_runs as RUNS

_NO_WIN = 0x08000000 if os.name == 'nt' else 0
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.environ.get('SHUZHI_STATE_FILE') or os.path.join(ROOT_DIR, 'shuzhi_state.json')
ADB = os.environ.get('SHUZHI_ADB') or 'adb'

_PW_RE = re.compile(
    r'(?i)\b(password|passwd|pwd|token|api_token|sysToken|auth_token|secret)\b'
    r'\s*["\']?\s*[:=]\s*["\']?([^"\'\s,}&]+)'
)


def scrub(text):
    """日志脱敏：避免密码/token 落盘或回显。"""
    try:
        return _PW_RE.sub(lambda m: '%s=***' % m.group(1), str(text))
    except Exception:
        return str(text)


def mask_account(acc):
    s = str(acc or '').strip()
    if len(s) <= 4:
        return s
    return s[:2] + '*' * (len(s) - 4) + s[-2:]


def _dist_m(lat1, lng1, lat2, lng2):
    mlat = 111320.0
    mlon = max(1e-3, 111320.0 * math.cos(math.radians((lat1 + lat2) * 0.5)))
    return math.hypot((lat2 - lat1) * mlat, (lng2 - lng1) * mlon)


# ---- 进程内事件环形缓冲 ----
_EVENTS = deque(maxlen=500)
_EVENT_LOCK = threading.Lock()
_EVENT_SEQ = 0


def emit(msg, level='info'):
    global _EVENT_SEQ
    clean = scrub(msg)
    with _EVENT_LOCK:
        _EVENT_SEQ += 1
        item = {
            'seq': _EVENT_SEQ,
            'ts': round(time.time(), 3),
            'level': level,
            'msg': clean,
        }
        _EVENTS.append(item)
    return item


def get_events(since=0, limit=120):
    with _EVENT_LOCK:
        items = [e for e in _EVENTS if e['seq'] > int(since or 0)]
        if limit and len(items) > int(limit):
            items = items[-int(limit):]
        return items, _EVENT_SEQ


# ---- 持久化轻量状态（仅本地路线参数与上次校区） ----
_STATE_LOCK = threading.Lock()


def load_state():
    with _STATE_LOCK:
        for p in (STATE_FILE, STATE_FILE + '.bak'):
            if os.path.exists(p):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                        if isinstance(d, dict):
                            return d
                except Exception:
                    continue
        return {}


def save_state(**patch):
    with _STATE_LOCK:
        cur = {}
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                    if isinstance(d, dict):
                        cur = d
            except Exception:
                cur = {}
        cur.update(patch)
        tmp = STATE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cur, f, ensure_ascii=False, indent=2)
        if os.path.exists(STATE_FILE):
            try:
                os.replace(STATE_FILE, STATE_FILE + '.bak')
            except Exception:
                pass
        os.replace(tmp, STATE_FILE)
        return cur


class UiError(RuntimeError):
    pass


class Ui:
    """uiautomator2 读页面层级 + adb 执行点击/输入（兼容 UniApp WebView）。"""

    def __init__(self, serial, adb=ADB):
        self.serial = serial
        self.adb = adb
        if u2 is None:
            raise UiError('未安装 uiautomator2，请运行 pip install -r requirements.txt')
        st = subprocess.run(
            [adb, '-s', serial, 'get-state'],
            capture_output=True, text=True, timeout=8,
            encoding='utf-8', errors='replace', creationflags=_NO_WIN,
        ).stdout.strip()
        if st != 'device':
            raise UiError('ADB 设备未就绪（%s）' % (st or 'offline'))
        last = None
        for _ in range(3):
            try:
                self.d = u2.connect(serial)
                break
            except Exception as e:
                last = e
                time.sleep(1.5)
        else:
            raise UiError('uiautomator2 连接失败: %s' % last)

    def shell(self, *args, timeout=25):
        cmd = [self.adb, '-s', self.serial, 'shell'] + [str(a) for a in args]
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            encoding='utf-8', errors='replace', creationflags=_NO_WIN,
        )

    def tap(self, x, y, wait=1.2):
        self.shell('input', 'tap', int(x), int(y))
        if wait:
            time.sleep(wait)

    def long_press(self, x, y, ms=1400, wait=1.2):
        self.shell('input', 'swipe', int(x), int(y), int(x), int(y), int(ms))
        if wait:
            time.sleep(wait)
        return True

    def key(self, code, wait=1.0):
        self.shell('input', 'keyevent', code)
        if wait:
            time.sleep(wait)

    def input_text(self, text):
        # 优先 uiautomator2 set_text / send_keys，兜底 adb input text
        try:
            self.d.send_keys(str(text), clear=True)
            return True
        except Exception:
            safe = str(text).replace(' ', '%s')
            self.shell('input', 'text', safe)
            return True

    def nodes(self):
        try:
            xml = self.d.dump_hierarchy()
            root = ET.fromstring(xml)
        except Exception:
            return []
        out = []
        for n in root.iter('node'):
            out.append({
                'text': n.get('text', '') or '',
                'desc': n.get('content-desc', '') or '',
                'cls': n.get('class', '') or '',
                'bounds': n.get('bounds', '') or '',
                'clickable': n.get('clickable') == 'true',
                'focused': n.get('focused') == 'true',
            })
        return out

    def texts(self):
        return [n['text'] for n in self.nodes() if n['text']]

    def page(self):
        for t in self.texts():
            if t.startswith('pages/'):
                return t
        return ''

    @staticmethod
    def parse_bounds(bounds):
        m = re.match(r'\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]', bounds or '')
        if not m:
            return None
        return tuple(map(int, m.groups()))

    @classmethod
    def center(cls, node):
        b = cls.parse_bounds(node.get('bounds'))
        if not b:
            return None
        return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2

    def wait_text(self, needle, timeout=15, interval=0.5):
        end = time.time() + timeout
        while time.time() < end:
            for n in self.nodes():
                if needle in n['text'] or needle in n['desc']:
                    return n
            time.sleep(interval)
        return None

    def wait_text_visible(self, needle, timeout=15, interval=0.5, y_min=None, y_max=None):
        end = time.time() + timeout
        while time.time() < end:
            for n in self.nodes():
                if needle not in n['text'] and needle not in n['desc']:
                    continue
                b = self.parse_bounds(n['bounds'])
                if not b:
                    continue
                x1, y1, x2, y2 = b
                if x2 - x1 <= 2 or y2 - y1 <= 2:
                    continue
                if x2 <= 0 or y2 <= 0 or x1 >= 1080 or y1 >= 1920:
                    continue
                cy = (y1 + y2) // 2
                if y_min is not None and cy < y_min:
                    continue
                if y_max is not None and cy > y_max:
                    continue
                return n
            time.sleep(interval)
        return None

    def tap_text(self, needle, wait=1.5, timeout=0, lowest=False):
        if timeout:
            self.wait_text(needle, timeout=timeout)
        hits = []
        for n in self.nodes():
            if needle in n['text'] or needle in n['desc']:
                c = self.center(n)
                if c:
                    hits.append(c)
        if not hits:
            return False
        x, y = max(hits, key=lambda p: p[1]) if lowest else hits[0]
        self.tap(x, y, wait=wait)
        return True

    def tap_text_visible(self, needle, wait=1.5, timeout=0, lowest=False, y_min=None, y_max=None):
        if timeout:
            self.wait_text_visible(needle, timeout=timeout, y_min=y_min, y_max=y_max)
        hits = []
        for n in self.nodes():
            if needle not in n['text'] and needle not in n['desc']:
                continue
            b = self.parse_bounds(n['bounds'])
            if not b:
                continue
            x1, y1, x2, y2 = b
            if x2 - x1 <= 2 or y2 - y1 <= 2:
                continue
            if x2 <= 0 or y2 <= 0 or x1 >= 1080 or y1 >= 1920:
                continue
            cy = (y1 + y2) // 2
            if y_min is not None and cy < y_min:
                continue
            if y_max is not None and cy > y_max:
                continue
            hits.append(((x1 + x2) // 2, cy))
        if not hits:
            return False
        x, y = max(hits, key=lambda p: p[1]) if lowest else hits[0]
        self.tap(x, y, wait=wait)
        return True


class TrackWatcher(threading.Thread):
    """常驻读取 LSPosed 日志，实时统计轨迹点、速度与模块自报里程。"""

    RE = re.compile(r'track#(\d+) -> (-?\d+\.\d+),(-?\d+\.\d+) v=([\d.]+)')

    def __init__(self, serial, adb=ADB):
        super().__init__(daemon=True)
        self.serial = serial
        self.adb = adb
        self.lock = threading.Lock()
        self.points = []
        self.distance = 0.0
        self.module_m = 0.0
        self.module_ts = 0.0
        self.mode = ''
        self.stop_flag = False
        self.last_ts = 0.0
        self.run_t0 = 0.0
        self.run_speed = 0.0
        self._proc = None
        self._fails = 0
        self.last_error = ''

    def run(self):
        while not self.stop_flag:
            proc = None
            t0 = time.time()
            got = 0
            try:
                proc = subprocess.Popen(
                    [self.adb, '-s', self.serial, 'logcat', '-T', '1', '-s', 'LSPosedFramework:I'],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, bufsize=1, encoding='utf-8', errors='replace',
                    creationflags=_NO_WIN,
                )
                self._proc = proc
                for line in proc.stdout:
                    got += 1
                    self._feed(line)
                    if self.stop_flag:
                        break
            except Exception as e:
                self._fails += 1
                self.last_error = str(e)
            finally:
                self._proc = None
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            if self.stop_flag:
                break
            if got > 0 or (time.time() - t0) > 10.0:
                self._fails = 0
            else:
                self._fails = min(15, self._fails + 1)
            wait_s = min(30.0, 2.0 + self._fails * 2.0)
            end_w = time.time() + wait_s
            while not self.stop_flag and time.time() < end_w:
                time.sleep(0.5)

    def stop(self):
        self.stop_flag = True
        p = self._proc
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass
        if self.is_alive():
            try:
                self.join(timeout=2.5)
            except Exception:
                pass

    def _feed(self, line):
        if 'cfg loaded' in line:
            with self.lock:
                self.mode = line.split('cfg loaded:')[-1].strip()[:80]
                self.points = []
                self.distance = 0.0
                self.module_m = 0.0
                self.module_ts = 0.0
                self.last_ts = 0.0
            return
        if 'cfg: status ->' in line:
            m = re.search(r'dist=([0-9.]+)', line)
            if m:
                with self.lock:
                    try:
                        self.module_m = float(m.group(1))
                        self.module_ts = time.time()
                    except Exception:
                        pass
            return
        m = self.RE.search(line)
        if not m:
            return
        lat, lng, v = float(m.group(2)), float(m.group(3)), float(m.group(4))
        now = time.time()
        with self.lock:
            if self.points:
                plat, plng = self.points[-1][0], self.points[-1][1]
                d = _dist_m(plat, plng, lat, lng)
                if d > 120.0:
                    return
                if d < 0.3:
                    self.points[-1] = (lat, lng, v, now)
                    self.last_ts = now
                    return
                self.distance += d
            self.points.append((lat, lng, v, now))
            if len(self.points) > 20000:
                self.points = self.points[-20000:]
            self.last_ts = now

    def mark_start(self, ts=None, speed=None):
        with self.lock:
            self.run_t0 = float(ts or time.time())
            if speed is not None:
                self.run_speed = float(speed)
            self.distance = 0.0
            self.module_m = 0.0
            self.module_ts = 0.0

    def clear(self):
        with self.lock:
            self.points = []
            self.distance = 0.0
            self.module_m = 0.0
            self.module_ts = 0.0
            self.last_ts = 0.0

    def snapshot(self, limit=400):
        with self.lock:
            pts = self.points[-int(limit):] if limit else list(self.points)
            dist = self.module_m if self.module_m > 0 else self.distance
            v = pts[-1][2] if pts else 0.0
            return {
                'points': [[p[0], p[1], p[2], p[3]] for p in pts],
                'total_points': len(self.points),
                'distance': round(dist, 2),
                'raw_distance': round(self.distance, 2),
                'module_m': round(self.module_m, 2),
                'speed': round(v, 3),
                'mode': self.mode,
                'last_ts': self.last_ts,
                'alive': self.is_alive() and not self.stop_flag,
            }


class SingleRunner:
    """单模拟器主控制器：封装登录、轨迹、开跑、刷脸、暂停/继续、结束与对账。"""

    SIM_RAW = 'plus.navigator.isSimulator()&&"HarmonyOS"!=s.romName&&'

    def __init__(self, profile: SchoolProfile | None = None, serial=None, mumu_index=None, adb=ADB):
        self.profile = profile or get_profile()
        self.adb = adb
        self.serial = serial or self.profile.runtime.get('serial') or '127.0.0.1:16384'
        self.mumu_index = int(
            self.profile.runtime.get('mumu_index', 0) if mumu_index is None else mumu_index
        )
        self.lock = threading.RLock()
        self._ui = None
        self._app_client = None

        self.state = 'INIT'
        self.account = ''
        self.need_face = False
        self.face_reason = ''
        self.last_error = ''
        self.last_go_ts = 0.0
        self.run_started_at = 0.0
        self.active_run_id = ''

        saved = load_state()
        self.campus_key = saved.get('campus') or self.profile.default_campus
        if self.campus_key not in self.profile.campuses:
            self.campus_key = self.profile.default_campus
        self.venue = self.profile.campus_info(self.campus_key)['venue']
        self.route_params = self.profile.campus_fill_params(
            saved.get('route_params') or {}, campus_key=self.campus_key
        )
        self.current_route = []
        self.current_speed = float(self.route_params.get('spd') or 2.1)
        self.stop_km = float(saved.get('stop_km') or 2.0)
        self._route_sig = ''
        self._loaded_route_sig = ''
        self._route_armed = False
        self._pending_seed = None
        self._vary_on = False
        self._vary_thread = None
        self._ramping = False
        self._auto_finish_on = False
        self._auto_finish_thread = None
        self._calibrated_km = 0.0
        self._ocr_km = 0.0
        self._ocr_ts = 0.0
        self._status_cache = None
        self._status_cache_ts = 0.0

        self.runs = RUNS.RunLedger()
        self.track = TrackWatcher(self.serial, adb=self.adb)
        self.track.start()

    # ---- 基础工具 ----
    def reload_profile(self):
        self.profile = get_profile(reload=True)
        if self.campus_key not in self.profile.campuses:
            self.campus_key = self.profile.default_campus
        self.venue = self.profile.campus_info(self.campus_key)['venue']
        self.route_params = self.profile.campus_fill_params(
            self.route_params, campus_key=self.campus_key
        )
        self._app_client = None
        return self.profile.public_config()

    @property
    def pkg(self):
        return self.profile.pkg

    @property
    def activity(self):
        return self.profile.activity

    def _tag(self):
        return re.sub(r'[^0-9A-Za-z]+', '_', self.serial or 'dev')

    def _adb(self, *args, timeout=25):
        cmd = [self.adb, '-s', self.serial] + [str(a) for a in args]
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            encoding='utf-8', errors='replace', creationflags=_NO_WIN,
        )

    def _su(self, shell_cmd, timeout=25):
        return self._adb('shell', 'su -c ' + shlex.quote(shell_cmd), timeout=timeout)

    def _broadcast(self, extra_args):
        cmd = 'am broadcast -a com.shuzhi.track.SET -p %s %s' % (
            shlex.quote(self.pkg), extra_args
        )
        return self._su(cmd, timeout=15)

    def _set(self, state, **extra):
        self.state = state
        if 'need_face' in extra:
            self.need_face = bool(extra['need_face'])
        if 'reason' in extra:
            self.face_reason = str(extra['reason'] or '') if self.need_face else ''
        self._status_cache_ts = 0.0
        return self.snapshot(ok=extra.pop('ok', True), **extra)

    @property
    def ui(self):
        if self._ui is None:
            self._ui = Ui(self.serial, adb=self.adb)
        return self._ui

    @ui.setter
    def ui(self, val):
        self._ui = val

    def app_client(self, timeout=12):
        if self._app_client is None:
            self._app_client = RUNS.AppClient(self.serial, adb=self.adb, timeout=timeout)
        return self._app_client

    # ---- 模拟器与设备管理 ----
    def adb_ok(self):
        try:
            r = self._adb('get-state', timeout=6)
            if r.stdout.strip() == 'device':
                return True
            subprocess.run(
                [self.adb, 'connect', self.serial],
                capture_output=True, text=True, timeout=6,
                encoding='utf-8', errors='replace', creationflags=_NO_WIN,
            )
            r2 = self._adb('get-state', timeout=6)
            return r2.stdout.strip() == 'device'
        except Exception:
            return False

    def boot_emulator(self, wait_ready=True, timeout=90):
        """若本机配置了 MuMuManager.exe，则拉起单台 MuMu 实例并等待 ADB 就绪。"""
        if self.adb_ok():
            return {'ok': True, 'already_running': True, 'serial': self.serial}
        mgr = self.profile.runtime.get('mumu_manager') or ''
        if not mgr or not os.path.exists(mgr):
            return {
                'ok': False,
                'error': '未检测到 ADB 设备且未找到 MuMuManager.exe，请手动启动模拟器或在 school_profile.json 中配置 runtime.mumu_manager',
            }
        emit('正在启动 MuMu 模拟器 #%d…' % self.mumu_index)
        subprocess.run(
            [mgr, 'control', '-v', str(self.mumu_index), 'launch'],
            capture_output=True, text=True, timeout=30,
            encoding='utf-8', errors='replace', creationflags=_NO_WIN,
        )
        if not wait_ready:
            return {'ok': True, 'launching': True, 'serial': self.serial}
        end = time.time() + timeout
        while time.time() < end:
            if self.adb_ok():
                boot = self._adb('shell', 'getprop', 'sys.boot_completed', timeout=6).stdout.strip()
                if boot == '1':
                    emit('模拟器 #%d 已就绪（%s）' % (self.mumu_index, self.serial))
                    return {'ok': True, 'serial': self.serial}
            time.sleep(2.5)
        return {'ok': False, 'error': '等待模拟器启动超时（%ds）' % timeout}

    def ensure_device(self):
        if self.adb_ok():
            return True
        res = self.boot_emulator(wait_ready=True, timeout=90)
        return bool(res.get('ok'))

    def ensure_storage(self):
        out = (self._su('ls /sdcard 2>&1', timeout=8).stdout or '').strip()
        return bool(out and 'No such file' not in out)

    def ensure_permissions(self):
        perms = [
            'android.permission.ACCESS_FINE_LOCATION',
            'android.permission.ACCESS_COARSE_LOCATION',
            'android.permission.ACCESS_BACKGROUND_LOCATION',
        ]
        for p in perms:
            self._su('pm grant %s %s 2>/dev/null' % (shlex.quote(self.pkg), p), timeout=8)
        return True

    def keep_screen_on(self, enable=True):
        val = '3' if enable else '0'
        self._su('svc power stayon %s' % ('true' if enable else 'false'), timeout=8)
        self._su('settings put global stay_on_while_plugged_in %s' % val, timeout=8)

    def _launch(self, wait=2.5):
        comp = '%s/%s' % (self.pkg, self.activity)
        self._su('am start -n %s' % shlex.quote(comp), timeout=15)
        if wait:
            time.sleep(wait)

    # ---- LSPosed 与模拟器检测补丁 ----
    def resolve_js_path(self):
        """解析 UniApp 的 app-service.js 路径（若配置未写 uni_appid 则自动在设备上探测）。"""
        p = self.profile.app_service_js_path
        if p:
            chk = self._su('test -f %s && echo YES' % shlex.quote(p), timeout=8).stdout.strip()
            if 'YES' in chk:
                return p
        cmd = 'find /data/data/%s/files/apps -maxdepth 3 -name app-service.js 2>/dev/null | head -n 1' % shlex.quote(self.pkg)
        found = (self._su(cmd, timeout=10).stdout or '').strip()
        if found:
            return found.splitlines()[0].strip()
        return p

    def sim_state(self):
        js_path = self.resolve_js_path()
        if not js_path:
            return 'unknown'
        try:
            out = (self._su("grep -c 'isSimulator()&&' %s" % shlex.quote(js_path), timeout=10).stdout or '').strip()
            n = int(out.splitlines()[-1]) if out.splitlines() else -1
            if n == 0:
                return 'patched'
            if n > 0:
                return 'raw'
        except Exception:
            pass
        return 'unknown'

    def ensure_sim_patch(self):
        """修补 UniApp app-service.js 中的 isSimulator() 拦截，动态保留原文件属主。"""
        st = self.sim_state()
        if st == 'patched':
            return True
        if st == 'unknown':
            return False
        js_path = self.resolve_js_path()
        if not js_path:
            return False
        emit('检测到 app-service.js 含模拟器检测，正在自动修补…')
        owner = (self._su('stat -c %%u:%%g %s 2>/dev/null' % shlex.quote(js_path), timeout=8).stdout or '').strip()
        self._su('chattr -i %s 2>/dev/null; chmod 600 %s' % (shlex.quote(js_path), shlex.quote(js_path)))
        fd, tmp = tempfile.mkstemp(prefix='sz_js_', suffix='.js')
        os.close(fd)
        try:
            self._su('cp %s /sdcard/as_pull.js && chmod 666 /sdcard/as_pull.js' % shlex.quote(js_path))
            self._adb('pull', '/sdcard/as_pull.js', tmp, timeout=90)
            with open(tmp, 'r', encoding='utf-8', errors='surrogateescape') as f:
                js = f.read()
            if self.SIM_RAW in js:
                js = js.replace(self.SIM_RAW, 'false&&"HarmonyOS"!=s.romName&&')
            elif 'plus.navigator.isSimulator()' in js:
                js = js.replace('plus.navigator.isSimulator()', 'false')
            else:
                emit('未找到 isSimulator() 特征，跳过修补', level='warn')
                return False
            with open(tmp, 'w', encoding='utf-8', errors='surrogateescape') as f:
                f.write(js)
            self._adb('push', tmp, '/sdcard/as_fix.js', timeout=90)
            chown_cmd = ('chown %s %s && ' % (owner, shlex.quote(js_path))) if re.match(r'^\d+:\d+$', owner) else ''
            self._su('cp /sdcard/as_fix.js %s && %schmod 600 %s' % (
                shlex.quote(js_path), chown_cmd, shlex.quote(js_path)
            ))
            self._su('rm -f /sdcard/as_pull.js /sdcard/as_fix.js')
            ok = self.sim_state() == 'patched'
            if ok:
                emit('模拟器检测补丁写入成功，重启 App 生效')
                self._su('am force-stop %s' % shlex.quote(self.pkg))
            return ok
        except Exception as e:
            emit('修补 app-service.js 失败：%s' % e, level='warn')
            return False
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def lsposed_status(self):
        """检查模块是否安装、lspd 是否存活、目标 App 是否已有 [ShuZhiFix] 注入日志。"""
        if not self.adb_ok():
            return {'ok': False, 'adb': False, 'module_installed': False, 'lspd': False, 'hooked': False}
        pkg_out = (self._su('pm list packages com.shuzhi.tracker', timeout=8).stdout or '')
        mod_ok = 'com.shuzhi.tracker' in pkg_out
        lspd_out = (self._su('pidof lspd', timeout=8).stdout or '').strip()
        lspd_ok = bool(lspd_out)
        log_out = (self._adb('logcat', '-d', '-t', '120', '-s', 'LSPosedFramework:I', timeout=10).stdout or '')
        hooked = '[ShuZhiFix]' in log_out and (self.pkg in log_out or 'track hook' in log_out)
        return {
            'ok': bool(mod_ok and lspd_ok and hooked),
            'adb': True,
            'module_installed': mod_ok,
            'lspd': lspd_ok,
            'hooked': hooked,
        }

    def ensure_lsposed(self, allow_restart_app=True):
        st = self.lsposed_status()
        if st.get('ok'):
            return True
        if allow_restart_app and st.get('module_installed') and st.get('lspd'):
            emit('未检测到模块日志，重启目标 App 触发 LSPosed 注入…')
            self._su('am force-stop %s' % shlex.quote(self.pkg))
            time.sleep(1.0)
            self._launch(wait=3.0)
            return bool(self.lsposed_status().get('ok'))
        return False

    # ---- 本机档案缓存（仅存于单机模拟器 /sdcard/shuzhi_profiles，无中央库） ----
    def _profile_tar(self, account):
        safe = re.sub(r'[^0-9A-Za-z_.-]+', '_', str(account or ''))
        return '%s/%s.tar' % (self.profile.runtime.get('profile_dir', '/sdcard/shuzhi_profiles').rstrip('/'), safe)

    def save_profile(self, account):
        if not account:
            return False
        pdir = self.profile.runtime.get('profile_dir', '/sdcard/shuzhi_profiles')
        tar = self._profile_tar(account)
        cmd = (
            'mkdir -p {pdir} && tar -cf {tar} -C /data/data/{pkg} databases shared_prefs 2>/dev/null'
        ).format(pdir=shlex.quote(pdir), tar=shlex.quote(tar), pkg=shlex.quote(self.pkg))
        r = self._su(cmd, timeout=20)
        return r.returncode == 0

    def restore_profile(self, account):
        if not account:
            return False
        tar = self._profile_tar(account)
        exists = (self._su('test -s %s && echo YES' % shlex.quote(tar), timeout=8).stdout or '').strip()
        if 'YES' not in exists:
            return False
        owner = (self._su('stat -c %%u:%%g /data/data/%s 2>/dev/null' % shlex.quote(self.pkg), timeout=8).stdout or '').strip()
        self._su('am force-stop %s' % shlex.quote(self.pkg))
        chown = (' && chown -R %s /data/data/%s/databases /data/data/%s/shared_prefs' % (
            owner, shlex.quote(self.pkg), shlex.quote(self.pkg)
        )) if re.match(r'^\d+:\d+$', owner) else ''
        r = self._su('tar -xf %s -C /data/data/%s%s' % (shlex.quote(tar), shlex.quote(self.pkg), chown), timeout=25)
        self.app_client().invalidate()
        return r.returncode == 0

    # ---- 账号与登录 ----
    def _is_logged_in(self):
        p = self.ui.page()
        if p.startswith(self.profile.pages['home']):
            return True
        if p.startswith(self.profile.pages['exercise']) or p.startswith(self.profile.pages['map']):
            return True
        return False

    def _is_login_page(self):
        p = self.ui.page()
        if p.startswith(self.profile.pages['login']):
            return True
        blob = ' '.join(self.ui.texts())
        return ('登录' in blob and ('学号' in blob or '密码' in blob or '账号' in blob))

    def _live_session_valid(self, expected_account=''):
        try:
            cli = self.app_client()
            ident = cli.identity(force=True)
            if not ident.get('ok'):
                return False, str(ident.get('job_num') or '')
            job = str(ident.get('job_num') or '')
            if expected_account and job and job != str(expected_account):
                return False, job
            # 用平台只读接口验活
            try:
                cli.summary()
                return True, job
            except RUNS.SessionExpiredError:
                return False, job
            except Exception:
                return True, job
        except Exception:
            return False, ''

    def _handle_privacy_dialogs(self):
        for word in ('同意', '允许', '始终允许', '仅在使用中允许', '确定', '确认'):
            try:
                blob = ' '.join(self.ui.texts())
                if any(k in blob for k in ('隐私', '服务协议', '权限', '已阅读')):
                    if self.ui.tap_text_visible(word, wait=1.2):
                        emit('已处理弹窗：%s' % word)
            except Exception:
                break

    def logout(self):
        with self.lock:
            if not self.ensure_device():
                return self._set('ERROR', ok=False, reason='模拟器未就绪')
            self._su('pm clear %s' % shlex.quote(self.pkg), timeout=20)
            self.app_client().invalidate()
            self.account = ''
            self.active_run_id = ''
            self._launch(wait=2.5)
            self._handle_privacy_dialogs()
            emit('已退出登录并清空 App 本地会话')
            return self._set('LOGGED_OUT', need_face=False)

    def login(self, account, password='', skip_restore=False):
        account = str(account or '').strip()
        password = str(password or '').strip()
        if not account:
            return self.snapshot(ok=False, state='ERROR', reason='请输入学号/账号')
        with self.lock:
            if not self.ensure_device():
                return self._set('ERROR', ok=False, reason='模拟器未就绪')
            self.ui = Ui(self.serial, adb=self.adb)
            self.app_client().invalidate()
            emit('开始登录 %s' % mask_account(account))

            # 1) 检查是否已登录同账号且会话有效
            if not skip_restore:
                ok_live, live_job = self._live_session_valid(account)
                if ok_live:
                    if not self.ui.page():
                        self._launch(wait=2.0)
                    if self._is_logged_in():
                        self.account = account
                        emit('复用当前有效登录态：%s' % mask_account(account))
                        return self._set('LOGGED_IN', need_face=False, restored=True)

                # 2) 尝试恢复本机 /sdcard 缓存档案
                if self.restore_profile(account):
                    self._launch(wait=3.5)
                    for _ in range(5):
                        if self._is_logged_in():
                            break
                        time.sleep(1.2)
                    ok_r, _ = self._live_session_valid(account)
                    if ok_r and self._is_logged_in():
                        self.account = account
                        emit('已从本机档案恢复登录：%s' % mask_account(account))
                        return self._set('LOGGED_IN', need_face=False, restored=True)
                    emit('本机档案已过期，改用账号密码登录')

            if not password:
                return self.snapshot(ok=False, state='LOGIN_REQUIRED',
                                     reason='无有效登录态且未提供密码，请输入密码登录')

            # 3) 清数据并走表单登录
            self._su('pm clear %s' % shlex.quote(self.pkg), timeout=20)
            self.ensure_permissions()
            self.ensure_sim_patch()
            self._launch(wait=3.0)
            self._handle_privacy_dialogs()

            for _ in range(8):
                if self._is_login_page():
                    break
                self._handle_privacy_dialogs()
                time.sleep(1.0)

            edits = [n for n in self.ui.nodes() if 'EditText' in n['cls']]
            if len(edits) < 2:
                return self._set('ERROR', ok=False, reason='未定位到账号/密码输入框，请先用 tools/inspect_ui.py 检查页面')

            c_user = self.ui.center(edits[0])
            c_pwd = self.ui.center(edits[1])
            if c_user:
                self.ui.tap(c_user[0], c_user[1], wait=0.6)
                self.ui.input_text(account)
            if c_pwd:
                self.ui.tap(c_pwd[0], c_pwd[1], wait=0.6)
                self.ui.input_text(password)

            # 勾选协议框并点击登录
            self.ui.tap(*self.profile.coord('agree_checkbox', (286, 1732)), wait=0.6)
            if not self.ui.tap_text_visible('登录', wait=2.0, lowest=True):
                self.ui.tap(*self.profile.coord('login_submit', (540, 1062)), wait=2.0)

            for _ in range(12):
                if self._is_logged_in():
                    self.account = account
                    self.app_client().invalidate()
                    self.save_profile(account)
                    emit('登录成功：%s（已缓存本机档案）' % mask_account(account))
                    return self._set('LOGGED_IN', need_face=False)
                self._handle_privacy_dialogs()
                time.sleep(1.2)

            return self._set('LOGIN_REQUIRED', ok=False, reason='登录超时，请检查账号密码或模拟器屏幕')

    def switch(self, account, password=''):
        self.logout()
        return self.login(account, password, skip_restore=False)

    # ---- 校区与轨迹管理 ----
    def set_campus(self, campus_key='', venue=''):
        ck = str(campus_key or '').strip()
        if not ck and venue:
            ck = self.profile.campus_by_venue(venue=venue)
        if ck not in self.profile.campuses:
            return {'ok': False, 'error': '未知校区：%s' % (ck or venue)}
        if self.state in ('RUNNING', 'TRACK_RUN'):
            return {'ok': False, 'error': '跑步进行中禁止切换校区'}
        c = self.profile.campus_info(ck)
        self.campus_key = ck
        self.venue = c['venue']
        self.route_params = self.profile.campus_fill_params(
            dict(c['default_route']), campus_key=ck
        )
        save_state(campus=self.campus_key, route_params=self.route_params)
        applied = False
        if self.adb_ok():
            try:
                self.track_apply(self.route_params)
                applied = True
            except Exception:
                pass
        emit('已切换校区：%s（%s）' % (c['label'], c['venue']))
        return {
            'ok': True,
            'campus': ck,
            'venue': self.venue,
            'params': self.route_params,
            'applied': applied,
        }

    @staticmethod
    def _route_signature(pts):
        if not pts:
            return ''
        h = hashlib.sha1()
        h.update(str(len(pts)).encode())
        for p in pts[::max(1, len(pts) // 32)]:
            h.update(('%.5f,%.5f;' % (p[0], p[1])).encode())
        return h.hexdigest()[:16]

    def _guard_running(self):
        if self.state in ('RUNNING', 'TRACK_RUN'):
            raise UiError('跑步进行中不能重载轨迹（会瞬移回起点）；调速请用 /sim/speed')

    def _push_track(self, text, on=True, allow_running=False, reload=True):
        if not allow_running:
            self._guard_running()
        fd, tmp = tempfile.mkstemp(prefix='sz_trk_', suffix='.txt')
        os.close(fd)
        try:
            with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
                f.write(text)
            self._adb('push', tmp, '/sdcard/_track.txt', timeout=30)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        d = '/data/data/%s/files' % self.pkg
        cmd = 'cp /sdcard/_track.txt %s/track.txt && chmod 666 %s/track.txt' % (shlex.quote(d), shlex.quote(d))
        if on:
            cmd += ' && touch %s/track_on && chmod 666 %s/track_on' % (shlex.quote(d), shlex.quote(d))
        self._su(cmd, timeout=15)
        if reload:
            self._broadcast('--ez on %s' % ('true' if on else 'false'))
        return True

    def _reload_track(self, allow_running=False):
        if not allow_running:
            self._guard_running()
        self._broadcast('--es cmd reload')

    def _build_track_text(self, pts, speed, loop=1, fixed=0):
        lines = [
            'speed=%.2f' % float(speed),
            'loop=%d' % int(loop),
            'smooth=1',
            'fixed=%d' % int(fixed),
        ]
        p = self.route_params or {}
        if p.get('vary'):
            lines.append('vary=%.3f' % float(p['vary']))
        if p.get('cadence'):
            lines.append('cadence=%d' % int(p['cadence']))
        if p.get('accuracy'):
            lines.append('accuracy=%.1f' % float(p['accuracy']))
        if p.get('altitude'):
            lines.append('altitude=%.1f' % float(p['altitude']))
        for la, ln in pts:
            lines.append('%.6f,%.6f' % (float(la), float(ln)))
        return '\n'.join(lines) + '\n'

    def _ramp_speed(self, target, seconds=2.0, steps=6):
        cur = float(self.current_speed or 0.0)
        tgt = float(target or 0.0)
        if abs(tgt - cur) < 0.05:
            self.current_speed = tgt
            self._broadcast('--es cmd speed --ef speed %.3f' % tgt)
            return
        self._ramping = True
        try:
            dt = max(0.15, float(seconds) / max(1, steps))
            for i in range(1, steps + 1):
                v = cur + (tgt - cur) * i / steps
                self._broadcast('--es cmd speed --ef speed %.3f' % v)
                time.sleep(dt)
            self.current_speed = tgt
        finally:
            self._ramping = False

    def track_apply(self, params_in=None):
        params = dict(self.route_params or {})
        params.update(dict(params_in or {}))
        ck = params.get('campus') or self.campus_key
        if ck not in self.profile.campuses:
            ck = self.campus_key
        params = self.profile.campus_fill_params(params, campus_key=ck)
        self.campus_key = ck
        self.venue = self.profile.campus_info(ck)['venue']

        try:
            seed = int(params.get('seed') or 0) or random.randrange(1, 2 ** 31 - 1)
        except Exception:
            seed = random.randrange(1, 2 ** 31 - 1)

        gen_p = dict(params)
        gen_p['seed'] = seed
        pts = gen_route(gen_p)
        if not pts:
            return self.snapshot(ok=False, state='ERROR', reason='轨迹生成失败')

        outside = self.profile.route_outside_fence_count(pts, ck)
        speed = float(params.get('spd') or self.current_speed or 2.1)
        clean = dict(params)
        clean.pop('seed', None)
        self.route_params = clean
        self.current_route = pts
        self.current_speed = speed
        self._route_sig = self._route_signature(pts)
        self._pending_seed = seed
        save_state(campus=self.campus_key, route_params=self.route_params)

        if self.state in ('RUNNING', 'TRACK_RUN'):
            return self.snapshot(ok=True, applied=False, outside_fence=outside,
                                 note='跑步进行中：参数已保存，下次开跑生效')

        if self.adb_ok():
            self.track_hold(pts)
        return self.snapshot(ok=True, applied=True, count=len(pts), speed=speed,
                             outside_fence=outside, seed=seed)

    def track_hold(self, pts=None):
        pts = pts or self.current_route
        if not pts:
            pts = gen_route(dict(self.route_params, seed=random.randrange(1, 2 ** 31 - 1)))
            self.current_route = pts
            self._route_sig = self._route_signature(pts)
        txt = self._build_track_text(pts, speed=0.0, loop=1, fixed=0)
        self._push_track(txt, on=True, allow_running=True, reload=False)
        self._reload_track(allow_running=True)
        self._broadcast('--es cmd speed --ef speed 0.000')
        self._loaded_route_sig = self._route_sig
        self._route_armed = True
        self.track.clear()
        emit('定位已钉在路线起点（%d 点，speed=0）' % len(pts))
        return self.snapshot(ok=True)

    def track_activate(self, pts=None, speed=None):
        self.keep_screen_on(True)
        pts = pts or self.current_route
        speed = float(speed or self.current_speed or 2.1)
        if not pts:
            pts = gen_route(dict(self.route_params, seed=random.randrange(1, 2 ** 31 - 1)))
            self.current_route = pts
            self._route_sig = self._route_signature(pts)
        if self._route_armed and self._loaded_route_sig == self._route_sig:
            emit('平滑起步：0 → %.2f m/s' % speed)
            self.current_speed = 0.0
            self._ramp_speed(speed, seconds=2.0, steps=6)
            self._route_armed = False
        else:
            txt = self._build_track_text(pts, speed=speed, loop=1, fixed=0)
            self._push_track(txt, on=True, allow_running=True, reload=False)
            self._reload_track(allow_running=True)
            self._loaded_route_sig = self._route_sig
            self._route_armed = False
            self.current_speed = speed
        self.run_started_at = time.time()
        self.track.mark_start(self.run_started_at, speed)
        return self._set('RUNNING', need_face=False)

    def track_speed(self, speed):
        v = max(0.0, min(6.0, float(speed)))
        self.current_speed = v
        self._broadcast('--es cmd speed --ef speed %.3f' % v)
        emit('调速：%.2f m/s' % v)
        return {'ok': True, 'speed': v}

    def track_vary(self, speed=None, amp=0.14):
        if speed is not None:
            self.current_speed = max(0.5, min(5.0, float(speed)))
        amp = max(0.0, min(1.5, float(amp or 0.0)))
        self._vary_on = amp > 0.001
        if not self._vary_on:
            self.track_speed(self.current_speed)
            return {'ok': True, 'vary': False, 'speed': self.current_speed}
        if self._vary_thread is None or not self._vary_thread.is_alive():
            def _loop():
                while self._vary_on and self.state in ('RUNNING', 'TRACK_RUN'):
                    if not self._ramping:
                        v = max(0.8, min(4.5, self.current_speed + random.uniform(-amp, amp)))
                        self._broadcast('--es cmd speed --ef speed %.3f' % v)
                    time.sleep(3.0)
            self._vary_thread = threading.Thread(target=_loop, daemon=True)
            self._vary_thread.start()
        return {'ok': True, 'vary': True, 'speed': self.current_speed, 'amp': amp}

    def track_pin_at(self, lat, lng, allow_running=False):
        cfg = 'speed=0\nloop=1\nfixed=1\n%.6f,%.6f\n' % (float(lat), float(lng))
        self._push_track(cfg, on=True, allow_running=allow_running, reload=False)
        self._reload_track(allow_running=allow_running)
        self._loaded_route_sig = 'pin'
        self._route_armed = False
        return {'ok': True, 'lat': float(lat), 'lng': float(lng)}

    def track_pin(self):
        c = self.profile.campus_info(self.campus_key)['center']
        return self.track_pin_at(c[0], c[1])

    def track_stop(self):
        self._vary_on = False
        self._auto_finish_on = False
        if self.current_route:
            lat, lng = self.current_route[0]
        else:
            lat, lng = self.profile.campus_info(self.campus_key)['center']
        self.track_pin_at(lat, lng, allow_running=True)
        emit('已停止轨迹回放，定位钉回起点')
        return self._set('HOME' if self.account else 'INIT', need_face=False)

    def track_status(self):
        on = 'YES' in (self._su('test -f %s && echo YES' % shlex.quote(self.profile.track_on_path), timeout=8).stdout or '')
        head = (self._su('head -n 8 %s 2>/dev/null' % shlex.quote(self.profile.track_cfg_path), timeout=8).stdout or '')
        return {'ok': True, 'track_on': on, 'head': head.splitlines(), 'watcher': self.track.snapshot(limit=50)}

    def set_stop_km(self, km):
        self.stop_km = max(0.0, min(50.0, float(km or 0.0)))
        save_state(stop_km=self.stop_km)
        return {'ok': True, 'stop_km': self.stop_km}

    # ---- 截屏、视觉判定与 OCR ----
    @staticmethod
    def png_ok(path):
        try:
            if os.path.getsize(path) < 256:
                return False
            with open(path, 'rb') as f:
                if f.read(8) != b'\x89PNG\r\n\x1a\n':
                    return False
                f.seek(-16, os.SEEK_END)
                return b'IEND' in f.read(16)
        except Exception:
            return False

    def shot(self):
        path = os.path.join(tempfile.gettempdir(), 'shuzhi_shot_%s.png' % self._tag())
        for _ in range(2):
            raw = subprocess.run(
                [self.adb, '-s', self.serial, 'exec-out', 'screencap', '-p'],
                capture_output=True, timeout=12, creationflags=_NO_WIN,
            ).stdout
            if raw and len(raw) > 256:
                with open(path, 'wb') as f:
                    f.write(raw)
                if self.png_ok(path):
                    return path
            time.sleep(0.3)
        raise UiError('截屏失败或 PNG 不完整')

    def _has_go(self, img_path):
        try:
            from PIL import Image
            im = Image.open(img_path).convert('RGB')
            w, h = im.size
            yr = self.profile.thresholds['go_yellow']
            box = im.crop((int(w * 0.35), int(h * 0.86), int(w * 0.65), int(h * 0.98)))
            cnt = 0
            for r, g, b in box.getdata():
                if r >= yr['r_min'] and yr['g_min'] <= g <= yr['g_max'] and b <= yr['b_max']:
                    cnt += 1
            return cnt >= int(self.profile.thresholds.get('go_min_pixels', 80))
        except Exception:
            return False

    def face_dialog_visible(self, img_path=None):
        try:
            from PIL import Image, ImageStat
            p = img_path or self.shot()
            im = Image.open(p).convert('L')
            w, h = im.size
            box = im.crop((int(w * 0.12), int(h * 0.42), int(w * 0.88), int(h * 0.57)))
            hist = box.histogram()
            total = box.size[0] * box.size[1]
            white = sum(hist[235:]) / float(total) if total else 0.0
            mean = ImageStat.Stat(im).mean[0] / 255.0
            return white > float(self.profile.thresholds.get('white_ratio', 0.45)) and mean < 0.65
        except Exception:
            return False

    def _timer_diff(self, wait_s=1.6):
        try:
            from PIL import Image, ImageChops
            p1 = self.shot()
            im1 = Image.open(p1).convert('L')
            w, h = im1.size
            crop = (int(w * 0.10), int(h * 0.06), int(w * 0.90), int(h * 0.22))
            c1 = im1.crop(crop)
            time.sleep(wait_s)
            p2 = self.shot()
            c2 = Image.open(p2).convert('L').crop(crop)
            diff = ImageChops.difference(c1, c2)
            changed = sum(1 for px in diff.getdata() if px > 20)
            total = c1.size[0] * c1.size[1]
            return changed / float(total) if total else 0.0
        except Exception:
            return 0.0

    def app_distance_ocr(self):
        """Windows 原生 OCR 读取 App 顶部公里数。"""
        if os.name != 'nt':
            return None
        ocr_ps1 = os.path.join(ROOT_DIR, 'ocr.ps1')
        if not os.path.exists(ocr_ps1):
            return None
        try:
            from PIL import Image
            p = self.shot()
            im = Image.open(p)
            w, h = im.size
            crop = im.crop((0, int(h * 0.04), w, int(h * 0.24)))
            cpath = os.path.join(tempfile.gettempdir(), 'shuzhi_ocr_%s.png' % self._tag())
            crop.save(cpath)
            r = subprocess.run(
                ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ocr_ps1, '-Path', cpath],
                capture_output=True, text=True, timeout=15,
                encoding='utf-8', errors='replace', creationflags=_NO_WIN,
            )
            txt = r.stdout or ''
            m = re.search(r'(\d+\.\d{2})', txt)
            if m:
                km = float(m.group(1))
                if 0.0 <= km <= 50.0:
                    self._ocr_km = km
                    self._ocr_ts = time.time()
                    return km
        except Exception:
            pass
        return None

    def calibrated_km(self):
        snap = self.track.snapshot(limit=5)
        mod_km = float(snap.get('distance') or 0.0) / 1000.0
        if self._ocr_ts and (time.time() - self._ocr_ts) < 25.0 and self._ocr_km > 0:
            if abs(self._ocr_km - mod_km) < 1.5:
                self._calibrated_km = max(self._ocr_km, mod_km)
                return round(self._calibrated_km, 3)
        self._calibrated_km = mod_km
        return round(mod_km, 3)

    # ---- 跑步主流程 ----
    def _open_exercise(self):
        ui = self.ui
        texts = self.profile.texts
        for _ in range(4):
            if ui.page().startswith(self.profile.pages['exercise']):
                return True
            if not ui.tap_text_visible(texts['exercise_entry'], wait=2.0):
                ui.tap(*self.profile.coord('exercise_entry', (195, 660)), wait=2.0)
            if ui.wait_text(texts['exercise_ready'], timeout=6):
                return True
        return False

    def _pick_venue(self, venue):
        ui = self.ui
        texts = self.profile.texts
        ui.tap(*self.profile.coord('run_entry', (70, 226)), wait=2.5)
        if not ui.wait_text_visible(texts['venue_list_hint'], timeout=8):
            return False
        if not (ui.tap_text_visible(venue, wait=1.5, y_min=1350) or ui.tap_text_visible(venue, wait=1.5)):
            order = self.profile.campus_order
            ck = self.profile.campus_by_venue(venue=venue)
            idx = order.index(ck) if ck in order else 0
            x1, y1 = self.profile.coord('venue_item', (540, 1729))
            _, y2 = self.profile.coord('venue_item2', (540, 1806))
            ui.tap(x1, y1 + (y2 - y1) * idx, wait=1.5)
        ui.tap(*self.profile.coord('venue_ok', (1028, 1500)), wait=2.0)
        if ui.wait_text_visible(texts['place_confirm_title'], timeout=5):
            ui.tap(*self.profile.coord('place_ok', (775, 1146)), wait=2.0)
        if ui.wait_text(texts['notice_title'], timeout=5):
            time.sleep(9.0)
            ui.tap(*self.profile.coord('notice_ok', (726, 1646)), wait=2.5)
        return True

    def _detect_gate(self):
        blob = ' '.join(self.ui.texts())
        t = self.profile.texts
        if t['out_of_window'] in blob:
            return 'OUT_OF_WINDOW', t['out_of_window']
        if t['session_expired'] in blob:
            return 'LOGIN_REQUIRED', t['session_expired']
        if t['emulator_blocked'] in blob:
            return 'EMULATOR_BLOCKED', t['emulator_blocked']
        return '', ''

    def _detect_face(self):
        # 1) 优先读 NetHook 捕获的 startExercise 响应
        try:
            cli = self.app_client(timeout=8)
            deadline = time.time() + 5.0
            while time.time() < deadline:
                hk = cli.start_exercise_result(after_ts=self.last_go_ts - 1.0)
                if hk:
                    j = hk.get('json') or {}
                    if str(j.get('statusCode')) == '1':
                        emit('NetHook 确认开跑成功')
                        return False, ''
                    msg = str(j.get('message') or '')
                    if msg:
                        emit('NetHook 返回拦截：%s' % msg)
                        return True, msg
                time.sleep(0.6)
        except Exception:
            pass

        # 2) 视觉白卡检测
        try:
            s = self.shot()
            if self.face_dialog_visible(s):
                return True, '检测到人脸签到弹窗，请完成刷脸后点击「刷脸完成·重试」'
            if not self._has_go(s):
                d = self._timer_diff(1.6)
                thr = float(self.profile.thresholds.get('timer_diff', 0.0012))
                max_thr = float(self.profile.thresholds.get('timer_diff_max', 0.25))
                if thr <= d <= max_thr:
                    return False, ''
        except Exception:
            pass
        return True, '未确认进入计时，请检查是否需要刷脸后重试'

    def _arm_auto_finish(self):
        if self.stop_km <= 0:
            return
        self._auto_finish_on = True
        if self._auto_finish_thread and self._auto_finish_thread.is_alive():
            return

        def _watch():
            while self._auto_finish_on and self.state in ('RUNNING', 'TRACK_RUN'):
                time.sleep(12.0)
                if not self._auto_finish_on or self.state not in ('RUNNING', 'TRACK_RUN'):
                    break
                try:
                    self._broadcast('--es cmd status')
                    time.sleep(0.5)
                    self.app_distance_ocr()
                    km = self.calibrated_km()
                    if self.active_run_id:
                        self.runs.heartbeat(self.active_run_id, km=km, app_km=self._ocr_km)
                    if km >= self.stop_km:
                        emit('已达目标里程 %.2f / %.2f km，自动触发结束' % (km, self.stop_km))
                        self.finish_run(reason='target_reached')
                        break
                except Exception:
                    pass

        self._auto_finish_thread = threading.Thread(target=_watch, daemon=True)
        self._auto_finish_thread.start()

    def start_run(self, venue=None):
        with self.lock:
            if not self.ensure_device():
                return self._set('ERROR', ok=False, reason='模拟器未就绪')
            win = self.profile.window_info()
            if win.get('service_paused') or not win.get('in_window'):
                reason = win.get('pause_reason') or ('不在锻炼时段（%s）' % ' / '.join(win.get('windows') or []))
                return self._set('OUT_OF_WINDOW', ok=False, reason=reason)

            if venue:
                ck = self.profile.campus_by_venue(venue=venue)
                if ck:
                    self.campus_key = ck
                    self.venue = self.profile.campus_info(ck)['venue']
            target_venue = self.venue or self.profile.campus_info(self.campus_key)['venue']

            if not self.ensure_lsposed(allow_restart_app=True):
                emit('警告：未检测到 LSPosed 模块日志，请确认已在 LSPosed 勾选目标 App 作用域', level='warn')
            self.ensure_permissions()

            seed = self._pending_seed or random.randrange(1, 2 ** 31 - 1)
            self._pending_seed = None
            pts = gen_route(dict(self.route_params, seed=seed))
            if not pts:
                return self._set('ERROR', ok=False, reason='轨迹生成失败')
            self.current_route = pts
            self._route_sig = self._route_signature(pts)
            self.track_hold(pts)

            self._launch(wait=2.0)
            self.ui = Ui(self.serial, adb=self.adb)
            if not self._is_logged_in():
                return self._set('LOGIN_REQUIRED', ok=False, reason='App 未登录，请先登录')

            if not self._open_exercise() or not self._pick_venue(target_venue):
                return self._set('BLOCKED', ok=False, reason='未能进入跑步页，请用 tools/inspect_ui.py 核对页面文案与坐标')

            self._set('RUN_PAGE')
            self.last_go_ts = time.time()
            self.ui.tap(*self.profile.coord('go_btn', (540, 1795)), wait=2.2)
            self._set('GO_CLICKED')

            g_st, g_msg = self._detect_gate()
            if g_st:
                return self._set(g_st, ok=False, reason=g_msg)

            need, reason = self._detect_face()
            if need:
                self.track_hold(pts)
                emit('等待刷脸：%s' % reason)
                return self._set('NEED_FACE', need_face=True, reason=reason)

            return self._enter_running(pts)

    def _enter_running(self, pts):
        self.track_activate(pts, self.current_speed)
        try:
            rec = self.runs.open_run(
                account=self.account or 'local',
                serial=self.serial,
                campus=self.campus_key,
                venue=self.venue,
                target_km=self.stop_km,
                source='go',
            )
            self.active_run_id = rec.get('run_id', '')
        except Exception:
            self.active_run_id = ''
        if float(self.route_params.get('vary') or 0) > 0:
            self.track_vary(self.current_speed, float(self.route_params.get('vary')))
        self._arm_auto_finish()
        emit('已开始跑步（目标 %.2f km，速度 %.2f m/s）' % (self.stop_km, self.current_speed))
        return self._set('RUNNING', need_face=False)

    def retry_run(self):
        with self.lock:
            if self.state in ('RUNNING', 'TRACK_RUN'):
                return self.snapshot(ok=False, reason='已在跑步中')
            self.ui = Ui(self.serial, adb=self.adb)
            # 先关掉人脸弹窗
            if self.face_dialog_visible():
                self.ui.tap(*self.profile.coord('face_dismiss', (540, 1118)), wait=1.5)
            self.last_go_ts = time.time()
            self.ui.tap(*self.profile.coord('go_btn', (540, 1795)), wait=2.2)
            need, reason = self._detect_face()
            if need:
                return self._set('NEED_FACE', need_face=True, reason=reason)
            return self._enter_running(self.current_route)

    def pause_run(self):
        with self.lock:
            self._vary_on = False
            self._broadcast('--es cmd pause')
            self._broadcast('--es cmd speed --ef speed 0.000')
            if self.state in ('RUNNING', 'TRACK_RUN'):
                try:
                    self.ui.tap(*self.profile.coord('pause_btn', (540, 1795)), wait=1.2)
                except Exception:
                    pass
            emit('已暂停跑步与轨迹')
            return self._set('PAUSED', need_face=False)

    def resume_run(self):
        with self.lock:
            if self.state == 'PAUSED':
                try:
                    self.ui.tap(*self.profile.coord('pause_btn', (540, 1795)), wait=1.2)
                except Exception:
                    pass
            self._broadcast('--es cmd resume')
            self._ramp_speed(self.current_speed, seconds=1.5, steps=5)
            emit('已继续跑步（%.2f m/s）' % self.current_speed)
            return self._set('RUNNING', need_face=False)

    def finish_run(self, reason='manual'):
        with self.lock:
            self._vary_on = False
            self._auto_finish_on = False
            self._broadcast('--es cmd pause')
            self._broadcast('--es cmd speed --ef speed 0.000')
            km = self.calibrated_km()
            try:
                self.ui.tap(*self.profile.coord('pause_btn', (540, 1795)), wait=1.2)
                self.ui.long_press(*self.profile.coord('stop_btn', (620, 1764)), ms=1600, wait=1.5)
                if not self.ui.tap_text_visible('确定', wait=2.0):
                    self.ui.tap(*self.profile.coord('dialog_ok', (778, 1058)), wait=2.0)
            except Exception as e:
                emit('结束点击异常：%s' % e, level='warn')

            # 钉住当前位置，避免结束后漂移
            pts = self.track.snapshot(limit=5).get('points') or []
            if pts:
                self.track_pin_at(pts[-1][0], pts[-1][1], allow_running=True)
            else:
                self.track_pin()

            if self.active_run_id:
                try:
                    self.runs.close(self.active_run_id, reason=reason, outcome='completed',
                                    km=km, app_km=self._ocr_km)
                except Exception:
                    pass
                self.active_run_id = ''
            self.keep_screen_on(False)
            emit('跑步已结束（%s，里程约 %.2f km）' % (reason, km))
            return self._set('HOME', need_face=False, distance_km=km)

    def dump(self):
        return {'ok': True, 'page': self.ui.page(), 'texts': self.ui.texts(), 'nodes': self.ui.nodes()}

    def snapshot(self, ok=True, **extra):
        tr = self.track.snapshot(limit=5)
        out = {
            'ok': ok,
            'state': self.state,
            'account': self.account,
            'campus': self.campus_key,
            'venue': self.venue,
            'need_face': self.need_face,
            'face_reason': self.face_reason,
            'speed': self.current_speed,
            'stop_km': self.stop_km,
            'distance_m': tr.get('distance', 0.0),
            'distance_km': self.calibrated_km(),
            'ocr_km': self._ocr_km,
            'serial': self.serial,
            'pkg': self.pkg,
            'active_run_id': self.active_run_id,
            'route_params': self.route_params,
            'window': self.profile.window_info(),
            'ts': round(time.time(), 3),
        }
        out.update(extra)
        return out

    def status_cached(self):
        ttl = float(self.profile.runtime.get('status_cache_ttl', 1.2))
        now = time.time()
        if self._status_cache and (now - self._status_cache_ts) < ttl:
            return dict(self._status_cache)
        snap = self.snapshot(adb_ok=self.adb_ok())
        self._status_cache = snap
        self._status_cache_ts = now
        return dict(snap)

    def close(self):
        self._vary_on = False
        self._auto_finish_on = False
        self.track.stop()
