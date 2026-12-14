#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数智体育 · 单模拟器自用版 HTTP 服务（仅监听 127.0.0.1）。

无多租户、无上游账号中心、无卡密/支付模块；
所有学校差异通过 school_profile.json 驱动，方便自由分支适配其他高校。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from shuzhi_core import SingleRunner, emit, get_events, scrub
from shuzhi_profile import get_profile

VERSION = '1.0.0-open'
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(ROOT_DIR, 'web')


class StandaloneHandler(BaseHTTPRequestHandler):
    runner: SingleRunner = None  # type: ignore

    def log_message(self, fmt, *args):
        if os.environ.get('SHUZHI_HTTP_LOG') == '1':
            sys.stderr.write('[http] %s - %s\n' % (self.address_string(), fmt % args))

    def _send_json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, rel_path):
        full = os.path.abspath(os.path.join(WEB_DIR, rel_path))
        if not full.startswith(os.path.abspath(WEB_DIR)) or not os.path.isfile(full):
            self._send_json(404, {'ok': False, 'error': 'not found'})
            return
        ctype, _ = mimetypes.guess_type(full)
        if full.endswith('.html'):
            ctype = 'text/html; charset=utf-8'
        elif full.endswith('.svg'):
            ctype = 'image/svg+xml'
        elif not ctype:
            ctype = 'application/octet-stream'
        with open(full, 'rb') as f:
            raw = f.read()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n <= 0:
            return {}
        if n > 2 * 1024 * 1024:
            raise ValueError('请求体过大')
        raw = self.rfile.read(n)
        return json.loads(raw.decode('utf-8'))

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        r = self.runner

        try:
            if path in ('/', '/index.html'):
                return self._send_file('index.html')
            if path == '/tracker.html':
                return self._send_file('tracker.html')
            if path.startswith('/assets/'):
                return self._send_file(path.lstrip('/'))

            if path == '/health':
                return self._send_json(200, {
                    'ok': True,
                    'version': VERSION,
                    'school': r.profile.school_name,
                    'pkg': r.pkg,
                    'serial': r.serial,
                    'state': r.state,
                })
            if path == '/api/config':
                return self._send_json(200, {'ok': True, 'config': r.profile.public_config()})
            if path == '/status':
                return self._send_json(200, r.status_cached())
            if path == '/events':
                since = int((qs.get('since') or ['0'])[0] or 0)
                limit = int((qs.get('limit') or ['120'])[0] or 120)
                items, seq = get_events(since=since, limit=limit)
                return self._send_json(200, {'ok': True, 'seq': seq, 'events': items})
            if path == '/campus':
                return self._send_json(200, {
                    'ok': True,
                    'current': r.campus_key,
                    'venue': r.venue,
                    'order': r.profile.campus_order,
                    'campuses': r.profile.campuses,
                    'params': r.route_params,
                })
            if path == '/track':
                limit = int((qs.get('limit') or ['400'])[0] or 400)
                return self._send_json(200, {'ok': True, **r.track.snapshot(limit=limit)})
            if path == '/sim/status':
                return self._send_json(200, r.track_status())
            if path == '/lsposed/check':
                return self._send_json(200, r.lsposed_status())
            if path == '/dump':
                return self._send_json(200, r.dump())
            if path == '/runs':
                limit = int((qs.get('limit') or ['50'])[0] or 50)
                items = r.runs.list(limit=limit)
                return self._send_json(200, {'ok': True, 'runs': items})
            if path == '/runs/summary':
                days = int((qs.get('days') or ['30'])[0] or 30)
                since = (time.time() - days * 86400.0) if days > 0 else None
                return self._send_json(200, {'ok': True, 'summary': r.runs.summary(since=since)})
            if path == '/runs/app':
                limit = int((qs.get('limit') or ['20'])[0] or 20)
                cli = r.app_client()
                recs = cli.records(limit=limit)
                return self._send_json(200, {'ok': True, 'records': recs})

            return self._send_json(404, {'ok': False, 'error': '未知接口: ' + path})
        except Exception as e:
            return self._send_json(500, {'ok': False, 'error': scrub(e)})

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        r = self.runner

        try:
            body = self._read_json()
        except Exception as e:
            return self._send_json(400, {'ok': False, 'error': 'JSON 解析失败: %s' % e})

        try:
            if path == '/api/config/reload':
                return self._send_json(200, {'ok': True, 'config': r.reload_profile()})
            if path == '/emulator/boot':
                return self._send_json(200, r.boot_emulator(wait_ready=bool(body.get('wait', True))))
            if path == '/lsposed/fix':
                ok = r.ensure_lsposed(allow_restart_app=True)
                return self._send_json(200, {'ok': ok, 'status': r.lsposed_status()})
            if path == '/patch':
                ok = r.ensure_sim_patch()
                return self._send_json(200, {'ok': ok, 'sim_state': r.sim_state()})
            if path == '/login':
                res = r.login(
                    account=body.get('account', ''),
                    password=body.get('password', ''),
                    skip_restore=bool(body.get('skip_restore', False)),
                )
                return self._send_json(200 if res.get('ok') else 400, res)
            if path == '/logout':
                return self._send_json(200, r.logout())
            if path == '/switch':
                res = r.switch(body.get('account', ''), body.get('password', ''))
                return self._send_json(200 if res.get('ok') else 400, res)
            if path == '/campus':
                res = r.set_campus(campus_key=body.get('campus', ''), venue=body.get('venue', ''))
                return self._send_json(200 if res.get('ok') else 400, res)
            if path == '/sim/apply':
                params = body.get('params') if isinstance(body.get('params'), dict) else body
                res = r.track_apply(params)
                return self._send_json(200 if res.get('ok') else 400, res)
            if path == '/sim/speed':
                return self._send_json(200, r.track_speed(body.get('speed', 2.0)))
            if path == '/sim/vary':
                return self._send_json(200, r.track_vary(
                    speed=body.get('speed'), amp=body.get('amp', body.get('vary', 0.14))
                ))
            if path == '/sim/pin':
                return self._send_json(200, r.track_pin())
            if path == '/sim/stop':
                return self._send_json(200, r.track_stop())
            if path == '/sim/target':
                return self._send_json(200, r.set_stop_km(body.get('km', 2.0)))
            if path == '/run/start':
                res = r.start_run(venue=body.get('venue'))
                return self._send_json(200 if res.get('ok') else 400, res)
            if path == '/run/retry':
                res = r.retry_run()
                return self._send_json(200 if res.get('ok') else 400, res)
            if path == '/run/pause':
                return self._send_json(200, r.pause_run())
            if path == '/run/resume':
                return self._send_json(200, r.resume_run())
            if path == '/run/finish':
                return self._send_json(200, r.finish_run(reason=str(body.get('reason') or 'manual')))

            return self._send_json(404, {'ok': False, 'error': '未知接口: ' + path})
        except Exception as e:
            return self._send_json(500, {'ok': False, 'error': scrub(e)})


