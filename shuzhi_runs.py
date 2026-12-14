# -*- coding: utf-8 -*-
"""跑步账本 + App 记录核对。

这个模块只做三件事，和 UI 自动化解耦，方便单测：

1. **每次跑步一行账**：开跑即落盘（服务被杀/模拟器崩了也能恢复），
   记录开始/结束时间、目标里程、轨迹里程、结束原因、是否确认完成。
2. **结束原因分类**：正常完成、里程达标、手动结束、App 被强杀/设备掉线/
   中途退出/服务重启……。异常结束也要留下最后已知里程，供后续补账。
3. **和 App 自己的跑步记录对账**：
   - 本地 `rundata.db`：App 结束跑步时先写本地库，再上传服务端；上传成功会删行，
     失败会留行（即「未上传记录」）。拿到行 = App 已确认结束，是最硬的证据。
   - 服务端 `exerciseRecord/getMyAllExerciseList`：真正的成绩单（记录 id、
     有效里程、次数是否有效、状态）。用 token 直接查，不依赖截图 OCR。
   - 学期汇总 `getSemesterSummary`：次数/有效里程的累计值，用来做增量校验。

数据文件：`shuzhi_runs.json`（原子写 + .bak 回退）。
"""
from __future__ import annotations

import io
import json
import os
import re
import shlex
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime

from shuzhi_profile import get_profile

ROOT = os.path.dirname(os.path.abspath(__file__))
RUNS_FILE = os.environ.get('SHUZHI_RUNS_FILE') or os.path.join(ROOT, 'shuzhi_runs.json')
ADB = os.environ.get('SHUZHI_ADB') or 'adb'


def _profile():
    return get_profile()


def _pkg():
    return _profile().pkg


def _dc_path():
    return _profile().dc_storage_path


def _rundata_path():
    return _profile().rundata_path


PKG = _pkg()
DC_PATH = _dc_path()
RUNDATA_PATH = _rundata_path()

# App 原文：有效里程（默认 >= 1.5 km，可在 school_profile.json 中按学校规则覆盖）
VALID_MIN_KM = _profile().valid_min_km
# 正常结束的 run 的心跳最大间隔（秒）；服务崩溃最多丢这么久
HEARTBEAT_WRITE_SEC = 10.0
# 账本最多保留多少条
MAX_RUNS = 2000

OUTCOMES = ('open', 'completed', 'invalid', 'aborted', 'unknown')


def _campus_maps():
    prof = _profile()
    v2c = {}
    c2v = {}
    for k, c in prof.campuses.items():
        vid = int(c.get('venue_id') or 0)
        if vid:
            v2c[vid] = k
        c2v[k] = (c.get('venue') or c.get('label') or k, vid or None)
    return v2c, c2v


VENUE_ID_TO_CAMPUS, CAMPUS_TO_VENUE = _campus_maps()


def campus_from_venue(venue_id=None, venue=''):
    """由 venueId 或场地名解析标准校区 key（完全读取 school_profile.json）。"""
    return _profile().campus_by_venue(venue=venue, venue_id=venue_id)


def _mask_card_key(raw):
    s = str(raw or '').strip()
    if not s:
        return ''
    if '****' in s:
        return s
    m = re.match(r'^(SZ)-([A-Z0-9]{4})-([A-Z0-9]{4})-([A-Z0-9]{4})$', s.upper())
    if m:
        return '%s-%s-****-%s' % (m.group(1), m.group(2), m.group(4))
    return s[:7] + '****' if len(s) > 10 else '****'


def _sanitize_run_view(rec, viewer_owner=None):
    """对外返回账本副本时脱敏卡密，并在跨 owner 视图下隐藏前任网站账号 ID。"""
    cp = _copy_of(rec)
    if cp.get('card_key'):
        cp['card_key'] = _mask_card_key(cp['card_key'])
    if viewer_owner and cp.get('owner') and cp.get('owner') != viewer_owner:
        cp['owner'] = ''
    return cp
END_REASONS = {
    'target_reached': '达到目标里程自动结束',
    'manual': '手动结束',
    'app_finished': 'App 完成页/记录确认结束',
    'app_local_record': 'App 本地记录已生成',
    'finish_unconfirmed': '结束流程未确认（已记录，待补账）',
    'stale_before_new_run': '上一场未收尾，新一场开跑时归档',
    'guard_app_gone': 'App 进程消失（被强杀/闪退）',
    'guard_device_offline': '模拟器掉线/崩溃',
    'guard_left_run_page': '离开跑步页且未生成记录',
    'guard_logout': '跑步中退出登录/清数据',
    'guard_state_changed': '状态被其它流程改变',
    'guard_paused_timeout': '暂停超时未继续',
    'service_restart': '服务重启时发现的未结束跑步',
    'service_shutdown': '服务关闭',
    'device_reclaim': '设备被回收',
}


def now_local(ts=None):
    if ts is None:
        v = time.time()
    else:
        try:
            v = float(ts)
        except Exception:
            return ''
        if v <= 0:
            return ''
    try:
        return datetime.fromtimestamp(v).strftime('%Y-%m-%d %H:%M:%S')
    except (OverflowError, OSError, ValueError):
        return ''


def parse_local(s):
    if not s:
        return 0.0
    s = str(s).strip().replace('/', '-')
    now = datetime.now()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except Exception:
            continue
    for fmt in ('%m-%d %H:%M:%S', '%m-%d %H:%M'):
        # 显式补年份后再解析，避免闰日 02-29 在 Python 默认 1900 年下抛 ValueError，
        # 同时处理跨年（1 月解析去年 12 月时间戳）。
        for yr in (now.year, now.year - 1):
            try:
                dt = datetime.strptime('%d-%s' % (yr, s), '%Y-' + fmt)
                if yr == now.year and (dt - now).total_seconds() > 180 * 86400:
                    continue
                return dt.timestamp()
            except Exception:
                continue
    return 0.0


