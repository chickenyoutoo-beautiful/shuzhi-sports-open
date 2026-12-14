#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨高校只读探测工具：自动抓取本校《数智体育》平台场地、围栏与推荐跑道参数。

数据来源（与 App 选场地使用同一套只读接口）：
  GET  /tyapi/mobile/exerciseRecord/getExerciseEvent
  POST /tyapi/mobile/exerciseRecord/getExerciseLocationAreas   {eventId}
  POST /tyapi/mobile/exerciseRecord/getPolygonsMarker          {venueId, eventId}

用法示例：
  # 方式 1：直接从已登录的模拟器拉取 DCStorage 并自动写入 school_profile.json
  python tools/probe_campus_venues.py --adb 127.0.0.1:16384 --pkg uni.UNIXXXXXXX --write-profile school_profile.json

  # 方式 2：从本地导出的 DCStorage 文件或账号档案 .tar 读取
  python tools/probe_campus_venues.py --profile ./DCStorage --write-profile school_profile.json
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)
from shuzhi_profile import DEFAULT_PROFILE, derive_uni_appid  # noqa: E402


def pull_dcstorage_via_adb(serial, pkg, adb='adb'):
    """从已 root 模拟器通过 adb 拉取目标 App 的 DCStorage 到临时目录。"""
    tmpdir = tempfile.mkdtemp(prefix='sz_probe_')
    src = '/data/data/%s/databases/DCStorage' % pkg
    remote = '/data/local/tmp/_sz_probe_dc'
    cmd = (
        'cp {s} {r} && chmod 644 {r}; '
        'if [ -f {s}-wal ]; then cp {s}-wal {r}-wal && chmod 644 {r}-wal; fi; '
        'if [ -f {s}-shm ]; then cp {s}-shm {r}-shm && chmod 644 {r}-shm; fi; '
        'test -f {r}'
    ).format(s=shlex.quote(src), r=shlex.quote(remote))
    r = subprocess.run([adb, '-s', serial, 'shell', 'su -c ' + shlex.quote(cmd)],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise SystemExit('无法通过 adb 读取 %s（请确认模拟器已开启 root 且目标 App 已登录）：%s' % (src, r.stderr.strip()))
    local = os.path.join(tmpdir, 'DCStorage')
    subprocess.run([adb, '-s', serial, 'pull', remote, local], capture_output=True, timeout=20)
    for suf in ('-wal', '-shm'):
        subprocess.run([adb, '-s', serial, 'pull', remote + suf, local + suf], capture_output=True, timeout=10)
    subprocess.run([adb, '-s', serial, 'shell', 'su -c ' + shlex.quote('rm -f %s %s-wal %s-shm' % (remote, remote, remote))],
                   capture_output=True, timeout=10)
    return tmpdir, local


def load_kv(profile):
    """从 tar / 目录 / DCStorage 数据库读取键值（只读）。"""
    path = profile
    tmpdir = None
    try:
        if os.path.isdir(profile):
            cands = glob.glob(os.path.join(profile, '**', 'DCStorage'), recursive=True)
            if not cands:
                raise SystemExit('目录里没有 DCStorage：%s' % profile)
            path = cands[0]
        elif tarfile.is_tarfile(profile):
            tmpdir = tempfile.mkdtemp(prefix='sz_campus_')
            path = os.path.join(tmpdir, 'DCStorage')
            with tarfile.open(profile) as tf:
                member = None
                for name in ('./databases/DCStorage', 'databases/DCStorage'):
                    try:
                        member = tf.getmember(name)
                        break
                    except KeyError:
                        continue
                if member is None:
                    raise SystemExit('档案里没有 databases/DCStorage：%s' % profile)
                with tf.extractfile(member) as src, open(path, 'wb') as dst:
                    dst.write(src.read())
        con = sqlite3.connect(path)
        kv = {}
        try:
            tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
            for t in tables:
                if not t.endswith('_storage'):
                    continue
                for k, v in con.execute('select key, value from "%s"' % t):
                    try:
                        j = json.loads(v)
                        kv[k] = j.get('data') if isinstance(j, dict) and 'data' in j else j
                    except Exception:
                        kv[k] = v
        finally:
            con.close()
        return kv
    finally:
        if tmpdir:
            for f in os.listdir(tmpdir):
                try:
                    os.unlink(os.path.join(tmpdir, f))
                except OSError:
                    pass
            try:
                os.rmdir(tmpdir)
            except OSError:
                pass


class Client:
    def __init__(self, base, token):
        self.base = str(base or '').rstrip('/')
        self.token = token

    def call(self, path, data=None, method='POST'):
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        elif method == 'POST':
            body = b'{}'
        req = urllib.request.Request(
            self.base + path, data=body, method=method,
            headers={
                'Content-Type': 'application/json;charset=UTF-8',
                'token': self.token or '',
                'Accept-Encoding': 'identity',
            },
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=15) as resp:
            raw = resp.read()
        for enc in ('utf-8', 'gbk', 'gb18030'):
            try:
                return json.loads(raw.decode(enc))
            except Exception:
                continue
        raise SystemExit('平台返回非 JSON：%s' % raw[:200])


def fence_from_marker(obj):
    pts = []
    for seg in str((obj or {}).get('venueRange') or '').split(';'):
        seg = seg.strip()
        if not seg:
            continue
        try:
            lng, lat = [float(x) for x in seg.split(',')[:2]]
        except Exception:
            continue
        if -85 <= lat <= 85 and -180 <= lng <= 180:
            pts.append([round(lat, 6), round(lng, 6)])
    return pts


def centroid(pts):
    return [round(sum(p[0] for p in pts) / len(pts), 6), round(sum(p[1] for p in pts) / len(pts), 6)]


def fence_xy(pts, center):
    mlat = 111320.0
    mlon = 111320.0 * math.cos(math.radians(center[0]))
    return [((la - center[0]) * mlat, (ln - center[1]) * mlon) for la, ln in pts]


def pip(pt, poly):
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


def min_clear(pt, poly):
    x, y = pt
    best = 1e18
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy or 1e-9
        t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / l2))
        best = min(best, math.hypot(x - (x1 + t * dx), y - (y1 + t * dy)))
    return best


