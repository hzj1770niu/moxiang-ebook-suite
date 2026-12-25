# -*- coding: utf-8 -*-
"""书页拍摄卷曲（曲面畸变）展平：把弯曲的文字行拉直后再交给 OCR。

手机/相机拍摊开的书页时，页面沿书脊方向卷曲，文字行变成弧线：
  - OCR 检测框被拉歪，同一行被拆成几段，上下行的中心 y 互相交叉；
  - 版面排序再把相邻行横向拼成一行，出现「串行 / 错行 / 大量错字」。

本模块从墨迹分布估计每条文字行的曲线 y_i(x)，用 cv2.remap 做垂直重映射，
把弯曲行拉直成水平行，再交回原有 OCR 与行序流程。设计原则：
  1. 只有「多条文字行同向明显弯曲」才展平；平整页、线性倾斜、透视缩放、
     单行标题、表格、海报一律原样返回，不改动坐标尺寸与图像内容；
  2. 展平后若文字行的墨迹集中度没有提升，判定无效并退回原图；
  3. 调用方还会把展平图与原图的 OCR 结果做质量对比取优，绝不降低识别质量；
  4. 任何异常都退回原图，不让识别流程因本模块报错。

对外只暴露 dewarp_page(img) 与 curve_report(img)。
"""
import moxiang_diag as _diag
import math

try:
    import cv2
    import numpy as np
except Exception:  # 缺少 cv2 / numpy 时整体退化为「不展平」
    cv2 = None
    np = None

MAX_W = 900          # 分析用小图最大宽度（原图比例缩放）
NB = 18              # 竖条数量（追踪文字行曲线）
MIN_TRACK = 5        # 至少这么多条长轨迹才判定为卷曲
MIN_COVER = 0.60     # 单条轨迹至少覆盖这么多竖条才算「长轨迹」


def _small_gray(img):
    """转成小图灰度，返回 (gray, sx, sy) 比例。"""
    h, w = img.shape[:2]
    if img.ndim == 3:
        g = cv2.cvtColor(img[:, :, :3], cv2.COLOR_RGB2BGR)
        g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY)
    else:
        g = img
    scale = min(1.0, MAX_W / float(w))
    sw, sh = max(8, int(round(w * scale))), max(8, int(round(h * scale)))
    if (sw, sh) != (w, h):
        g = cv2.resize(g, (sw, sh), interpolation=cv2.INTER_AREA)
    return g, w / float(sw), h / float(sh)


def _ink(g):
    """文字墨迹二值图（文字=255），横向闭运算把同一行相邻字连起来。"""
    bw = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                               cv2.THRESH_BINARY_INV, 31, 11)
    kw = max(7, int(round(g.shape[1] / 90.0)))
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))
    ink = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, k, iterations=1)
    return ink