def create_server(host='127.0.0.1', port=8765, runner=None):
    if runner is None:
        runner = SingleRunner(profile=get_profile())

    class _BoundHandler(StandaloneHandler):
        pass

    _BoundHandler.runner = runner
    srv = ThreadingHTTPServer((host, int(port)), _BoundHandler)
    srv.daemon_threads = True
    return srv, runner


def main():
    ap = argparse.ArgumentParser(description='数智体育单模拟器本地控制台')
    ap.add_argument('--host', default='127.0.0.1', help='监听地址（默认仅本机 127.0.0.1）')
    ap.add_argument('--port', type=int, default=8765, help='监听端口（默认 8765）')
    ap.add_argument('--serial', default='', help='覆盖 ADB 序列号（如 127.0.0.1:16384）')
    ap.add_argument('--profile', default='', help='指定 school_profile.json 路径')
    args = ap.parse_args()

    if args.profile:
        os.environ['SHUZHI_PROFILE_FILE'] = os.path.abspath(args.profile)
    prof = get_profile(reload=True)
    runner = SingleRunner(profile=prof, serial=args.serial or None)
    srv, _ = create_server(args.host, args.port, runner=runner)

    def _shutdown(*_):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    emit('服务已启动：http://%s:%d/（学校：%s，包名：%s）' % (
        args.host, args.port, prof.school_name, prof.pkg
    ))
    print('Shuzhi Sports Open Edition listening on http://%s:%d/' % (args.host, args.port))
    print('School profile: %s (%s)' % (prof.school_name, prof.pkg))
    try:
        srv.serve_forever()
    finally:
        runner.close()


if __name__ == '__main__':
    main()