def suggest_stadium(fence):
    """按围栏多边形搜索完全落入围栏内的最优标准操场参数 (center, a, b, rot)。"""
    ctr = centroid(fence)
    poly = fence_xy(fence, ctr)
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    max_half = max(30.0, min(span_x, span_y) * 0.42)
    best = (0, -1e9, 80, 36, 0)
    for rot_deg in range(-90, 90, 5):
        rot = math.radians(rot_deg)
        c, s = math.cos(rot), math.sin(rot)
        for a, b in ((84, 38), (78, 35), (70, 32), (max_half * 1.4, max_half * 0.65)):
            pts_xy = []
            for k in range(36):
                ang = 2 * math.pi * k / 36.0
                x0 = (a / 2.0 + b) * math.cos(ang)
                y0 = b * math.sin(ang)
                pts_xy.append((x0 * s + y0 * c, x0 * c - y0 * s))
            out = sum(1 for pt in pts_xy if not pip(pt, poly))
            clr = min(min_clear(pt, poly) for pt in pts_xy) if out == 0 else -out
            cand = (-out, clr, round(a, 1), round(b, 1), rot_deg)
            if cand > best:
                best = cand
    return ctr, best[2], best[3], best[4]


def slug_key(name, idx):
    ascii_part = re.sub(r'[^a-zA-Z0-9]+', '_', str(name or '')).strip('_').lower()
    if ascii_part:
        return ascii_part[:24]
    return 'campus_%d' % (idx + 1)


