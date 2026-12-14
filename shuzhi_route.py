# -*- coding: utf-8 -*-
"""复刻 数智轨迹 (map.html) 的轨迹生成器：按保存的参数生成 lat,lng 点表。

每次开跑可以通过 `seed` 让同一条参数生成不同但同风格（同场地/同圈数/同不规则度）
的路线：seed 为空时完全确定（用于地图预览），seed 非空时按 seed 随机扰动。
"""
import math
import random

MAX_DIM_M = 2000.0
MAX_POLY_VERTS = 500
MAX_RING_PTS = 8000


def _finite(v, default, lo=None, hi=None):
    try:
        x = float(v)
        if not math.isfinite(x):
            x = float(default)
    except Exception:
        x = float(default)
    if lo is not None and x < lo:
        x = float(lo)
    if hi is not None and x > hi:
        x = float(hi)
    return x


def _base_stadium(L, R):
    L = max(1.0, min(MAX_DIM_M, float(L)))
    R = max(1.0, min(MAX_DIM_M, float(R)))
    o = []
    ns = max(24, min(MAX_RING_PTS // 4, round(L / 1.2)))
    na = max(36, min(MAX_RING_PTS // 4, round(math.pi * R / 0.9)))
    for i in range(ns):
        o.append([-L / 2 + L * i / ns, -R])
    for i in range(na):
        a = -math.pi / 2 + math.pi * i / na
        o.append([L / 2 + R * math.cos(a), R * math.sin(a)])
    for i in range(ns):
        o.append([L / 2 - L * i / ns, R])
    for i in range(na):
        a = math.pi / 2 + math.pi * i / na
        o.append([-L / 2 + R * math.cos(a), R * math.sin(a)])
    return o


def _base_ellipse(a, b):
    a = max(1.0, min(MAX_DIM_M, float(a)))
    b = max(1.0, min(MAX_DIM_M, float(b)))
    n = max(120, min(720, round(a + b)))
    return [[a * math.cos(i / n * 2 * math.pi), b * math.sin(i / n * 2 * math.pi)] for i in range(n)]


def _base_rect(a, b, rnd):
    a = max(1.0, min(MAX_DIM_M, float(a)))
    b = max(1.0, min(MAX_DIM_M, float(b)))
    rnd = max(0.0, min(1.0, float(rnd)))
    r = min(rnd * min(a, b), min(a, b) * .95)
    o = []
    cs = [[a, b], [-a, b], [-a, -b], [a, -b]]
    for i in range(4):
        p0, p1, p2 = cs[i], cs[(i + 1) % 4], cs[(i + 2) % 4]
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        ln = math.hypot(dx, dy)
        if ln <= 1e-9:
            continue
        ux, uy = dx / ln, dy / ln
        dx2, dy2 = p2[0] - p1[0], p2[1] - p1[1]
        ln2 = math.hypot(dx2, dy2) or 1.0
        vx, vy = dx2 / ln2, dy2 / ln2
        if r <= .5:
            o.append(list(p1))
            continue
        sx, sy = p0[0] + ux * r, p0[1] + uy * r
        ex, ey = p1[0] - ux * r, p1[1] - uy * r
        for s in range(9):
            t = s / 8.0
            o.append([sx + (ex - sx) * t, sy + (ey - sy) * t])
        # 以内缩圆心 (p1 - u*r + v*r) 做平滑 90° 圆角，首尾与直线段精确相切
        cx, cy = p1[0] - ux * r + vx * r, p1[1] - uy * r + vy * r
        a0 = math.atan2(-vy, -vx)
        for s in range(1, 6):
            t = s / 6.0
            ang = a0 + t * (math.pi / 2.0)
            o.append([cx + math.cos(ang) * r, cy + math.sin(ang) * r])
    return o


def _smooth_noise(t, s):
    return .55 * math.sin(3 * t + s) + .30 * math.sin(7 * t + s * 2.3) + .15 * math.sin(13 * t + s * 3.7)


def _perturb(path, irr, seed, amp, phase_shift=0.0):
    n = len(path)
    if n == 0:
        return []
    o = []
    for i in range(n):
        p0, p1 = path[(i - 1) % n], path[(i + 1) % n]
        tx, ty = p1[0] - p0[0], p1[1] - p0[1]
        tl = math.hypot(tx, ty) or 1.0
        nx, ny = -ty / tl, tx / tl
        d = irr * amp * _smooth_noise(i / n * 2 * math.pi + phase_shift, seed)
        o.append([path[i][0] + nx * d, path[i][1] + ny * d])
    return o


def _densify(path, step=1.2, max_points=MAX_RING_PTS):
    """把多边形按 ~step 米间距加密成环（带点数上限，避免异常坐标导致 OOM）。"""
    n = len(path)
    if n < 2:
        return list(path)
    segs = []
    total_len = 0.0
    for i in range(n):
        p0, p1 = path[i], path[(i + 1) % n]
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        seg = math.hypot(dx, dy)
        segs.append((p0, dx, dy, seg))
        total_len += seg
    eff_step = max(float(step), total_len / float(max(1, max_points)))
    out = []
    for p0, dx, dy, seg in segs:
        k = max(1, min(max_points, int(round(seg / eff_step))))
        for s in range(k):
            t = s / float(k)
            out.append([p0[0] + dx * t, p0[1] + dy * t])
            if len(out) >= max_points:
                return out
    return out


def _offset_ring_radial(path, m):
    """沿质心径向偏移 m 米（专用于带尖角多边形的围栏内收，不会在尖角处发生自交折返）。"""
    if not m or not path:
        return path
    cx = sum(p[0] for p in path) / len(path)
    cy = sum(p[1] for p in path) / len(path)
    out = []
    for p in path:
        dx, dy = p[0] - cx, p[1] - cy
        ln = math.hypot(dx, dy) or 1.0
        out.append([p[0] + dx / ln * m, p[1] + dy / ln * m])
    return out


def _offset_ring(path, m):
    """沿环上各点平滑外法向偏移 m 米（正值外扩、负值内收），确保直道与弯道道间距完全一致，
    同时对折线尖角（如围栏模式 -6m 内收）自动按偏移量平滑法向窗口，避免角点自交折返。"""
    if not m or not path:
        return path
    n = len(path)
    if n < 3:
        return list(path)
    area2 = 0.0
    peri = 0.0
    for i in range(n):
        x0, y0 = path[i]
        x1, y1 = path[(i + 1) % n]
        area2 += x0 * y1 - x1 * y0
        peri += math.hypot(x1 - x0, y1 - y0)
    sign = 1.0 if area2 >= 0.0 else -1.0
    avg_step = max(0.2, peri / float(n))
    # 法向采样半窗：大偏移（如 -6m）自动跨越尖角多点取切向，直道与圆弧不受影响、尖角平滑无自交
    k = max(1, min(n // 6, int(round(abs(float(m)) * 1.15 / avg_step))))
    out = []
    for i in range(n):
        p0, p1 = path[(i - k) % n], path[(i + k) % n]
        tx, ty = p1[0] - p0[0], p1[1] - p0[1]
        tl = math.hypot(tx, ty) or 1.0
        nx, ny = sign * ty / tl, -sign * tx / tl
        out.append([path[i][0] + nx * m, path[i][1] + ny * m])
    return out


def _truthy(v, default=True):
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() not in ('', '0', 'false', 'no', 'off')
    return bool(v)


def gen_route(params):
    """与 数智轨迹 的 buildLaps 逐圈对齐：每圈独立扰动（varyLaps）、逐圈递增的起点错位（stag）、
    方向（dirCW）、每圈起点位置（st），最后把各圈点表按顺序拼接返回。

    额外支持 `seed`（0/空 = 确定性预览）：
      - 每圈噪声相位、扰动幅度（按 irr 上下浮动）、起点偏移、微量转角/跑道偏移都随 seed 变化；
      - 同一份参数 + 同一个 seed 结果可复现，便于排查；每次开跑换 seed 即得到不同轨迹。
    """
    params = params if isinstance(params, dict) else {}
    mode = str(params.get('mode') or 'stadium')
    a = _finite(params.get('a', 55), 55.0, 2.0, MAX_DIM_M)
    b = _finite(params.get('b', 22), 22.0, 2.0, MAX_DIM_M)
    rot_deg = _finite(params.get('rot', 0), 0.0, -3600.0, 3600.0)
    irr = _finite(params.get('irr', 0.08), 0.08, 0.0, 1.0)
    corner = _finite(params.get('corner', 0.6), 0.6, 0.0, 1.0)
    lane = _finite(params.get('lane', 0), 0.0, -50.0, 50.0)
    stag = _finite(params.get('stag', 0), 0.0, 0.0, 10.0)
    st = _finite(params.get('st', 0), 0.0, 0.0, 10.0)
    laps_n = int(_finite(params.get('laps') or 1, 1, 1, 60))
    vary_laps = _truthy(params.get('varyLaps'), True)
    dir_cw = _truthy(params.get('dirCW'), True)
    rnd = None
    try:
        seed_raw = params.get('seed')
        if seed_raw not in (None, '', 0, '0', False):
            rnd = random.Random(int(float(seed_raw)))
    except Exception:
        rnd = None
    center = params.get('center')
    if not isinstance(center, (list, tuple)) or len(center) < 2:
        center = [39.908700, 116.397500]
    c_lat = _finite(center[0], 39.908700, -85.0, 85.0)
    c_lng = _finite(center[1], 116.397500, -180.0, 180.0)

    rot = rot_deg * math.pi / 180.0
    m_lat = 111320.0
    m_lon = max(1e-3, 111320.0 * math.cos(c_lat * math.pi / 180.0))

    used_fence = False
    if mode == 'fence':
        ring_ll = []
        raw_poly = params.get('poly') or []
        if isinstance(raw_poly, list):
            for q in raw_poly[:MAX_POLY_VERTS]:
                try:
                    la = _finite(q[0], None)
                    ln = _finite(q[1], None)
                    if -85.0 <= la <= 85.0 and -180.0 <= ln <= 180.0:
                        ring_ll.append((la, ln))
                except Exception:
                    continue
        if len(ring_ll) >= 3:
            used_fence = True
            # 直接在以 center 为原点的局部平面 (x=东向米, y=北向米) 里加密与内收，
            # 后续反变换用 lap_rot = 0.0，避免被 stadium 的 rot（默认 -80°）转出围栏。
            base = []
            for la, ln in ring_ll:
                u = (la - c_lat) * m_lat
                v = (ln - c_lng) * m_lon
                base.append([v, u])
            base = _densify(base, 1.2)
            base = _offset_ring_radial(base, -6.0 + lane)
            amp = 2.5
        else:
            base = _base_stadium(a, b)
            amp = min(a, b) * .20
    elif mode == 'stadium':
        base = _base_stadium(a, b)
        amp = min(a, b) * .20
    elif mode == 'ellipse':
        base = _base_ellipse(a, b)
        amp = min(a, b) * .20
    else:
        base = _base_rect(a, b, corner)
        amp = min(a, b) * .18

    if not used_fence:
        base = _offset_ring(base, lane)

    # 限制整条路线总点数，避免大场地 × 多圈组合触发内存/JSON 膨胀
    MAX_TOTAL_PTS = 25000
    if base and len(base) * laps_n > MAX_TOTAL_PTS:
        target_n = max(16, MAX_TOTAL_PTS // max(1, laps_n))
        step = len(base) / float(target_n)
        base = [base[int(i * step)] for i in range(target_n)]

    pts = []
    base_seed = rnd.uniform(0.0, 1000.0) if rnd is not None else 0.0
    # 黄金角递增相位：让任意圈数（5~13圈）的波形相位均匀铺开，避免多圈在局部节点扎堆重合。
    golden_ang = 2.399963229728653
    # 每次随机 seed 分配独立的全局跑道横向基线 + 温和的跨圈平滑换道曲线；
    # 取消“每圈独立旋转操场”（lap_rot 随机摆动会导致直道/弯道肩部宽窄严重不均）。
    if rnd is not None:
        run_lane = rnd.uniform(-2.2, -0.5) if used_fence else rnd.uniform(-1.0, 0.8)
        run_rot = 0.0 if used_fence else rnd.uniform(-0.006, 0.006)
        ph_l = rnd.uniform(0.0, 2.0 * math.pi)
        freq_l = rnd.uniform(1.8, 2.6)
        amp_l = rnd.uniform(0.65, 0.95) if used_fence else rnd.uniform(1.30, 1.65)
        lane_sched = []
        for lap in range(laps_n):
            t_l = 2.0 * math.pi * freq_l * (lap / max(1.0, float(laps_n))) + ph_l
            v_l = run_lane + amp_l * math.sin(t_l) + rnd.uniform(-0.30, 0.30)
            if used_fence:
                lane_sched.append(max(-3.5, min(0.4, v_l)))
            else:
                lane_sched.append(max(-2.6, min(2.0, v_l)))
    else:
        run_lane = 0.0
        run_rot = 0.0
        lane_sched = [0.0] * laps_n

    for lap in range(laps_n):
        if rnd is not None:
            lap_seed = base_seed + (lap * golden_ang + rnd.uniform(-0.20, 0.20) if vary_laps else 0.0)
            lap_irr = max(0.0, min(1.0, irr * rnd.uniform(0.85, 1.15)))
            lap_rot = 0.0 if used_fence else (rot + run_rot)
            lap_lane = lane_sched[lap]
        else:
            lap_seed = (1.7 + lap * golden_ang) if vary_laps else 1.7
            lap_irr = irr
            lap_rot = 0.0 if used_fence else rot
            lap_lane = 0.0
        # stag 作为扰动波形的逐圈相位错位（而不是截断跳点），保证切圈处连续不产生折角
        phase_off = (2.0 * math.pi * stag * (lap / float(laps_n))) if stag > 0 else 0.0
        ring = _perturb(base, lap_irr, lap_seed, amp, phase_shift=phase_off)
        if not ring:
            continue
        if lap_lane:
            ring = _offset_ring_radial(ring, lap_lane) if used_fence else _offset_ring(ring, lap_lane)
        if not dir_cw:
            ring = list(reversed(ring))
        lr_sin, lr_cos = math.sin(lap_rot), math.cos(lap_rot)
        lap_pts = []
        for x, y in ring:
            latch = c_lat + (x * lr_sin + y * lr_cos) / m_lat
            lng = c_lng + (x * lr_cos - y * lr_sin) / m_lon
            lap_pts.append((latch, lng))
        # 起点位置始终按参数 st 执行（st=0 就是 0% 起点）
        start_frac = st
        if start_frac > 0 and lap_pts:
            k = int(round(len(lap_pts) * start_frac)) % len(lap_pts)
            if k:
                lap_pts = lap_pts[k:] + lap_pts[:k]
        # 圈间平滑衔接：按上一圈末两点的切向外推目标点做横向余弦过渡，避免回拉造成尖角/折返
        if len(pts) >= 2 and lap_pts:
            p_prev, p_end = pts[-2], pts[-1]
            p_exp_lat = p_end[0] + (p_end[0] - p_prev[0])
            p_exp_lng = p_end[1] + (p_end[1] - p_prev[1])
            d_lat = p_exp_lat - lap_pts[0][0]
            d_lng = p_exp_lng - lap_pts[0][1]
            seam_m = math.hypot(d_lat * m_lat, d_lng * m_lon)
            if seam_m > 0.15:
                blend_n = min(28, max(10, int(round(seam_m * 8.0))), len(lap_pts) // 4)
                for j in range(blend_n):
                    w = 0.5 * (1.0 + math.cos(math.pi * j / float(blend_n)))
                    lap_pts[j] = (lap_pts[j][0] + d_lat * w, lap_pts[j][1] + d_lng * w)
        pts.extend(lap_pts)
    return pts
