#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新学校适配探测助手（tools/inspect_ui.py）。

在模拟器里打开本校《数智体育》App 后运行本脚本，可一键获取：
  1. 当前前台 App 包名（app.pkg）与入口 Activity（app.activity）
  2. DCloud UniApp 内部 ID（app.uni_appid，如 __UNI__XXXXXXX）
  3. 当前屏幕分辨率与 UniApp 页面路由（pages/...）
  4. 当前屏幕所有可见 UI 节点的文字、坐标框和中心点 [x, y]（用于校对 school_profile.json 的 coords / texts）
  5. 可选保存当前截屏（--shot），方便对照排查按钮坐标

用法：
  python tools/inspect_ui.py --serial 127.0.0.1:16384
  python tools/inspect_ui.py --serial 127.0.0.1:16384 --shot screen.png
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)
from shuzhi_core import Ui  # noqa: E402


def run_adb(serial, *args, adb='adb'):
    return subprocess.run(
        [adb, '-s', serial] + list(args),
        capture_output=True, text=True, timeout=15,
        encoding='utf-8', errors='replace',
    )


def detect_foreground_pkg(serial, adb='adb'):
    r = run_adb(serial, 'shell', 'dumpsys', 'window', adb=adb)
    m = re.search(r'mCurrentFocus=Window\{[^\}]*\s+([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)\}', r.stdout or '')
    if m:
        return m.group(1), m.group(2)
    r2 = run_adb(serial, 'shell', 'dumpsys', 'activity', 'activities', adb=adb)
    m2 = re.search(r'mResumedActivity:.*?\s+([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)', r2.stdout or '')
    if m2:
        return m2.group(1), m2.group(2)
    return '', ''


def detect_uni_appid(serial, pkg, adb='adb'):
    if not pkg:
        return ''
    cmd = 'ls /data/data/%s/files/apps 2>/dev/null | head -n 1' % shlex.quote(pkg)
    r = run_adb(serial, 'shell', 'su -c ' + shlex.quote(cmd), adb=adb)
    return (r.stdout or '').strip().splitlines()[0].strip() if (r.stdout or '').strip() else ''


def main():
    ap = argparse.ArgumentParser(description='探测当前模拟器前台 App 包名、UniApp ID 与 UI 坐标')
    ap.add_argument('--serial', default='127.0.0.1:16384', help='ADB 序列号')
    ap.add_argument('--adb', default='adb', help='adb 可执行文件路径')
    ap.add_argument('--shot', default='', help='可选：保存当前截屏到指定 PNG 路径')
    args = ap.parse_args()

    st = run_adb(args.serial, 'get-state', adb=args.adb).stdout.strip()
    if st != 'device':
        run_adb(args.serial, 'connect', args.serial, adb=args.adb)
        st = run_adb(args.serial, 'get-state', adb=args.adb).stdout.strip()
    if st != 'device':
        raise SystemExit('ADB 未连接（%s）：请确认模拟器已开启 ADB 调试' % args.serial)

    size_out = run_adb(args.serial, 'shell', 'wm', 'size', adb=args.adb).stdout.strip()
    pkg, act = detect_foreground_pkg(args.serial, adb=args.adb)
    uni_id = detect_uni_appid(args.serial, pkg, adb=args.adb)

    print('=== 基础信息 ===')
    print('ADB Serial : %s' % args.serial)
    print('屏幕分辨率  : %s' % size_out.replace('\n', ' | '))
    print('前台包名    : %s' % (pkg or '(未检测到，请先在前台打开目标 App)'))
    print('前台Activity: %s' % (act or '(未知)'))
    print('UniApp ID  : %s' % (uni_id or '(未检测到或非 UniApp / 无 root)'))

    if args.shot:
        raw = subprocess.run([args.adb, '-s', args.serial, 'exec-out', 'screencap', '-p'],
                             capture_output=True, timeout=15).stdout
        with open(args.shot, 'wb') as f:
            f.write(raw)
        print('已保存截屏  : %s' % os.path.abspath(args.shot))

    print('\n=== 可见 UI 节点（供填写 school_profile.json 的 pages / texts / coords）===')
    try:
        ui = Ui(args.serial, adb=args.adb)
        print('当前页面路由: %s' % (ui.page() or '(无 pages/ 标记)'))
        for n in ui.nodes():
            txt = (n['text'] or n['desc'] or '').strip()
            if not txt:
                continue
            c = ui.center(n)
            b = ui.parse_bounds(n['bounds'])
            if b and (b[2] - b[0] <= 2 or b[3] - b[1] <= 2):
                continue
            print('  center=%-12s bounds=%-22s text=%s' % (str(c), n['bounds'], txt[:80]))
    except Exception as e:
        print('uiautomator2 读取失败：%s' % e)


if __name__ == '__main__':
    main()