def main():
    ap = argparse.ArgumentParser(description='探测本校数智体育平台场地/围栏并生成 school_profile.json')
    ap.add_argument('--profile', default='', help='DCStorage 文件、目录或账号档案 .tar 路径')
    ap.add_argument('--adb', default='', help='直接从已登录模拟器拉取（如 127.0.0.1:16384）')
    ap.add_argument('--pkg', default='', help='目标 App 包名（配合 --adb 使用）')
    ap.add_argument('--prefix', default='/tyapi/mobile', help='平台接口前缀（默认 /tyapi/mobile）')
    ap.add_argument('--write-profile', default='', help='将探测结果写入指定 school_profile.json')
    ap.add_argument('--school-name', default='', help='写入配置时的学校显示名称')
    args = ap.parse_args()

    if not args.profile and not args.adb:
        ap.error('请提供 --adb <serial> 或 --profile <DCStorage路径>')

    tmpdir = None
    try:
        src = args.profile
        if args.adb:
            pkg = args.pkg.strip()
            if not pkg:
                raise SystemExit('使用 --adb 时请通过 --pkg 指定本校 App 包名（可用 tools/inspect_ui.py 查到）')
            tmpdir, src = pull_dcstorage_via_adb(args.adb, pkg)
        kv = load_kv(src)
    finally:
        if tmpdir:
            for f in os.listdir(tmpdir):
                try:
                    os.unlink(os.path.join(tmpdir, f))
                except OSError:
                    pass
            try:
                os.rmdir(tmpdir)
            except OSError:
                pass

    base = str(kv.get('configUrl') or '').strip().rstrip('/')
    token = str(kv.get('sysToken') or '').strip()
    if not base or not token:
        raise SystemExit('DCStorage 中缺少 configUrl 或 sysToken，请先在模拟器里登录本校《数智体育》App。')
    if not base.startswith('http'):
        base = 'https://' + base

    print('平台地址 (configUrl): %s' % base)
    cli = Client(base, token)
    pref = args.prefix.rstrip('/')

    ev_resp = cli.call(pref + '/exerciseRecord/getExerciseEvent', method='GET')
    events = ev_resp.get('obj') if isinstance(ev_resp, dict) else []
    if isinstance(events, dict):
        events = events.get('list') or events.get('records') or [events]
    if not isinstance(events, list) or not events:
        events = [{'id': 1, 'eventName': '跑步'}]

    campuses = {}
    idx = 0
    for ev in events:
        ev_id = ev.get('id') or ev.get('eventId') or 1
        areas_resp = cli.call(pref + '/exerciseRecord/getExerciseLocationAreas', {'eventId': ev_id})
        areas = areas_resp.get('obj') if isinstance(areas_resp, dict) else []
        if isinstance(areas, dict):
            areas = areas.get('list') or areas.get('records') or []
        if not isinstance(areas, list):
            continue
        for area in areas:
            vid = area.get('id') or area.get('venueId')
            vname = str(area.get('venueName') or area.get('name') or ('场地%s' % vid)).strip()
            if not vid:
                continue
            mk_resp = cli.call(pref + '/exerciseRecord/getPolygonsMarker', {'venueId': vid, 'eventId': ev_id})
            mk_obj = mk_resp.get('obj') if isinstance(mk_resp, dict) else {}
            if isinstance(mk_obj, list) and mk_obj:
                mk_obj = mk_obj[0]
            fence = fence_from_marker(mk_obj)
            if len(fence) >= 3:
                ctr, a, b, rot = suggest_stadium(fence)
            else:
                ctr = [39.908700, 116.397500]
                a, b, rot = 84, 38, 0
            key = slug_key(vname, idx)
            if key in campuses:
                key = '%s_%s' % (key, vid)
            campuses[key] = {
                'key': key,
                'label': vname,
                'short': vname[:4],
                'venue': vname,
                'venue_id': int(vid),
                'event_id': int(ev_id),
                'center': ctr,
                'default_route': {
                    'mode': 'stadium',
                    'a': a,
                    'b': b,
                    'rot': rot,
                    'irr': 0.06,
                    'laps': 6,
                    'spd': 2.1,
                    'vary': 0.14,
                    'cadence': 170,
                },
                'fence': fence,
            }
            print('  [%s] venueId=%s eventId=%s 围栏=%d点 中心=%s 建议跑道=(a=%s,b=%s,rot=%s)' % (
                vname, vid, ev_id, len(fence), ctr, a, b, rot
            ))
            idx += 1

    if not campuses:
        raise SystemExit('未探测到任何场地，请确认该账号当前学期有开放的课外锻炼项目或检查 --prefix。')

    if args.write_profile:
        out_path = os.path.abspath(args.write_profile)
        if os.path.exists(out_path):
            with open(out_path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
        else:
            cfg = json.loads(json.dumps(DEFAULT_PROFILE))
        if args.school_name:
            cfg['school_name'] = args.school_name
        if args.pkg:
            cfg.setdefault('app', {})['pkg'] = args.pkg
            cfg['app']['uni_appid'] = derive_uni_appid(args.pkg)
        cfg.setdefault('api', {})['base_url'] = base
        cfg['api']['prefix'] = pref
        cfg['campuses'] = campuses
        cfg['default_campus'] = next(iter(campuses.keys()))
        if args.adb:
            cfg.setdefault('runtime', {})['serial'] = args.adb
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        print('\n已写入配置文件：%s（共 %d 个场地）' % (out_path, len(campuses)))


if __name__ == '__main__':
    main()