def _atomic_write_json(path, obj):
    """tmp → fsync → 备份旧文件 → os.replace（带唯一临时名与 Windows 锁重试）。"""
    d = os.path.dirname(os.path.abspath(path)) or '.'
    os.makedirs(d, exist_ok=True)
    tmp = '%s.%d.%d.tmp' % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        if os.path.exists(path):
            try:
                import shutil
                bak_tmp = path + '.bak.%d.%d.tmp' % (os.getpid(), threading.get_ident())
                shutil.copy2(path, bak_tmp)
                os.replace(bak_tmp, path + '.bak')
            except Exception:
                pass
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.06 * (attempt + 1))
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _read_json(path):
    """读取账本 JSON：主文件损坏回退 .bak；绝不因主文件锁冲突或双损坏而静默返回空覆盖账本。"""
    perm_err = None
    parse_err = None
    nonempty_exists = False
    for candidate in (path, path + '.bak'):
        if not os.path.exists(candidate):
            continue
        try:
            if os.path.getsize(candidate) > 0:
                nonempty_exists = True
        except OSError:
            pass
        for attempt in range(4):
            try:
                with open(candidate, encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
                parse_err = ValueError('ledger root is not dict')
                break
            except PermissionError as e:
                perm_err = e
                time.sleep(0.06 * (attempt + 1))
            except Exception as e:
                parse_err = e
                break
    if perm_err is not None:
        raise perm_err
    if nonempty_exists and parse_err is not None:
        # 已有非空账本且主文件与 .bak 均损坏：先留存损坏快照，拒绝静默初始化空账本覆盖磁盘！
        try:
            import shutil
            if os.path.exists(path):
                shutil.copy2(path, '%s.corrupt.%d' % (path, int(time.time())))
        except Exception:
            pass
        raise RuntimeError('账本文件与备份均解析失败，已保留损坏快照并拒绝清空覆写：%s' % parse_err)
    return None


def _copy_of(rec):
    return json.loads(json.dumps(rec, ensure_ascii=False))


def _strip_local_points(row):
    """剥离本地记录里的 points 大轨迹字段（只保留 points_len），防止账本 JSON 无限膨胀。"""
    if not isinstance(row, dict):
        return row
    if 'points' not in row:
        return dict(row)
    d = dict(row)
    pts = d.pop('points', None)
    if not d.get('points_len') and pts is not None:
        if isinstance(pts, str):
            d['points_len'] = len(pts)
        elif isinstance(pts, (list, dict)):
            try:
                d['points_len'] = len(json.dumps(pts, ensure_ascii=False))
            except Exception:
                d['points_len'] = len(pts)
    return d


class RunLedger:
    """线程安全的跑步账本（单文件、原子写、可回退 .bak）。"""

    def __init__(self, path=None):
        self.path = path or RUNS_FILE
        self._lock = threading.RLock()
        self._data = None
        self._last_write = 0.0

    # ---------------- 读写 ----------------
    def _ensure(self):
        if self._data is not None:
            return
        data = _read_json(self.path)
        if not isinstance(data, dict) or not isinstance(data.get('runs'), list):
            data = {'version': 1, 'next_seq': 1, 'runs': []}
        data.setdefault('version', 1)
        data.setdefault('next_seq', 1)
        data.setdefault('runs', [])
        cleaned = False
        for r in data['runs']:
            if isinstance(r, dict) and isinstance(r.get('app_local'), dict) and 'points' in r['app_local']:
                r['app_local'] = _strip_local_points(r['app_local'])
                cleaned = True
        self._data = data
        if cleaned and os.path.exists(self.path):
            try:
                self._save_locked()
            except Exception:
                pass

    def _save_locked(self):
        self._ensure()
        self._data['updated_at'] = time.time()
        _atomic_write_json(self.path, self._data)
        self._last_write = time.time()

    def save(self):
        with self._lock:
            self._save_locked()

    def _find(self, run_id):
        self._ensure()
        for r in self._data['runs']:
            if r.get('run_id') == run_id:
                return r
        return None

    def all(self):
        with self._lock:
            self._ensure()
            return [_copy_of(r) for r in self._data['runs']]

    # ---------------- 开跑 ----------------
    def open_run(self, account='', owner='', slot=0, serial='', target_km=0.0,
                 source='auto', started_at=None, campus='', venue='', venue_id=None):
        """开跑：同一槽位已有未结束的 run 就复用（刷脸重试/服务接管不会重复开账）。"""
        _ck = campus_from_venue(venue_id, campus or venue) or str(campus or '').strip()
        _v_def, _vid_def = CAMPUS_TO_VENUE.get(_ck, ('', None))
        _venue = str(venue or '').strip() or _v_def
        try:
            _vid = int(venue_id) if venue_id not in (None, '') else _vid_def
        except Exception:
            _vid = _vid_def
        with self._lock:
            self._ensure()
            stale_closed = False
            for r in self._data['runs']:
                if r.get('status') != 'open':
                    continue
                if int(r.get('slot', -1)) != int(slot):
                    continue
                # 严禁跨网站账号或跨学号复用未结束账单（防串号）；若同槽遗留了他人 open 账单，先关闭再开新账
                if (owner and r.get('owner') and r.get('owner') != owner) or (
                    account and r.get('account') and r.get('account') != account
                ):
                    now_c = time.time()
                    r['status'] = 'closed'
                    r['outcome'] = 'aborted'
                    r['end_reason'] = 'slot_reassigned'
                    r['ended_at'] = now_c
                    r['ended_local'] = now_local(now_c)
                    r['elapsed_s'] = max(0.0, now_c - float(r.get('started_at') or now_c))
                    r['updated_at'] = now_c
                    stale_closed = True
                    continue
                r.setdefault('events', []).append({
                    'at': time.time(), 'local': now_local(), 'kind': 'reopen',
                    'msg': '复用未结束的 run（source=%s）' % source})
                if account and not r.get('account'):
                    r['account'] = account
                if owner and not r.get('owner'):
                    r['owner'] = owner
                if serial:
                    r['serial'] = serial
                if target_km:
                    r['target_km'] = float(target_km)
                if _ck and not r.get('campus'):
                    r['campus'] = _ck
                if _venue and not r.get('venue'):
                    r['venue'] = _venue
                if _vid is not None and r.get('venue_id') is None:
                    r['venue_id'] = _vid
                self._save_locked()
                return _sanitize_run_view(r)
            seq = int(self._data.get('next_seq') or 1)
            self._data['next_seq'] = seq + 1
            now = time.time()
            rec = {
                'run_id': 'R%s-s%d-%04d' % (datetime.fromtimestamp(now).strftime('%Y%m%d-%H%M%S'),
                                            int(slot), seq),
                'status': 'open',
                'slot': int(slot),
                'serial': serial or '',
                'account': account or '',
                'owner': owner or '',
                'campus': _ck,
                'venue': _venue,
                'venue_id': _vid,
                'source': source,
                'started_at': float(started_at or now),
                'started_local': now_local(started_at or now),
                'ended_at': 0.0,
                'ended_local': '',
                'elapsed_s': 0.0,
                'last_seen_at': now,
                'target_km': float(target_km or 0.0),
                'local_km': 0.0,
                'app_km': 0.0,
                'app_record_km': 0.0,
                'effective_km': 0.0,
                'app_duration_s': 0,
                'pace': '',
                'outcome': 'open',
                'end_reason': '',
                'finish_confirmed': False,
                'app_record': None,
                'app_local': None,
                'local_baseline': None,
                'verification': {'state': 'none', 'attempts': 0, 'last_at': 0.0,
                                 'error': '', 'matched_by': ''},
                'semester_before': None,
                'semester_after': None,
                'valid_count': None,
                'valid_km': None,
                'events': [{'at': now, 'local': now_local(now), 'kind': 'start',
                            'msg': '开跑（source=%s）' % source}],
                'revision': 1,
                'updated_at': now,
            }
            self._data['runs'].insert(0, rec)
            self._data['runs'] = self._data['runs'][:MAX_RUNS]
            self._save_locked()
            return _copy_of(rec)

    # ---------------- 心跳/事件 ----------------
    def heartbeat(self, run_id, km=None, elapsed_s=None, app_km=None, force=False):
        with self._lock:
            r = self._find(run_id)
            if r is None or r.get('status') != 'open':
                return None
            now = time.time()
            r['last_seen_at'] = now
            if elapsed_s is not None:
                r['elapsed_s'] = float(elapsed_s)
            else:
                r['elapsed_s'] = max(float(r.get('elapsed_s') or 0),
                                     now - float(r.get('started_at') or now))
            if km is not None:
                try:
                    r['local_km'] = max(float(r.get('local_km') or 0), float(km))
                except Exception:
                    pass
            if app_km is not None:
                try:
                    k = float(app_km)
                    if 0 <= k <= 50:
                        r['app_km'] = k
                except Exception:
                    pass
            r['updated_at'] = now
            if force or (now - self._last_write) >= HEARTBEAT_WRITE_SEC:
                self._save_locked()
            return _copy_of(r)

    def add_event(self, run_id, kind, msg='', save=True):
        with self._lock:
            r = self._find(run_id)
            if r is None:
                return None
            r.setdefault('events', []).append(
                {'at': time.time(), 'local': now_local(), 'kind': kind, 'msg': msg})
            if len(r['events']) > 200:
                r['events'] = r['events'][-200:]
            r['updated_at'] = time.time()
            if save:
                self._save_locked()
            return _copy_of(r)

    # ---------------- 结束 ----------------
    def close(self, run_id, reason='', outcome='unknown', km=None, app_km=None,
              confirmed=False, extra=None, save=True):
        """结束一笔账。幂等：重复调用只会补充更好的信息，不会重复计数。"""
        with self._lock:
            r = self._find(run_id)
            if r is None:
                return None
            if r.get('status') != 'open':
                # 已结束：只允许把 unknown/aborted 升级为 completed，或补充里程
                if outcome in ('completed', 'invalid') and r.get('outcome') in (
                        'unknown', 'aborted', 'open'):
                    r['outcome'] = outcome
                    r['end_reason'] = reason or r.get('end_reason') or ''
                    r['finish_confirmed'] = bool(confirmed or r.get('finish_confirmed'))
                    if km is not None:
                        try:
                            r['local_km'] = max(float(r.get('local_km') or 0), float(km))
                        except Exception:
                            pass
                    if app_km is not None:
                        try:
                            r['app_km'] = float(app_km)
                        except Exception:
                            pass
                    if not r.get('app_record_km'):
                        r['effective_km'] = max(
                            float(r.get('effective_km') or 0),
                            float(r.get('app_km') or r.get('local_km') or 0))
                    r.setdefault('events', []).append({
                        'at': time.time(), 'local': now_local(), 'kind': 'upgrade',
                        'msg': '结束状态升级为 %s（%s）' % (outcome, reason)})
                    r['revision'] = int(r.get('revision') or 1) + 1
                    r['updated_at'] = time.time()
                    if save:
                        self._save_locked()
                return _copy_of(r)
            now = time.time()
            r['status'] = 'closed'
            r['ended_at'] = now
            r['ended_local'] = now_local(now)
            r['elapsed_s'] = max(float(r.get('elapsed_s') or 0),
                                 now - float(r.get('started_at') or now))
            r['outcome'] = outcome if outcome in OUTCOMES else 'unknown'
            r['end_reason'] = reason or r.get('end_reason') or ''
            r['finish_confirmed'] = bool(confirmed)
            if km is not None:
                try:
                    r['local_km'] = max(float(r.get('local_km') or 0), float(km))
                except Exception:
                    pass
            if app_km is not None:
                try:
                    r['app_km'] = float(app_km)
                except Exception:
                    pass
            if extra and isinstance(extra, dict):
                for ek, ev in extra.items():
                    if ek not in ('run_id', 'status'):
                        r[ek] = ev
            if r['outcome'] == 'aborted' and not r.get('app_record'):
                r['effective_km'] = 0.0
            elif not r.get('effective_km'):
                r['effective_km'] = float(r.get('app_record_km') or r.get('app_km')
                                          or r.get('local_km') or 0)
            r.setdefault('events', []).append({
                'at': now, 'local': now_local(now), 'kind': 'end',
                'msg': '结束：%s（%s）' % (r['outcome'], r['end_reason'])})
            r['revision'] = int(r.get('revision') or 1) + 1
            r['updated_at'] = now
            if save:
                self._save_locked()
            return _copy_of(r)

    def update(self, run_id, save=True, **fields):
        with self._lock:
            r = self._find(run_id)
            if r is None:
                return None
            for k, v in fields.items():
                if k in ('run_id', 'status'):
                    continue
                if k == 'card_key' and v:
                    v = _mask_card_key(v)
                r[k] = v
            r['revision'] = int(r.get('revision') or 1) + 1
            r['updated_at'] = time.time()
            if save:
                self._save_locked()
            return _sanitize_run_view(r)

    # ---------------- 查询 ----------------
    def get(self, run_id):
        with self._lock:
            r = self._find(run_id)
            return _sanitize_run_view(r) if r else None

    def open_runs(self):
        with self._lock:
            self._ensure()
            return [_copy_of(r) for r in self._data['runs'] if r.get('status') == 'open']

    def open_for_slot(self, slot, account=None, owner=None):
        with self._lock:
            self._ensure()
            for r in self._data['runs']:
                if r.get('status') != 'open' or int(r.get('slot', -1)) != int(slot):
                    continue
                if account and r.get('account') != account:
                    continue
                if owner and r.get('owner') != owner:
                    continue
                return _copy_of(r)
            return None

    def last_closed(self, slot=None, account=None, owner=None):
        with self._lock:
            self._ensure()
            cand = []
            for r in self._data['runs']:
                if r.get('status') == 'open':
                    continue
                if slot is not None and int(r.get('slot', -1)) != int(slot):
                    continue
                if account and r.get('account') != account:
                    continue
                if owner and r.get('owner') != owner:
                    continue
                cand.append(r)
            if not cand:
                return None
            cand.sort(key=lambda x: float(x.get('started_at') or 0), reverse=True)
            return _copy_of(cand[0])

    def list(self, limit=50, account=None, owner=None, slot=None, outcome=None,
             status=None, since=None, until=None, owner_or_account=None, campus=None,
             source=None, card_only=False):
        """按条件取账。

        `source`        只取某个来源（`go` / `retry` / `platform_import` …）；
        `card_only`     只取「通过卡密跑的」：必须带 card_id/card_key，且排除平台导入的历史账。
        """
        with self._lock:
            self._ensure()
            out = []
            _viewer_ow = owner_or_account[0] if (owner_or_account is not None) else owner
            _want_campus = str(campus or '').strip()
            _want_source = str(source or '').strip()
            for r in self._data['runs']:
                if owner_or_account is not None:
                    oa_ow, oa_acc = owner_or_account
                    if not ((oa_ow and r.get('owner') == oa_ow)
                            or (oa_acc and r.get('account') == oa_acc)):
                        continue
                if _want_source and str(r.get('source') or '') != _want_source:
                    continue
                if card_only:
                    if not (r.get('card_id') or r.get('card_key')):
                        continue
                    if str(r.get('source') or '') == 'platform_import':
                        continue
                if account and r.get('account') != account:
                    continue
                if owner and r.get('owner') != owner:
                    continue
                if slot is not None and int(r.get('slot', -1)) != int(slot):
                    continue
                if outcome and r.get('outcome') != outcome:
                    continue
                if status and r.get('status') != status:
                    continue
                if _want_campus:
                    rc = (r.get('campus')
                          or campus_from_venue(r.get('venue_id'), r.get('venue'))
                          or campus_from_venue((r.get('app_record') or {}).get('venue_id'),
                                               (r.get('app_record') or {}).get('venue'))
                          or campus_from_venue((r.get('app_local') or {}).get('venue_id')))
                    if rc != _want_campus:
                        continue
                ts = float(r.get('started_at') or 0)
                if since and ts < float(since):
                    continue
                if until and ts > float(until):
                    continue
                out.append(_sanitize_run_view(r, viewer_owner=_viewer_ow))
            out.sort(key=lambda r: float(r.get('started_at') or 0), reverse=True)
            if limit:
                out = out[:int(limit)]
            return out

    def pending_verification(self, limit=20, account=None):
        with self._lock:
            self._ensure()
            out = []
            for r in self._data['runs']:
                if r.get('status') == 'open':
                    continue
                ver = r.get('verification') or {}
                v = ver.get('state')
                if v in ('verified', 'ignored', 'unmatched'):
                    continue
                # 从平台导入且已明确无效（0km/已拒）的记录本来就是平台终态，不再无限补对账
                if (r.get('source') == 'platform_import' and r.get('app_record')
                        and r.get('outcome') == 'invalid' and v != 'pending_upload'):
                    continue
                if account and r.get('account') != account:
                    continue
                out.append(_copy_of(r))
                if limit and len(out) >= int(limit):
                    break
            return out

    @staticmethod
    def _reconcile_success(r):
        """对账成功 = App 里有真实可见记录（距离>0.01）或有效次数/有效里程。

        只有 app_record 的 id 但距离 0.00、App 历史里不显示的（未上传/0km），
        不算对账成功。
        """
        if not r:
            return False
        if r.get('valid_count') is True or r.get('valid_km') is True:
            return True
        ar = r.get('app_record') if isinstance(r.get('app_record'), dict) else {}
        al = r.get('app_local') if isinstance(r.get('app_local'), dict) else {}
        if not ar and not al:
            return False
        try:
            dist = max(float(ar.get('distance') or 0.0),
                       float(al.get('distance') or 0.0))
        except Exception:
            dist = 0.0
        return dist > 0.01

    @staticmethod
    def _is_deletable_error_run(r):
        """未结束不删；对账成功保留；对账失败（含 App 0.00/无 App）可清。

        刚结束的账单默认有 120 秒宽限期（App 记录还没落库时别误删）；
        但 verification 已经是 unmatched/ignored 的账单属于「平台已确认没这笔」，
        宽限期没有意义，手动清理/精确定位删除应立即生效。
        """
        if not r or r.get('status') == 'open':
            return False
        # 平台历史导入记录即使无效/0.00 也是平台真实历史，删掉后下次登录
        # 会被重新导入，出现“每次都新增”的循环。这里永久保留。
        if r.get('source') == 'platform_import':
            return False
        if RunLedger._reconcile_success(r):
            return False
        v = str(((r.get('verification') or {}).get('state')) or '')
        oc = str(r.get('outcome') or 'unknown')
        if v in ('unmatched', 'ignored') and oc in ('aborted', 'unknown'):
            # 中断/未知且平台已确认没这笔：不会再有 App 记录落库，立即允许清理
            return True
        ended = float(r.get('ended_at') or r.get('started_at') or 0)
        if ended and time.time() - ended < 120:
            return False
        return True

    @staticmethod
    def _is_deletable_orphan_run(r, now=None, grace_s=120.0):
        """对账失败账单：App 无记录，或 App 记录 0.00（历史里看不到）。"""
        if not r or r.get('status') == 'open':
            return False
        # 平台历史导入是无删档镜像：保留后 import 才能稳定去重。
        if r.get('source') == 'platform_import':
            return False
        if RunLedger._reconcile_success(r):
            return False
        now = time.time() if now is None else float(now)
        ended = float(r.get('ended_at') or r.get('started_at') or 0)
        if ended and now - ended < float(grace_s or 0):
            return False
        return True

    def delete(self, run_id):
        """删除单条已结束的异常/中断错误记录。返回被删记录或 None（不存在/不允许删除）。"""
        with self._lock:
            self._ensure()
            for i, r in enumerate(self._data['runs']):
                if r.get('run_id') == run_id:
                    if not self._is_deletable_error_run(r):
                        raise ValueError('仅允许清理中断或未入平台的异常记录，不能删除已完成的真实成绩')
                    removed = _copy_of(self._data['runs'].pop(i))
                    self._save_locked()
                    return removed
            return None

    def cleanup_aborted(self, owner=None, account=None, max_km=None, min_age_s=0.0,
                        only_unmatched=False, allow_all=False):
        """清理异常/中断且无平台有效记录的错误账单。

        - max_km=None：手动一键清理，移除该账号所有 aborted/unknown 且无平台有效记录的条目；
        - max_km=0.25, only_unmatched=True, min_age_s=180：后台自动清理明显误触发的极短废记录。
        - 安全保护：owner 和 account 都为空时默认拒绝全站删除，必须显式传 allow_all=True。
        """
        if not owner and not account and not allow_all:
            return []
        now = time.time()
        removed = []
        with self._lock:
            self._ensure()
            kept = []
            for r in self._data['runs']:
                match_scope = True
                if owner and account:
                    r_ow = r.get('owner') or ''
                    match_scope = (r_ow == owner) or (not r_ow and r.get('account') == account)
                elif owner:
                    match_scope = (r.get('owner') == owner)
                elif account:
                    match_scope = (r.get('account') == account)
                if not match_scope or not self._is_deletable_error_run(r):
                    kept.append(r)
                    continue
                if only_unmatched:
                    v = (r.get('verification') or {}).get('state') or ''
                    if v not in ('unmatched', 'ignored'):
                        kept.append(r)
                        continue
                if max_km is not None:
                    km = max(float(r.get('local_km') or 0), float(r.get('app_km') or 0),
                             float(r.get('effective_km') or 0))
                    if km > float(max_km):
                        kept.append(r)
                        continue
                if min_age_s and min_age_s > 0:
                    ended = float(r.get('ended_at') or r.get('started_at') or now)
                    if now - ended < float(min_age_s):
                        kept.append(r)
                        continue
                removed.append(r.get('run_id'))
            if removed:
                self._data['runs'] = kept
                self._save_locked()
        return removed

    def cleanup_orphans(self, owner=None, account=None, max_age_days=0, allow_all=False):
        """清掉完全没有任何 App 记录的已结束账单（距离不限，App 0.00 也保留）。"""
        if not owner and not account and not allow_all:
            return []
        removed = []
        now = time.time()
        max_age = float(max_age_days or 0) * 86400.0
        with self._lock:
            self._ensure()
            kept = []
            for r in self._data['runs']:
                match_scope = True
                if owner and account:
                    r_ow = r.get('owner') or ''
                    match_scope = (r_ow == owner) or (not r_ow and r.get('account') == account)
                elif owner:
                    match_scope = (r.get('owner') == owner)
                elif account:
                    match_scope = (r.get('account') == account)
                if not match_scope or not self._is_deletable_orphan_run(r):
                    kept.append(r)
                    continue
                if max_age > 0:
                    ts = float(r.get('ended_at') or r.get('started_at') or 0)
                    if ts and now - ts > max_age:
                        kept.append(r)
                        continue
                removed.append(r.get('run_id'))
            if removed:
                self._data['runs'] = kept
                self._save_locked()
        return removed

    def summary(self, account=None, owner=None, since=None, until=None, campus=None):
        runs = self.list(limit=0, account=account, owner=owner, since=since, until=until, campus=campus)
        out = {
            'total': 0, 'open': 0, 'completed': 0, 'invalid': 0, 'aborted': 0,
            'unknown': 0, 'valid_count': 0, 'valid_km': 0.0, 'effective_km': 0.0,
            'last_run': None, 'by_account': {}, 'by_campus': {},
        }
        for r in runs:
            out['total'] += 1
            oc = r.get('outcome') or 'unknown'
            if oc == 'open':
                out['open'] += 1
            elif oc in ('completed', 'invalid', 'aborted', 'unknown'):
                out[oc] += 1
            if r.get('valid_count') is True:
                out['valid_count'] += 1
            # 未入平台的中断/未知记录不计入「有效里程」，确保与平台成绩单口径完全一致
            ek = 0.0
            if oc != 'aborted' or r.get('app_record'):
                try:
                    ek = float(r.get('effective_km') or 0)
                except Exception:
                    ek = 0.0
            out['effective_km'] += ek
            if r.get('valid_km') is True:
                out['valid_km'] += ek
            acc = r.get('account') or ''
            b = out['by_account'].setdefault(acc, {
                'account': acc, 'total': 0, 'completed': 0, 'invalid': 0,
                'aborted': 0, 'unknown': 0, 'valid_count': 0, 'effective_km': 0.0,
            })
            b['total'] += 1
            if oc in ('completed', 'invalid', 'aborted', 'unknown'):
                b[oc] += 1
            if r.get('valid_count') is True:
                b['valid_count'] += 1
            b['effective_km'] += ek
            ck = (r.get('campus')
                  or campus_from_venue(r.get('venue_id'), r.get('venue'))
                  or campus_from_venue((r.get('app_record') or {}).get('venue_id'),
                                       (r.get('app_record') or {}).get('venue'))
                  or campus_from_venue((r.get('app_local') or {}).get('venue_id'))
                  or 'unknown')
            bc = out['by_campus'].setdefault(ck, {
                'campus': ck, 'total': 0, 'completed': 0, 'invalid': 0,
                'aborted': 0, 'unknown': 0, 'valid_count': 0, 'effective_km': 0.0,
            })
            bc['total'] += 1
            if oc in ('completed', 'invalid', 'aborted', 'unknown'):
                bc[oc] += 1
            if r.get('valid_count') is True:
                bc['valid_count'] += 1
            bc['effective_km'] += ek
        if runs:
            out['last_run'] = runs[0]
        return out

    def attach_app_record(self, run_id, rec, matched_by='api'):
        """把 App 服务端记录挂到账上：这是最终裁决（次数是否有效、有效里程）。"""
        with self._lock:
            r = self._find(run_id)
            if r is None:
                return None
            rec = dict(rec or {})
            r['app_record'] = rec
            try:
                _dist = float(rec.get('distance') or 0)
            except Exception:
                _dist = 0.0
            try:
                _vd = float(rec.get('valid_distance') or 0)
            except Exception:
                _vd = 0.0
            r['app_record_km'] = _dist
            if rec.get('distance_alive') is False:
                r['effective_km'] = 0.0
            elif _vd > 0:
                r['effective_km'] = _vd
            elif rec.get('distance') is not None:
                r['effective_km'] = _dist
            if rec.get('time_s'):
                try:
                    r['app_duration_s'] = int(rec['time_s'])
                except Exception:
                    pass
            if rec.get('pace'):
                r['pace'] = str(rec['pace'])
            _ck = rec.get('campus') or campus_from_venue(rec.get('venue_id'), rec.get('venue'))
            if _ck and not r.get('campus'):
                r['campus'] = _ck
            if rec.get('venue') and not r.get('venue'):
                r['venue'] = str(rec['venue'])
            elif _ck and not r.get('venue'):
                r['venue'] = CAMPUS_TO_VENUE.get(_ck, ('', None))[0]
            if rec.get('venue_id') is not None and r.get('venue_id') is None:
                r['venue_id'] = rec.get('venue_id')
            r['valid_count'] = bool(rec.get('num_alive')) if rec.get('num_alive') is not None else None
            r['valid_km'] = bool(rec.get('distance_alive')) if rec.get('distance_alive') is not None else None
            _rs = str(rec.get('record_status') or '')
            _st = str(rec.get('status') or '').lower()
            _is_bad = (
                rec.get('distance_alive') is False
                or rec.get('num_alive') is False
                or ('无效' in _rs) or ('违规' in _rs)
                or _st in ('refuse', 'illegal', 'invalid')
            )
            if r.get('outcome') in ('unknown', 'aborted', 'open', 'invalid'):
                if _is_bad:
                    r['outcome'] = 'invalid'
                else:
                    r['outcome'] = 'completed' if (rec.get('distance_alive') or _dist > 0) else 'invalid'
            if r.get('outcome') == 'completed' and _is_bad:
                r['outcome'] = 'invalid'
            _pending_upload = (_rs == '未上传' or _st in ('uploaded', 'auditing') or '审核中' in _rs)
            r['verification'] = {
                'state': 'pending_upload' if _pending_upload else 'verified',
                'attempts': int((r.get('verification') or {}).get('attempts') or 1),
                'last_at': time.time(), 'error': '',
                'matched_by': matched_by or 'api',
            }
            if r.get('status') == 'open':
                # 有服务端记录说明 App 已经结束本次跑步
                r['status'] = 'closed'
                r['ended_at'] = r.get('ended_at') or time.time()
                r['ended_local'] = r.get('ended_local') or now_local(r['ended_at'])
                r['finish_confirmed'] = True
            r.setdefault('events', []).append({
                'at': time.time(), 'local': now_local(), 'kind': 'verify',
                'msg': '已对上 App 记录 id=%s %s km（%s）' % (
                    rec.get('id'), rec.get('distance'), rec.get('record_status'))})
            r['revision'] = int(r.get('revision') or 1) + 1
            r['updated_at'] = time.time()
            self._save_locked()
            return _copy_of(r)

    def attach_local_record(self, run_id, row, matched_by='rundata.db'):
        """App 本地 rundata.db 的行：证明 App 已确认结束（还没上传也算）。"""
        with self._lock:
            r = self._find(run_id)
            if r is None:
                return None
            row = _strip_local_points(dict(row or {}))
            r['app_local'] = row
            try:
                km = float(row.get('distance') or 0)
                if km > 0:
                    r['app_km'] = max(float(r.get('app_km') or 0), km)
                    r['effective_km'] = km
            except Exception:
                pass
            if row.get('time_s'):
                try:
                    r['app_duration_s'] = int(row['time_s'])
                except Exception:
                    pass
            if row.get('pace'):
                r['pace'] = str(row['pace'])
            _lvid = row.get('venue_id')
            _lck = campus_from_venue(_lvid)
            if _lvid is not None and r.get('venue_id') is None:
                r['venue_id'] = _lvid
            if _lck and not r.get('campus'):
                r['campus'] = _lck
            if _lck and not r.get('venue'):
                r['venue'] = CAMPUS_TO_VENUE.get(_lck, ('', None))[0]
            try:
                _lkm = float(row.get('distance') or 0)
            except Exception:
                _lkm = 0.0
            _local_outcome = 'completed' if _lkm >= VALID_MIN_KM else 'invalid'
            if r.get('status') == 'open':
                r['status'] = 'closed'
                r['ended_at'] = time.time()
                r['ended_local'] = now_local()
                r['finish_confirmed'] = True
                r['outcome'] = _local_outcome
                r['end_reason'] = r.get('end_reason') or 'app_local_record'
            if r.get('outcome') in ('aborted', 'unknown', 'open'):
                r['outcome'] = _local_outcome
            v = r.setdefault('verification', {})
            if v.get('state') != 'verified':
                v['state'] = 'pending'
                v['last_at'] = time.time()
                v['matched_by'] = matched_by
            r.setdefault('events', []).append({
                'at': time.time(), 'local': now_local(), 'kind': 'local_record',
                'msg': 'App 本地记录已生成 runId=%s %.2fkm' % (
                    row.get('run_id'), float(row.get('distance') or 0))})
            r['revision'] = int(r.get('revision') or 1) + 1
            r['updated_at'] = time.time()
            self._save_locked()
            return _copy_of(r)

    def import_platform_records(self, records, account='', owner='', slot=None):
        """把 App 服务端历史成绩导入账本（幂等，按平台记录 id 去重）。

        这样「平台 14 次 / 账本 0 次」会在首次同步后对齐；后续真实跑步再长出来。
        slot 只用于面板按槽位展示，历史记录本身仍以 account 为准。
        """
        imported = 0
        skipped = 0
        updated = 0
        with self._lock:
            self._ensure()
            by_ext = {}
            by_rid = {}
            for _r in self._data['runs']:
                _ext = str(_r.get('external_id') or '')
                if _ext:
                    by_ext[_ext] = _r
                _ar = _r.get('app_record')
                if isinstance(_ar, dict) and _ar.get('id') is not None:
                    by_rid[str(_ar.get('id'))] = _r
            now = time.time()
            for rec in records or []:
                rid = rec.get('id')
                if rid is None:
                    continue
                key = 'platform:%s' % rid
                rs = str(rec.get('record_status') or '')
                ex = str(rec.get('status') or '')
                num_alive = rec.get('num_alive')
                dist_alive = rec.get('distance_alive')
                # 负面/无效判定优先于正向判定，与 attach_app_record 保持一致
                if (rs in ('无效', 'illegal', 'auditing')
                        or ex in ('refuse', 'illegal', 'auditing')
                        or num_alive is False or dist_alive is False):
                    outcome = 'invalid'
                elif rs == '有效' or ex == 'success' or num_alive is True:
                    outcome = 'completed'
                else:
                    outcome = 'unknown'
                _rc_vid = rec.get('venue_id')
                _rc_venue = str(rec.get('venue') or '').strip()
                _rc_campus = rec.get('campus') or campus_from_venue(_rc_vid, _rc_venue)
                if _rc_campus and not _rc_venue:
                    _rc_venue = CAMPUS_TO_VENUE.get(_rc_campus, ('', None))[0]
                if _rc_campus and _rc_vid is None:
                    _rc_vid = CAMPUS_TO_VENUE.get(_rc_campus, ('', None))[1]
                _pend_up = (rs == '未上传' or ex == 'uploaded')
                _existing = by_ext.get(key) or by_rid.get(str(rid))
                if _existing is not None:
                    if _existing.get('source') == 'platform_import':
                        _v = _f(rec.get('valid_distance'))
                        _d = _f(rec.get('distance'))
                        _dur = int(_f(rec.get('time_s')))
                        _new_vc = (bool(num_alive) if num_alive is not None else (outcome == 'completed'))
                        _new_vk = (bool(dist_alive) if dist_alive is not None else (outcome == 'completed'))
                        _new_eff = (0.0 if dist_alive is False else (_v if _v > 0 else _d))
                        _old_vstate = str((_existing.get('verification') or {}).get('state') or '')
                        # 已经收敛（ignored/unmatched）的旧未上传占位不再覆写回 pending_upload，防饿死新场对账
                        if _pend_up and _old_vstate in ('ignored', 'unmatched'):
                            _new_vstate = _old_vstate
                        else:
                            _new_vstate = 'pending_upload' if _pend_up else 'verified'
                        _changed = (
                            _existing.get('outcome') != outcome
                            or _existing.get('valid_count') != _new_vc
                            or _existing.get('valid_km') != _new_vk
                            or abs(float(_existing.get('effective_km') or 0) - _new_eff) > 1e-4
                            or abs(float(_existing.get('app_record_km') or 0) - _d) > 1e-4
                            or _old_vstate != _new_vstate
                            or (_rc_campus and not _existing.get('campus'))
                            or (_rc_venue and not _existing.get('venue'))
                            or (_rc_vid is not None and _existing.get('venue_id') is None)
                        )
                        if _changed:
                            _existing['app_record'] = rec
                            _existing['app_record_km'] = _d
                            if _dur:
                                _existing['app_duration_s'] = _dur
                            if rec.get('pace'):
                                _existing['pace'] = str(rec.get('pace'))
                            if _rc_campus and not _existing.get('campus'):
                                _existing['campus'] = _rc_campus
                            if _rc_venue and not _existing.get('venue'):
                                _existing['venue'] = _rc_venue
                            if _rc_vid is not None and _existing.get('venue_id') is None:
                                _existing['venue_id'] = _rc_vid
                            _existing['outcome'] = outcome
                            _existing['valid_count'] = _new_vc
                            _existing['valid_km'] = _new_vk
                            _existing['effective_km'] = _new_eff
                            _existing['verification'] = {
                                'state': _new_vstate,
                                'attempts': int((_existing.get('verification') or {}).get('attempts') or 1),
                                'last_at': now, 'error': '',
                                'matched_by': 'platform_import',
                            }
                            _sts = _f(rec.get('start_ts'))
                            _existing['ended_at'] = (
                                (_sts + _dur) if (_sts and _dur)
                                else (_sts or _existing.get('ended_at')))
                            _existing['ended_local'] = now_local(_existing['ended_at'])
                            if slot is not None:
                                _existing['slot'] = int(slot)
                            _existing['updated_at'] = now
                            updated += 1
                    skipped += 1
                    continue
                # 防抢占：如果本学号存在尚未绑定 app_record 的真实跑步场次且时间/里程能匹配此平台记录，
                # 绝不先插 P<rid> 占位抢走 id（避免 verify_run_async 将其计入 used_ids 导致有效跑被误退卡！）
                if account:
                    _rec_ts = _f(rec.get('start_ts')) or parse_local(rec.get('start_time')) or 0.0
                    _has_unmatched_real = False
                    for _cand in self._data['runs']:
                        if _cand.get('source') == 'platform_import':
                            continue
                        if _cand.get('account') != account or _cand.get('app_record'):
                            continue
                        _cts = float(_cand.get('started_at') or 0)
                        if _rec_ts and _cts and abs(_rec_ts - _cts) <= 1800:
                            _has_unmatched_real = True
                            break
                    if _has_unmatched_real:
                        skipped += 1
                        continue
                start_ts = _f(rec.get('start_ts')) or parse_local(rec.get('start_time')) or 0.0
                dur = int(_f(rec.get('time_s')))
                dist = _f(rec.get('distance'))
                vdist = _f(rec.get('valid_distance'))
                eff_km = (0.0 if dist_alive is False
                          else (vdist if vdist > 0 else dist))
                run_id = 'P%s' % rid
                if self._find(run_id) is not None:
                    run_id = 'P%s-%d' % (rid, int(now))
                item = {
                    'run_id': run_id,
                    'status': 'closed',
                    'slot': int(slot) if slot is not None else -1,
                    'serial': '',
                    'account': account or '',
                    'owner': owner or '',
                    'campus': _rc_campus,
                    'venue': _rc_venue,
                    'venue_id': _rc_vid,
                    'source': 'platform_import',
                    'external_id': key,
                    'started_at': start_ts or now,
                    'started_local': now_local(start_ts or now),
                    'ended_at': ((start_ts + dur) if start_ts and dur
                                 else (start_ts or now)),
                    'ended_local': now_local((start_ts + dur) if start_ts and dur
                                             else (start_ts or now)),
                    'elapsed_s': float(dur),
                    'last_seen_at': now,
                    'target_km': 0.0,
                    'local_km': dist,
                    'app_km': dist,
                    'app_record_km': dist,
                    'effective_km': eff_km,
                    'app_duration_s': dur,
                    'pace': rec.get('pace') or '',
                    'outcome': outcome,
                    'end_reason': 'platform_import',
                    'finish_confirmed': True,
                    'app_record': rec,
                    'app_local': None,
                    'local_baseline': None,
                    'verification': {'state': 'pending_upload' if _pend_up else 'verified',
                                     'attempts': 1, 'last_at': now, 'error': '',
                                     'matched_by': 'platform_import'},
                    'semester_before': None,
                    'semester_after': None,
                    'valid_count': (bool(num_alive) if num_alive is not None
                                    else (outcome == 'completed')),
                    'valid_km': (bool(dist_alive) if dist_alive is not None
                                 else (outcome == 'completed')),
                    'events': [{'at': now, 'local': now_local(now), 'kind': 'import',
                                'msg': '从平台成绩单导入（id=%s, %s）' % (rid, rs or ex)}],
                    'revision': 1,
                    'updated_at': now,
                }
                self._data['runs'].append(item)
                by_ext[key] = item
                by_rid[str(rid)] = item
                imported += 1
            if imported or updated:
                # 淘汰优先级：先保进行中(open)与真实付费跑账(source!='platform_import')，再保留最新 platform_import
                self._data['runs'].sort(
                    key=lambda r: (2 if r.get('status') == 'open' else (1 if r.get('source') != 'platform_import' else 0),
                                   float(r.get('started_at') or 0)),
                    reverse=True)
                self._data['runs'] = self._data['runs'][:MAX_RUNS]
                # 展示顺序仍保持按时间倒序（open 置顶）
                self._data['runs'].sort(
                    key=lambda r: (1 if r.get('status') == 'open' else 0,
                                   float(r.get('started_at') or 0)),
                    reverse=True)
                self._save_locked()
            return {'imported': imported, 'skipped': skipped, 'updated': updated}

    def set_verification(self, run_id, state, error='', attempts=None,
                         matched_by='', save=True):
        with self._lock:
            r = self._find(run_id)
            if r is None:
                return None
            v = r.setdefault('verification', {})
            v['state'] = state
            v['last_at'] = time.time()
            v['error'] = str(error or '')[:500]
            if attempts is not None:
                v['attempts'] = int(attempts)
            if matched_by:
                v['matched_by'] = matched_by
            r['updated_at'] = time.time()
            if save:
                self._save_locked()
            return _copy_of(r)


# --------------------------------------------------------------------------- #
# App 自身记录的读取（本地 SQLite + 服务端 API）
# --------------------------------------------------------------------------- #
def _decode_kv(value):
    """DCStorage 的 value 可能是原始字符串，也可能是 {"type":..,"data":..}。"""
    if value is None:
        return None
    s = str(value)
    try:
        j = json.loads(s)
        if isinstance(j, dict):
            if 'data' in j:
                return j['data']
            if 'type' in j:
                return None
        return j
    except Exception:
        return s


def normalize_record(item):
    info = (item or {}).get('info') or {}
    run = (item or {}).get('runInfo') or {}
    start = info.get('startTime') or ''
    ts = parse_local(start)
    try:
        dist = float(run.get('distance') or 0)
    except Exception:
        dist = 0.0
    try:
        valid = float(run.get('validDistance') or 0)
    except Exception:
        valid = 0.0
    try:
        tsec = int(info.get('time') or 0)
    except Exception:
        tsec = 0
    vid = info.get('venueId') if info.get('venueId') is not None else run.get('venueId')
    vname = str(info.get('venueName') or run.get('venueName') or info.get('address') or '').strip()
    ck = campus_from_venue(vid, vname)
    if ck and not vname:
        vname = CAMPUS_TO_VENUE.get(ck, ('', None))[0]
    return {
        'id': info.get('id'),
        'start_time': start,
        'start_ts': ts,
        'end_time': info.get('endTime') or '',
        'status': info.get('exerciseStatus') or '',
        'record_status': info.get('recordStatus') or '',
        'remark': info.get('remark') or '',
        'num_alive': info.get('numAlive'),
        'distance_alive': info.get('distanceAlive'),
        'distance': dist,
        'valid_distance': valid,
        'time_s': tsec,
        'pace': run.get('speed') or '',
        'event_id': info.get('eventId'),
        'event_name': info.get('eventName') or '',
        'venue_id': vid,
        'venue': vname,
        'campus': ck,
        'raw': {'id': info.get('id'), 'startTime': start,
                'exerciseStatus': info.get('exerciseStatus'),
                'recordStatus': info.get('recordStatus'),
                'remark': info.get('remark'),
                'venueId': vid, 'venueName': vname},
    }


def match_record(run, records, used_ids=None, max_delta_s=1800,
                 time_only_s=180):
    """按开跑时间 + 里程把账本 run 匹配到 App 记录。

    优先时间+里程都吻合；如果本地里程和 App 差太多（OCR/轨迹少算），
    退化为「时间很近（±3 分钟）+ 非 0 里程」的唯一候选，避免整笔丢对账。
    自动忽略尚未上传完成的占位记录（未上传/uploaded），防止提前中止轮询并触发误退卡。
    """
    used_ids = set(str(x) for x in (used_ids or ()))
    r_start = float((run or {}).get('started_at') or 0)
    local_km = max(float((run or {}).get('local_km') or 0),
                   float((run or {}).get('app_km') or 0))
    best = None
    best_score = 1e18

    def _is_unuploaded(rec):
        rs = str(rec.get('record_status') or '').strip()
        st = str(rec.get('status') or '').strip().lower()
        return rs == '未上传' or st == 'uploaded'

    for rec in records or []:
        if rec.get('id') is not None and str(rec['id']) in used_ids:
            continue
        if _is_unuploaded(rec):
            continue
        ts = float(rec.get('start_ts') or 0)
        if not ts:
            continue
        dt = abs(ts - r_start)
        if dt > max_delta_s:
            continue
        dist = float(rec.get('distance') or 0)
        if local_km > 0:
            dkm = abs(dist - local_km)
            # 本地轨迹里程会少算/多算一点；给 0.5km 或 15% 容差
            if dkm > max(0.5, 0.15 * local_km):
                continue
        else:
            # 没有本地里程时只接受非 0 的记录（0 公里多半是中途退出/未上传占位）
            if dist <= 0:
                continue
            dkm = 0.0
        # 时间优先，其次里程；避免把上一笔/下一笔匹配进来
        score = dt + dkm * 600.0
        if score < best_score:
            best_score = score
            best = rec
    if best is not None:
        return best
    # 退化：仅对有效起跑里程（>=0.5km）允许时间很近且里程 > 0 的唯一候选，避免 0.1km 中断场抢走下一场正常跑
    if local_km >= 0.5 and time_only_s:
        cands = []
        for rec in records or []:
            if rec.get('id') is not None and str(rec['id']) in used_ids:
                continue
            if _is_unuploaded(rec):
                continue
            ts = float(rec.get('start_ts') or 0)
            if not ts or abs(ts - r_start) > time_only_s:
                continue
            if float(rec.get('distance') or 0) <= 0:
                continue
            cands.append((abs(ts - r_start), rec))
        if len(cands) == 1:
            return cands[0][1]
    return None


class SessionExpiredError(RuntimeError):
    """平台接口明确返回登录失效/过期（HTTP 401/403 或 statusCode=-3 等）。"""

    def __init__(self, msg='登录信息已失效', code=None):
        super().__init__(msg)
        self.code = code


def is_session_expired_payload(parsed):
    """判断平台 JSON 响应是否明确表示登录态已失效/被顶号。

    数智体育平台在 token 失效时通常返回 HTTP 200 +
    ``{"statusCode": -3, "message": "您的登录信息已失效！"}``（无 ``success`` 字段）。
    """
    if not isinstance(parsed, dict):
        return False, ''
    sc = parsed.get('statusCode')
    msg = str(parsed.get('message') or parsed.get('msg') or parsed.get('failMsg') or '').strip()
    _kw = ('登录', 'token', 'Token', '失效', '过期')
    if sc is not None:
        try:
            sci = int(sc)
        except Exception:
            sci = None
        if sci in (-3, 401, 403):
            return True, msg or ('登录信息已失效（statusCode=%s）' % sci)
        if sci is not None and sci != 1 and any(k in msg for k in _kw):
            return True, msg
    if parsed.get('success') is False:
        if any(k in msg for k in _kw):
            return True, msg or '登录信息已失效'
    return False, ''


class AppClient:
    """从模拟器里拿 App 的 token / 本地库，并直接查服务端记录。

    为什么要读模拟器：App 的请求头 token 存在 DCStorage（HTML5+ storage）里，
    服务端 API 是 `/tyapi/mobile/exerciseRecord/*`，响应是 GBK。拿到 token 后
    可以直接用 urllib 查询，不受截图 OCR 识别率影响。
    """

    def __init__(self, serial, adb=None, timeout=12):
        self.serial = serial
        self.adb = adb or ADB
        self.timeout = timeout
        self._lock = threading.RLock()
        self._kv_cache = None
        self._kv_ts = 0.0
        self._identity_cache = None
        self._identity_ts = 0.0
        self._term_cache = None
        self._term_ts = 0.0

    # ---------------- adb 小工具 ----------------
    def _shell_su(self, cmd, timeout=None):
        full = 'su -c ' + shlex.quote(cmd)
        flags = 0x08000000 if os.name == 'nt' else 0
        return subprocess.run([self.adb, '-s', self.serial, 'shell', full],
                              capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=timeout or self.timeout,
                              creationflags=flags)

    @staticmethod
    def _unlink_db(path):
        if not path:
            return
        try:
            td = os.path.abspath(tempfile.gettempdir())
            ap = os.path.abspath(path)
            if os.path.commonpath([td, ap]) != td or not os.path.basename(ap).startswith('shuzhi_'):
                return
        except Exception:
            return
        for suf in ('', '-wal', '-shm'):
            try:
                if os.path.exists(path + suf):
                    os.unlink(path + suf)
            except Exception:
                pass

    def _pull_file(self, src, tag):
        """把 root 才能读的文件复制到 /data/local/tmp 再 pull 下来；SQLite 文件同时拉 -wal/-shm。"""
        with_wal = str(src or '').endswith('.db') or tag in ('dcstorage', 'rundata')
        remote = '/data/local/tmp/shuzhi_%s_%d_%s' % (
            tag, int(time.time() * 1000), uuid.uuid4().hex[:6])
        if with_wal:
            cmd = (
                'cp {s} {r} && chmod 644 {r}; '
                'if [ -f {s}-wal ]; then cp {s}-wal {r}-wal && chmod 644 {r}-wal; fi; '
                'if [ -f {s}-shm ]; then cp {s}-shm {r}-shm && chmod 644 {r}-shm; fi; '
                'test -f {r}'
            ).format(s=shlex.quote(src), r=shlex.quote(remote))
        else:
            cmd = 'cp %s %s && chmod 644 %s' % (shlex.quote(src), shlex.quote(remote), shlex.quote(remote))
        local = ''
        flags = 0x08000000 if os.name == 'nt' else 0
        try:
            r = self._shell_su(cmd, timeout=self.timeout)
            if r.returncode != 0:
                return ''
            fd, local = tempfile.mkstemp(prefix='shuzhi_%s_' % tag, suffix='.db')
            os.close(fd)
            r = subprocess.run([self.adb, '-s', self.serial, 'pull', remote, local],
                               capture_output=True, text=True, encoding='utf-8',
                               errors='replace', timeout=self.timeout, creationflags=flags)
            if r.returncode != 0 or not os.path.exists(local):
                self._unlink_db(local)
                return ''
            if with_wal:
                for suf in ('-wal', '-shm'):
                    try:
                        subprocess.run([self.adb, '-s', self.serial, 'pull', remote + suf, local + suf],
                                       capture_output=True, timeout=6, creationflags=flags)
                    except Exception:
                        pass
            return local
        except Exception:
            self._unlink_db(local)
            return ''
        finally:
            rm_cmd = 'rm -f %s %s %s' % (
                shlex.quote(remote), shlex.quote(remote + '-wal'), shlex.quote(remote + '-shm'))
            try:
                self._shell_su(rm_cmd, timeout=8)
            except Exception:
                try:
                    subprocess.run([self.adb, '-s', self.serial, 'shell', 'rm', '-f',
                                    remote, remote + '-wal', remote + '-shm'],
                                   capture_output=True, timeout=8, creationflags=flags)
                except Exception:
                    pass

    @staticmethod
    def _query_sqlite(path, sql, params=()):
        con = None
        try:
            from pathlib import Path
            # 若拉取了 -wal 文件，用默认读写模式打开才能让 SQLite 合并 WAL 里的最新提交
            if os.path.exists(path + '-wal'):
                con = sqlite3.connect(path, timeout=3)
            else:
                uri = Path(path).as_uri() + '?mode=ro'
                con = sqlite3.connect(uri, uri=True, timeout=3)
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute(sql, params)]
        except Exception:
            return []
        finally:
            try:
                if con is not None:
                    con.close()
            except Exception:
                pass

    # ---------------- App 本地 storage ----------------
    def read_kv(self, force=False):
        with self._lock:
            now = time.time()
            if not force and self._kv_cache is not None and now - self._kv_ts < 60:
                return dict(self._kv_cache)
            path = self._pull_file(_dc_path(), 'dcstorage')
            kv = {}
            if path:
                try:
                    tables = self._query_sqlite(
                        path, "select name from sqlite_master where type='table'")
                    for t in tables:
                        name = t.get('name') or ''
                        if not name.endswith('_storage'):
                            continue
                        rows = self._query_sqlite(
                            path, 'select key, value from "%s"' % name.replace('"', '""'))
                        for row in rows:
                            kv[row.get('key')] = _decode_kv(row.get('value'))
                finally:
                    self._unlink_db(path)
            if kv:
                self._kv_cache = kv
                self._kv_ts = now
            return kv

    def identity(self, force=False):
        with self._lock:
            now = time.time()
            if not force and self._identity_cache is not None and now - self._identity_ts < 60:
                return dict(self._identity_cache)
            kv = self.read_kv(force=force)
            token = kv.get('sysToken')
            uid = kv.get('id')
            if not token or uid is None:
                # App 正在启动/写 DCStorage 时偶尔会读到空库；稍等重试一次
                try:
                    time.sleep(0.4)
                except Exception:
                    pass
                kv = self.read_kv(force=True)
                token = kv.get('sysToken')
                uid = kv.get('id')
            try:
                uid = int(uid)
            except Exception:
                pass
            base = kv.get('configUrl') or _profile().api_base_url or ''
            if base and not base.startswith('http'):
                base = 'https://' + base
            base = str(base).rstrip('/')
            ident = {'token': token, 'user_id': uid, 'base': base,
                     'job_num': str(kv.get('jobNum') or ''),
                     'name': kv.get('name') or '',
                     'ok': bool(token and uid)}
            if ident.get('ok'):
                self._identity_cache = ident
                self._identity_ts = now
            return ident

    def invalidate(self):
        """登录/退出/切号后清掉 token 与本地库缓存。"""
        with self._lock:
            self._kv_cache = None
            self._kv_ts = 0.0
            self._identity_cache = None
            self._identity_ts = 0.0
            self._term_cache = None
            self._term_ts = 0.0

    # ---------------- 服务端 API ----------------
    @staticmethod
    def _safe_base_url(base, resolve_dns=True):
        import ipaddress
        import socket
        from urllib.parse import urlparse
        try:
            u = urlparse(str(base or '').strip())
            allow_http = (os.environ.get('SHUZHI_ALLOW_HTTP_APP_URL') or '').strip() in ('1', 'true', 'yes')
            allowed_schemes = ('http', 'https') if allow_http else ('https',)
            if u.scheme not in allowed_schemes or not u.hostname:
                return False
            if u.username or u.password:
                return False
            host = u.hostname.strip().lower().rstrip('.')
            if not host or host in ('localhost', 'localhost.localdomain') or host.endswith('.local'):
                return False
            # 域名白名单约束：优先使用环境变量 SHUZHI_ALLOWED_APP_HOSTS，
            # 其次使用 school_profile.json 的 api.base_url 域名；未配置时放行公网 HTTPS 主机。
            raw_allow = (os.environ.get('SHUZHI_ALLOWED_APP_HOSTS') or '').strip()
            if not raw_allow:
                cfg_base = _profile().api_base_url
                if cfg_base:
                    cfg_host = (urlparse(cfg_base).hostname or '').strip().lower().rstrip('.')
                    if cfg_host:
                        raw_allow = cfg_host
            if raw_allow and raw_allow != '*':
                allowed_suffixes = [x.strip().lower().lstrip('.') for x in raw_allow.split(',') if x.strip()]
                if allowed_suffixes and not any(host == sf or host.endswith('.' + sf) for sf in allowed_suffixes):
                    return False
            # 拦截非标准 IPv4 字面量（十进制/八进制/十六进制/简写如 127.1）
            if re.match(r'^(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}$', host):
                try:
                    ip = ipaddress.ip_address(host)
                except ValueError:
                    return False
                return bool(ip.is_global)
            try:
                ip = ipaddress.ip_address(host)
                return bool(ip.is_global)
            except ValueError:
                pass
            if resolve_dns:
                port = u.port or (443 if u.scheme == 'https' else 80)
                try:
                    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                except OSError:
                    return False
                if not infos:
                    return False
                for _fam, _type, _proto, _canon, sockaddr in infos:
                    rip = ipaddress.ip_address(sockaddr[0])
                    if not rip.is_global:
                        return False
            return True
        except Exception:
            return False

    def _request(self, method, path, data=None, _retried=False):
        ident = self.identity(force=_retried)
        if not ident.get('ok'):
            raise RuntimeError('App 未登录或读不到 sysToken/id')
        if not self._safe_base_url(ident.get('base')):
            raise RuntimeError('非法平台地址 configUrl，已拒绝请求')
        pref = _profile().api_prefix
        if pref and pref != '/tyapi/mobile' and path.startswith('/tyapi/mobile/'):
            path = pref + path[len('/tyapi/mobile'):]
        url = ident['base'] + path
        headers = {'token': ident['token'], 'Accept-Encoding': 'identity'}
        body = None
        if method == 'POST':
            body = json.dumps(data if data is not None else {}, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json;charset=UTF-8'
        req = urllib.request.Request(url, data=body, method=method, headers=headers)

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                raise urllib.error.HTTPError(req.full_url, code, 'redirect blocked: ' + msg, headers, fp)

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        max_resp_bytes = 4 * 1024 * 1024
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                try:
                    raw = resp.read(max_resp_bytes + 1)
                except TypeError:
                    raw = resp.read()
                if len(raw) > max_resp_bytes:
                    raise RuntimeError('App API 响应体超过 4MB 上限，已截断拒绝')
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                self.invalidate()
                if not _retried:
                    return self._request(method, path, data=data, _retried=True)
                raise SessionExpiredError('平台返回 HTTP %s（登录信息已失效）' % e.code, code=e.code)
            raise
        except Exception:
            # 普通网络抖动/超时不清空本地 token 缓存，防止引发全槽 ADB 拉库风暴
            raise
        text = None
        for enc in ('utf-8', 'gbk', 'gb18030'):
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            text = raw.decode('utf-8', 'replace')
        try:
            parsed = json.loads(text)
        except Exception:
            raise RuntimeError('App API 返回非 JSON：%s' % text[:160])
        expired, exp_msg = is_session_expired_payload(parsed)
        if expired:
            self.invalidate()
            if not _retried:
                return self._request(method, path, data=data, _retried=True)
            raise SessionExpiredError(exp_msg or '您的登录信息已失效',
                                      code=(parsed.get('statusCode') if isinstance(parsed, dict) else None))
        return parsed

    def _post(self, path, data, _retried=False):
        return self._request('POST', path, data=data, _retried=_retried)

    def _get(self, path, _retried=False):
        return self._request('GET', path, data=None, _retried=_retried)

    @staticmethod
    def _payload_ok(j):
        if not isinstance(j, dict):
            return False
        sc = j.get('statusCode')
        if sc is not None:
            try:
                if int(sc) != 1:
                    return False
            except Exception:
                return False
        if j.get('success') is False:
            return False
        return True

    def current_semester(self, force=False, ttl=3600.0):
        """获取平台当前学期（GET /tyapi/mobile/teaching/semester 中 isCurrent=true 的条目）。"""
        now = time.time()
        with self._lock:
            if not force and self._term_cache is not None and (now - self._term_ts) < float(ttl):
                return dict(self._term_cache)
        j = self._get('/tyapi/mobile/teaching/semester')
        if not self._payload_ok(j):
            return None
        items = j.get('obj')
        if not isinstance(items, list):
            return None
        cur = None
        for it in items:
            if isinstance(it, dict) and it.get('isCurrent') is True:
                cur = {
                    'id': it.get('id'),
                    'name': str(it.get('name') or it.get('termName') or '').strip(),
                    'start_time': it.get('startTime'),
                    'end_time': it.get('endTime'),
                }
                break
        if cur:
            with self._lock:
                self._term_cache = cur
                self._term_ts = now
            return dict(cur)
        return None

    def semester_exercise_list(self):
        """App 首页目标卡片列表（含「总目标」和各本学期项目目标，带真实 vioNum）。"""
        ident = self.identity()
        if not ident.get('ok'):
            return None
        j = self._post('/tyapi/mobile/exerciseRecord/getSemesterExerciseList',
                       {'userId': ident['user_id']})
        if not self._payload_ok(j):
            return None
        obj = j.get('obj')
        return obj if isinstance(obj, list) else None

    def history_list(self):
        """App「历史汇总」（顶层为总计，exerciseResList 为按学期拆分的 vioNum/次数/里程）。"""
        ident = self.identity()
        if not ident.get('ok'):
            return None
        j = self._post('/tyapi/mobile/exerciseRecord/getHistoryList',
                       {'userId': ident['user_id']})
        if not self._payload_ok(j):
            return None
        obj = j.get('obj')
        return obj if isinstance(obj, dict) else None

    @staticmethod
    def _is_total_goal_item(it):
        if not isinstance(it, dict):
            return False
        info = it.get('info') if isinstance(it.get('info'), dict) else {}
        ename = str(info.get('eventName') or '').strip()
        td = str(it.get('targetDistanceText') or '').strip()
        tn = str(it.get('targetNumberText') or '').strip()
        return ename == '总目标' or ('总目标' in td) or ('总目标' in tn)

    @classmethod
    def _is_current_term_goal_item(cls, it):
        if not isinstance(it, dict) or cls._is_total_goal_item(it):
            return False
        info = it.get('info') if isinstance(it.get('info'), dict) else {}
        td = str(it.get('targetDistanceText') or '').strip()
        tn = str(it.get('targetNumberText') or '').strip()
        return ('本学期' in td) or ('本学期' in tn) or (info.get('eventId') is not None)

    def current_semester_violations(self):
        """仅统计当前学期的违规次数（严格排除「总目标」与往期学期）。

        优先读取 App 首页 `getSemesterExerciseList` 中排除「总目标」后的本学期目标项；
        若无本学期目标项，则用 `teaching/semester`（isCurrent=true）精确匹配
        `getHistoryList.exerciseResList` 的当前学期条目。
        """
        ident = self.identity()
        if not ident.get('ok'):
            return None

        # 1) App 首页目标卡片（与学生看到的「本学期目标」卡片完全一致，排除「总目标」）
        try:
            items = self.semester_exercise_list()
        except SessionExpiredError:
            raise
        except Exception:
            items = None

        if isinstance(items, list):
            total_items = [it for it in items if self._is_total_goal_item(it)]
            term_items = [it for it in items if self._is_current_term_goal_item(it)]
            total_vio = (sum(int(it.get('vioNum') or 0) for it in total_items)
                         if total_items else None)
            if term_items:
                vio = sum(int(it.get('vioNum') or 0) for it in term_items)
                cnt = sum(int(it.get('number') or 0) for it in term_items)
                km = round(sum(float(it.get('effectiveDistance') or 0) for it in term_items), 2)
                return {
                    'vio_num': vio,
                    'count': cnt,
                    'km': km,
                    'total_vio_num': total_vio,
                    'source': 'semester_exercise_list',
                    'raw_at': time.time(),
                }

        # 2) 回退：按当前学期名称匹配 getHistoryList.exerciseResList（绝不取顶层总违规）
        try:
            cur = self.current_semester()
            hist = self.history_list() if (cur and cur.get('name')) else None
        except SessionExpiredError:
            raise
        except Exception:
            cur, hist = None, None

        if cur and cur.get('name') and isinstance(hist, dict):
            cur_name = str(cur['name']).strip()
            total_vio = int(hist.get('vioNum') or 0)
            res_list = hist.get('exerciseResList')
            if isinstance(res_list, list):
                for it in res_list:
                    if not isinstance(it, dict):
                        continue
                    sname = str(it.get('stageName') or '').strip()
                    tname = str(it.get('termName') or '').strip()
                    if (cur_name and cur_name in sname) or (cur_name and cur_name == tname):
                        return {
                            'vio_num': int(it.get('vioNum') or 0),
                            'count': int(it.get('number') or 0),
                            'km': round(float(it.get('effectiveDistance') or 0), 2),
                            'term': sname or tname or cur_name,
                            'total_vio_num': total_vio,
                            'source': 'history_current_term',
                            'raw_at': time.time(),
                        }
                return {
                    'vio_num': 0,
                    'count': 0,
                    'km': 0.0,
                    'term': cur_name,
                    'total_vio_num': total_vio,
                    'source': 'history_current_term_empty',
                    'raw_at': time.time(),
                }

        return None

    def summary(self):
        ident = self.identity()
        if not ident.get('ok'):
            return None
        j = self._post('/tyapi/mobile/exerciseRecord/getSemesterSummary',
                       {'info': {'userId': ident['user_id']}})
        if not isinstance(j, dict):
            return None
        sc = j.get('statusCode')
        if sc is not None:
            try:
                if int(sc) != 1:
                    return None
            except Exception:
                return None
        if j.get('success') is False:
            return None
        obj = j.get('obj')
        if not isinstance(obj, dict):
            return None
        try:
            count = int(obj.get('number') or 0)
        except Exception:
            count = 0
        try:
            km = float(obj.get('effectiveDistance') or 0)
        except Exception:
            km = 0.0
        try:
            vio = int(obj.get('vioNum') or 0)
        except Exception:
            vio = 0
        return {'count': count, 'km': round(km, 2), 'vio_num': vio,
                'term': obj.get('termName') or obj.get('stageName') or '',
                'total_number': obj.get('totalNumber'),
                'stage': obj.get('stageName') or '',
                'raw_at': time.time()}

    def record_info(self, record_id):
        """单条成绩详情（距离、有效距离、用时、配速、地址、备注、轨迹点）。"""
        try:
            rid = int(record_id)
        except Exception:
            return None
        return self._post('/tyapi/mobile/exerciseRecord/getRunRecordInfo',
                          {'exerciseRecordId': rid})

    def violations(self, record_id):
        """违规详情/申诉素材；仅对 recordStatus=illegal / auditing 的记录有内容。"""
        try:
            rid = int(record_id)
        except Exception:
            return None
        return self._post('/tyapi/mobile/exerciseRecord/getRunViolationsV1_2_16',
                          {'exerciseRecordId': rid})

    def judge_local_uploaded(self):
        ident = self.identity()
        if not ident.get('ok'):
            return None
        j = self._post('/tyapi/mobile/exerciseRecord/judgeLocalUploaded',
                       {'userId': ident['user_id']})
        return (j or {}).get('obj') or {}

    def read_prefs(self, name):
        """读 App 的 SharedPreferences（uni-app 的 storage 在 __UNI__D654FA4_storages.xml）。"""
        import xml.etree.ElementTree as ET
        src = '/data/data/%s/shared_prefs/%s.xml' % (PKG, name)
        path = self._pull_file(src, 'prefs')
        out = {}
        if not path:
            return out
        try:
            root = ET.parse(path).getroot()
            for el in root:
                key = el.get('name')
                if not key:
                    continue
                out[key] = el.get('value')
                if el.text and not out[key]:
                    out[key] = el.text
        except Exception:
            pass
        finally:
            try:
                os.unlink(path)
            except Exception:
                pass
        return out

    def device_snapshot(self, judge=True):
        """只读诊断：clientId/deviceId/bindId + 平台 judgeClientId。

        注意：平台 judgeClientId 判的是 clientId，不是 android_id/serial。
        clientId 缺失时不再调用平台接口，避免把“没带字段”的 false 当成结论。
        """
        kv = self.read_kv(force=True) or {}
        prefs = self.read_prefs('__UNI__D654FA4_storages') or {}
        prefs2 = self.read_prefs('__UNI__D654FA4') or {}
        cid = (kv.get('clientId') or kv.get('clientid')
               or prefs.get('clientId') or prefs.get('clientid') or '')
        did = (kv.get('deviceId') or kv.get('deviceid')
               or prefs.get('deviceId') or prefs.get('deviceid') or '')
        bid = (kv.get('bindId') or kv.get('bindid')
               or prefs.get('bindId') or prefs.get('bindid') or '')
        if cid and judge:
            judge_obj = self.judge_client_id(cid) or {}
        elif cid:
            judge_obj = {'judgeClientId': None, 'error': '仅读取，未调用判定'}
        else:
            judge_obj = {'judgeClientId': None,
                         'error': 'clientId 缺失：平台判定值不可作为设备一致性依据'}
        try:
            _win_flags = 0x08000000 if os.name == 'nt' else 0
            aid = subprocess.run([self.adb, '-s', self.serial, 'shell', 'settings',
                                  'get', 'secure', 'android_id'],
                                 capture_output=True, text=True, encoding='utf-8',
                                 errors='replace', timeout=12, creationflags=_win_flags).stdout.strip()
            sn = subprocess.run([self.adb, '-s', self.serial, 'shell', 'getprop',
                                 'ro.serialno'],
                                capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=12, creationflags=_win_flags).stdout.strip()
        except Exception:
            aid, sn = '', ''
        return {
            'ok': True,
            'job_num': str(kv.get('jobNum') or ''),
            'user_id': kv.get('id'),
            'client_id': cid,
            'device_id': did,
            'bind_id': bid,
            'dcloud_id': prefs2.get('android_device_dcloud_id') or '',
            'android_id': aid,
            'serial': sn,
            'judge': judge_obj,
            'source': {'dcstorage': bool(kv), 'uni_storage': bool(prefs)},
        }

    def judge_client_id(self, client_id=''):
        ident = self.identity()
        if not ident.get('ok'):
            return None
        # 服务端判定的是 clientId，不是 android_id/serial/model。
        # 不传时用 App 自己 DCStorage 里的 clientId，避免“没带字段 → false”的假阴性。
        if not client_id:
            try:
                client_id = str(self.read_kv().get('clientId') or '')
            except Exception:
                client_id = ''
        if not client_id:
            return {'judgeClientId': None,
                    'error': 'clientId 缺失，未调用平台接口'}
        body = {'userId': ident['user_id'], 'clientId': client_id}
        j = self._post('/tyapi/mobile/exerciseRecord/judgeClientId', body)
        return (j or {}).get('obj') or {}

    def records(self, limit=20, page=1, status='', begin_time='', end_time=''):
        ident = self.identity()
        if not ident.get('ok'):
            return []
        try:
            _page = max(1, int(page))
        except Exception:
            _page = 1
        j = self._post('/tyapi/mobile/exerciseRecord/getMyAllExerciseList',
                       {'page': _page, 'pageSize': int(limit), 'status': str(status or ''),
                        'beginTime': str(begin_time or ''), 'endTime': str(end_time or ''),
                        'eventId': ''})
        data = ((j or {}).get('obj') or {}).get('data') or []
        return [normalize_record(x) for x in data if isinstance(x, dict)]

    def violation_records(self, limit=50):
        """查询全历史（含往期学期）的违规/审核中记录，按开始时间倒序去重。"""
        ident = self.identity()
        if not ident.get('ok'):
            return []
        seen = {}
        for st in ('illegal', 'auditing'):
            try:
                rows = self.records(limit=limit, page=1, status=st)
            except SessionExpiredError:
                raise
            except Exception:
                rows = []
            for r in rows:
                rid = r.get('id')
                key = ('id', rid) if rid is not None else ('ts', r.get('start_time'), r.get('distance'))
                if key not in seen:
                    seen[key] = r
        out = list(seen.values())
        out.sort(key=lambda x: (float(x.get('start_ts') or 0), int(x.get('id') or 0)), reverse=True)
        return out[:int(limit)]

    # ---------------- App 本地跑步库 ----------------
    def local_runs(self, account='', user_id=None):
        """读 rundata.db（App 结束跑步时先写这里）。不读 points 大字段。"""
        rpath = _rundata_path()
        if not rpath:
            return []
        path = self._pull_file(rpath, 'rundata')
        rows = []
        if path:
            try:
                cols = [c.get('name') for c in self._query_sqlite(
                    path, 'pragma table_info(rundata)')]
                if cols:
                    select = [c for c in ('id', 'runId', 'userId', 'jobNum', 'startTime',
                                          'endTime', 'distance', 'time', 'pace', 'eventId',
                                          'venueId') if c in cols]
                    if 'points' in cols:
                        select.append('length(points) as points_len')
                    sql = 'select %s from rundata' % ', '.join(select)
                    rows = self._query_sqlite(path, sql)
            finally:
                self._unlink_db(path)
        uid = user_id
        ident_job = ''
        if uid is None:
            _id = self.identity()
            uid = _id.get('user_id')
            ident_job = str(_id.get('job_num') or '').strip()
        out = []
        for r in rows:
            ruid = r.get('userId')
            rjob = str(r.get('jobNum') or '').strip()
            if account:
                # 显式指定学号时严格匹配学号；若本地行缺 jobNum，仅当当前槽位身份确为该学号才按 userId 匹配
                if rjob:
                    if rjob != account:
                        continue
                elif uid is None or str(ruid) != str(uid) or (ident_job and ident_job != account):
                    continue
            elif uid is not None:
                if str(ruid) != str(uid):
                    continue
            out.append({
                'id': r.get('id'),
                'run_id': r.get('runId') or '',
                'user_id': ruid,
                'job_num': rjob,
                'start_time': r.get('startTime') or '',
                'start_ts': parse_local(r.get('startTime')),
                'end_time': r.get('endTime') or '',
                'end_ts': parse_local(r.get('endTime')),
                'distance': _f(r.get('distance')),
                'time_s': int(_f(r.get('time'))),
                'pace': r.get('pace') or '',
                'event_id': r.get('eventId'),
                'venue_id': r.get('venueId'),
                'points_len': r.get('points_len') or 0,
            })
        out.sort(key=lambda x: (x.get('start_ts') or 0, x.get('id') or 0))
        return out

    def start_exercise_result(self, after_ts=0.0):
        """从 LSPosed NetHook 的 logcat 里取最近一次 startExercise 响应。
        返回 {ts, url, code, body, json}；没有命中返回 None。
        """
        flags = 0x08000000 if os.name == 'nt' else 0
        try:
            r = subprocess.run([self.adb, '-s', self.serial, 'logcat', '-d',
                                '-v', 'epoch', '-s', 'ShuZhiNet'],
                               capture_output=True, text=True, encoding='utf-8',
                               errors='replace', timeout=10, creationflags=flags)
            raw = r.stdout or ''
        except Exception:
            return None
        events = []
        cur = None
        for line in raw.splitlines():
            m = re.match(r'^\s*(\d+(?:\.\d+)?)\s+.*?ShuZhiNet.*?:\s?(.*)$', line)
            if not m:
                continue
            try:
                ts = float(m.group(1))
            except Exception:
                continue
            text = m.group(2)
            if re.match(r'^(GET|POST|PUT|DELETE)\s+https?://', text):
                if cur:
                    events.append(cur)
                cur = {'ts': ts, 'line': text, 'body': []}
            elif cur is not None:
                cur['body'].append(text)
        if cur:
            events.append(cur)
        hit = None
        for ev in events:
            if 'startExercise' not in ev['line']:
                continue
            if after_ts and ev['ts'] < float(after_ts):
                continue
            hit = ev
        if hit is None:
            return None
        body = '\n'.join(hit['body']).strip()
        data = None
        try:
            data = json.loads(body)
        except Exception:
            pass
        code = ''
        m = re.search(r'->\s*(\d{3})', hit['line'])
        if m:
            code = m.group(1)
        return {'ts': hit['ts'], 'url': hit['line'], 'code': code,
                'body': body[:6000], 'json': data}

    def run_info(self, record_id):
        """App 平台上的单场详情（active 时 distance/time 就是实时值）。"""
        if not record_id:
            return None
        try:
            j = self._post('/tyapi/mobile/exerciseRecord/getRunRecordInfo',
                           {'exerciseRecordId': int(record_id)})
        except Exception:
            return None
        if not isinstance(j, dict) or str(j.get('statusCode')) != '1':
            return None
        return j.get('obj') if isinstance(j.get('obj'), dict) else None

    def pending_local(self):
        """App 的「未上传记录」/断网缓存：uni storage 的 currRunData。"""
        kv = self.read_kv()
        v = kv.get('currRunData')
        if not v:
            return None
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except Exception:
                return None
        if not isinstance(v, dict):
            return None
        v = dict(v)
        v['run_id'] = v.get('runId') or v.get('run_id') or ''
        v['user_id'] = v.get('userId') or v.get('user_id')
        v['job_num'] = str(v.get('jobNum') or v.get('job_num') or '')
        v['start_ts'] = parse_local(v.get('startTime'))
        v['end_ts'] = parse_local(v.get('endTime'))
        v['distance'] = _f(v.get('distance'))
        v['time_s'] = int(_f(v.get('time')))
        return _strip_local_points(v)


def _f(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def local_baseline(rows):
    """开跑前记录本地库快照，结束/恢复时只看新增行。"""
    ids = sorted(int(r.get('id') or 0) for r in rows or [])
    run_ids = sorted(str(r.get('run_id') or '') for r in rows or [] if r.get('run_id'))
    return {'max_id': ids[-1] if ids else 0, 'run_ids': run_ids,
            'at': time.time()}


def new_local_rows(rows, baseline):
    baseline = baseline or {}
    max_id = int(baseline.get('max_id') or 0)
    known = set(str(x) for x in (baseline.get('run_ids') or ()))
    out = []
    for r in rows or []:
        try:
            rid = int(r.get('id') or 0)
        except Exception:
            rid = 0
        if rid > max_id or (r.get('run_id') and str(r['run_id']) not in known):
            out.append(r)
    return out