def _strip_peaks(ink, x0, x1, min_gap, min_amp):
    """一个竖条内的水平投影峰（返回按 y 排序的峰中心列表）。"""
    p = (ink[:, x0:x1] > 0).sum(axis=1).astype(np.float32)
    if p.size < 8:
        return []
    k = max(3, int(min_gap) // 2 | 1)
    p = cv2.blur(p.reshape(-1, 1), (1, k)).reshape(-1)
    out = []
    i = 1
    n = p.size
    while i < n - 1:
        if p[i] >= p[i - 1] and p[i] > p[i + 1] and p[i] >= min_amp:
            # 与前一个峰保持最小间距，取更强者
            if out and i - out[-1] < min_gap:
                if p[i] > p[out[-1]]:
                    out[-1] = i
            else:
                out.append(i)
        i += 1
    return out


def _fit_quad(xs, ys):
    """稳健二次拟合，返回 (系数, 有效点掩膜)；点太少返回 None。"""
    if len(xs) < 6:
        return None
    x = np.asarray(xs, dtype=np.float64)
    y = np.asarray(ys, dtype=np.float64)
    # 归一化 x 到 [-1, 1]，避免大数条件数恶化
    cx, half = (x[0] + x[-1]) / 2.0, max(1.0, (x[-1] - x[0]) / 2.0)
    t = (x - cx) / half
    for _ in range(2):
        c = np.polyfit(t, y, 2)
        r = y - np.polyval(c, t)
        mad = float(np.median(np.abs(r - np.median(r))))
        keep = np.abs(r) <= max(2.0, 2.5 * mad)
        if keep.sum() < 6 or keep.all():
            break
        t, y = t[keep], y[keep]
    c = np.polyfit(t, y, 2)
    return c, cx, half


def _poly_at(c, cx, half, x):
    return float(np.polyval(c, (float(x) - cx) / half))


def _deviation(c, cx, half, x0, x1):
    """二次曲线相对端点连线的最大偏离（弯曲幅度，线性倾斜不算）。"""
    a, b, _c = c
    t0, t1 = (x0 - cx) / half, (x1 - cx) / half
    # 去掉线性部分后：a*(t-t0)*(t-t1)，极值在 (t0+t1)/2
    tm = (t0 + t1) / 2.0
    return abs(a * (tm - t0) * (tm - t1))


def _trace_curves(ink):
    """把竖条投影峰追踪成文字行轨迹，并稳健拟合二次曲线。"""
    h, w = ink.shape
    step_guess = max(8.0, h / 30.0)          # 初始行距估计
    min_gap = max(6.0, step_guess * 0.55)
    min_amp = max(2.0, (w / float(NB)) * 0.035)
    strip_w = w / float(NB)
    xs = []
    for j in range(NB):
        x0 = max(0, int(j * strip_w - strip_w * 0.25))
        x1 = min(w, int((j + 1) * strip_w + strip_w * 0.25))
        xs.append((x0 + x1) / 2.0)
    peaks = [_strip_peaks(ink, max(0, int(j * strip_w - strip_w * 0.25)),
                          min(w, int((j + 1) * strip_w + strip_w * 0.25)),
                          min_gap, min_amp) for j in range(NB)]

    tracks = []      # 每项 [(j, y), ...]
    active = []      # 活动轨迹索引
    for j, pk in enumerate(peaks):
        used = set()
        for ti in list(active):
            tr = tracks[ti]
            pred = tr[-1][1] + (tr[-1][1] - tr[-2][1] if len(tr) > 1 else 0.0)
            best, bd = None, 1e9
            for k, y in enumerate(pk):
                if k in used:
                    continue
                d = abs(y - pred)
                if d < bd:
                    best, bd = k, d
            if best is not None and bd <= max(8.0, step_guess * 0.65):
                used.add(best)
                tr.append((j, pk[best]))
            else:
                active.remove(ti)
        for k, y in enumerate(pk):
            if k not in used:
                tracks.append([(j, y)])
                active.append(len(tracks) - 1)

    curves = []
    for tr in tracks:
        if len(tr) < max(6, int(NB * MIN_COVER)):
            continue
        xx = [xs[j] for j, _y in tr]
        yy = [float(y) for _j, y in tr]
        fit = _fit_quad(xx, yy)
        if fit is None:
            continue
        c, cx, half = fit
        x0, x1 = min(xx), max(xx)
        dev = _deviation(c, cx, half, x0, x1)
        curves.append(dict(c=c, cx=cx, half=half, x0=x0, x1=x1,
                           dev=dev, flat=float(np.median(yy)),
                           sign=1 if c[0] > 0 else -1))
    return curves, xs


def _concentration(ink):
    """行墨迹集中度：投影平方和，行越集中数值越大。"""
    p = (ink > 0).sum(axis=1).astype(np.float64)
    return float(np.dot(p, p))


def _judge(curves, ink):
    """是否确为卷曲页：行数、覆盖、同向性、弯曲幅度四项都要达标。"""
    if len(curves) < MIN_TRACK:
        return 0.0
    signs = [c["sign"] for c in curves]
    major = 1 if signs.count(1) >= signs.count(-1) else -1
    same = signs.count(major) / float(len(signs))
    if same < 0.75:
        return 0.0
    devs = sorted(c["dev"] for c in curves)
    med_dev = devs[len(devs) // 2]
    flats = sorted(c["flat"] for c in curves)
    steps = [flats[i + 1] - flats[i] for i in range(len(flats) - 1)
             if flats[i + 1] - flats[i] > 2.0]
    med_step = sorted(steps)[len(steps) // 2] if steps else max(12.0, ink.shape[0] / 30.0)
    need = max(2.5, min(med_step * 0.16, 25.0))
    if med_dev < need:
        return 0.0
    return med_dev


def _remap_offset(ink, curves, xs):
    """按曲线控制点构造 (小图高, 小图宽) 的垂直偏移场，单位=小图像素。"""
    h, w = ink.shape
    good = [c for c in curves if c["dev"] > 0]
    order = np.argsort([c["flat"] for c in good])
    flats = np.array([c["flat"] for c in good], dtype=np.float64)[order]
    off = np.zeros((h, len(xs)), dtype=np.float32)
    for j, x in enumerate(xs):
        vals = []
        for c in good:
            xc = min(max(x, c["x0"]), c["x1"])
            vals.append(_poly_at(c["c"], c["cx"], c["half"], xc))
        # 与 flats 一一对应（曲线按 flat 排序）
        delta = np.asarray(vals, dtype=np.float64)[order] - flats
        # 保证控制点 y 单调递增（数值异常时退回不展平）
        if np.any(np.diff(flats) <= 0):
            return None
        off[:, j] = np.interp(np.arange(h, dtype=np.float64), flats, delta,
                              left=delta[0], right=delta[-1])
    # 沿 x 在竖条中心之间线性插值成连续场
    xgrid = np.asarray(xs, dtype=np.float64)
    t = (np.arange(w, dtype=np.float64) - xgrid[0]) / max(1.0, xgrid[1] - xgrid[0])
    j0 = np.clip(np.floor(t).astype(int), 0, len(xs) - 1)
    j1 = np.clip(j0 + 1, 0, len(xs) - 1)
    a = np.clip(t - j0, 0.0, 1.0).astype(np.float32)[None, :]
    return off[:, j0] * (1.0 - a) + off[:, j1] * a


def dewarp_page(img):
    """返回展平后的图（同尺寸同通道）；判定不是卷曲页或无效时返回 None。"""
    if cv2 is None or np is None or img is None:
        return None
    try:
        h, w = img.shape[:2]
        if h < 120 or w < 120 or h > 12000 or w > 12000:
            return None
        g, sx, sy = _small_gray(img)
        if g.shape[1] < 200 or g.shape[0] < 200:
            return None
        ink = _ink(g)
        curves, xs = _trace_curves(ink)
        if not _judge(curves, ink):
            return None
        off = _remap_offset(ink, curves, xs)
        if off is None:
            return None
        # 偏移场从小图放大到原图尺寸；remap 的 map 决定输出尺寸，
        # 必须与原图同为 (h, w)，否则会把整页缩小（识别分辨率下降）。
        off_full = cv2.resize(off, (w, h), interpolation=cv2.INTER_LINEAR)
        yy = np.arange(h, dtype=np.float32)[:, None]
        map_y = yy + off_full * sy
        map_x = np.tile(np.arange(w, dtype=np.float32)[None, :], (h, 1))
        flat = cv2.remap(img, map_x.astype(np.float32), map_y.astype(np.float32),
                         cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        # 有效性检查：展平后行墨迹必须更集中，否则不采用
        fg, _sx, _sy = _small_gray(flat)
        if _concentration(_ink(fg)) <= _concentration(ink) * 1.02:
            return None
        return flat
    except Exception:
        return None


def curve_report(img):
    """诊断用：返回是否判定为卷曲、轨迹数、弯曲幅度中位数、展平后集中度比。"""
    out = dict(curled=False, curves=0, deviation=0.0, gain=0.0)
    if cv2 is None or np is None or img is None:
        return out
    try:
        g, _sx, _sy = _small_gray(img)
        ink = _ink(g)
        curves, xs = _trace_curves(ink)
        dev = _judge(curves, ink)
        out.update(curves=len(curves), deviation=round(float(dev), 2),
                   curled=bool(dev))
        flat = dewarp_page(img)
        if flat is not None:
            fg, _a, _b = _small_gray(flat)
            c0, c1 = _concentration(ink), _concentration(_ink(fg))
            out["gain"] = round(c1 / max(1.0, c0), 3)
    except Exception as _e:
        _diag.swallow(_e, "moxiang_page_dewarp.py:279")
    return out
