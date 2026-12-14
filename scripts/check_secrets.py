#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提交前敏感信息与隐私残留扫描器（跨平台 Python 版）。

扫描项：
  1. 私钥块（RSA / EC / OPENSSH / PGP PRIVATE KEY）
  2. GitHub / 通用高危 Token 与密码硬编码
  3. 卡密明文、私网固定 IP、禁止入库的本地状态/数据库/密钥文件
  4. 历史私有域名或示例学校残留（防止个人隐私意外进入开源提交）
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FORBIDDEN_FILENAMES = {
    'school_profile.json',
    'shuzhi_secret.json',
    'shuzhi_state.json',
    'shuzhi_runs.json',
    'shuzhi_devices.json',
    'shuzhi_cards.db',
    'shuzhi_donate.db',
    'shuzhi_admin.db',
    'test.keystore',
    'debug.keystore',
    'alipay-qr.png',
    'customer_config.json',
    '.env',
}

BINARY_EXTS = {
    '.png', '.jpg', '.jpeg', '.gif', '.ico', '.svg',
    '.jar', '.apk', '.dex', '.exe', '.dll', '.zip', '.gz', '.db', '.keystore',
}

PATTERNS = [
    ('私钥头', re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----')),
    ('GitHub Token', re.compile(r'\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b')),
    ('明文 Token 字段', re.compile(r'"(?:api_token|service_token|relay_token|admin_token|sysToken)"\s*:\s*"[0-9a-fA-F]{24,}"')),
    ('卡密明文', re.compile(r'\bSZ-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}\b')),
    ('历史私有域名/内网标识', re.compile(r'(?i)(naujtrats\.xyz|192\.168\.195\.|ty\.zime\.edu\.cn|UNID654FA4)')),
]


def iter_files(root):
    try:
        r = subprocess.run(
            ['git', '-c', 'core.quotepath=false', 'ls-files'],
            cwd=root, capture_output=True, text=True, encoding='utf-8',
        )
        if r.returncode == 0 and r.stdout.strip():
            return [line.strip() for line in r.stdout.splitlines() if line.strip()]
    except Exception:
        pass
    out = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in ('.git', '__pycache__', 'out', 'logs', '.venv', 'venv')]
        for fn in fns:
            out.append(os.path.relpath(os.path.join(dp, fn), root).replace('\\', '/'))
    return out


def main():
    fails = []
    files = iter_files(ROOT_DIR)
    for rel in files:
        if rel == 'scripts/check_secrets.py':
            continue
        leaf = os.path.basename(rel)
        if leaf in FORBIDDEN_FILENAMES:
            fails.append('禁止入库文件: %s' % rel)
            continue
        ext = os.path.splitext(leaf)[1].lower()
        if ext in BINARY_EXTS:
            continue
        full = os.path.join(ROOT_DIR, rel)
        if not os.path.isfile(full) or os.path.getsize(full) > 2 * 1024 * 1024:
            continue
        try:
            text = open(full, 'r', encoding='utf-8', errors='ignore').read()
        except Exception:
            continue
        for label, rx in PATTERNS:
            m = rx.search(text)
            if m:
                fails.append('%s 命中于 %s (%s)' % (label, rel, m.group(0)[:40]))

    if fails:
        print('FAIL: 发现 %d 项敏感信息或违规文件：' % len(fails))
        for f in fails:
            print('  - ' + f)
        sys.exit(1)
    print('PASS: 已扫描 %d 个文件，0 项敏感信息泄露。' % len(files))


if __name__ == '__main__':
    main()
