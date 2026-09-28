"""生成科技风格的启动图标（assets/icon.ico + assets/icon-256.png）。

纯 Python 实现：先用矢量数学在 768×768 的主画布上绘制（含柔光环），
再按需盒式降采样到各个尺寸，天然获得高质量抗锯齿。
颜色以**预乘 alpha** 存储，避免缩小后边缘出现暗边。

设计：深色圆角底 + 青色六边形光环 + 白色对勾，取「已解锁 / 科技」的意象。

用法::

    python make_icon.py
"""

from __future__ import annotations

import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sat import gdiimage  # noqa: E402

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(TOOL, "assets")
MASTER = 768
SIZES = (16, 24, 32, 48, 64, 128, 256)

# 调色板
BG_TOP = (0x1B, 0x2B, 0x45)
BG_BOTTOM = (0x0A, 0x10, 0x18)
RING = (0x38, 0xBD, 0xF8)
RING_HOT = (0x7D, 0xD3, 0xFC)
CHECK = (0xEC, 0xF9, 0xFF)


# --------------------------------------------------------------------------
# 几何
# --------------------------------------------------------------------------


def _rounded_rect_sd(px: float, py: float, half: float, radius: float) -> float:
    qx = abs(px) - (half - radius)
    qy = abs(py) - (half - radius)
    ax, ay = max(qx, 0.0), max(qy, 0.0)
    return math.hypot(ax, ay) + min(max(qx, qy), 0.0) - radius


def _hexagon_vertices(radius: float):
    """尖顶正六边形，顶点按顺序排列。"""
    return [
        (radius * math.cos(math.radians(a)), radius * math.sin(math.radians(a)))
        for a in (90, 150, 210, 270, 330, 30)
    ]


def _polygon_sd(px: float, py: float, verts) -> float:
    """正多边形的有符号距离（负值在内部）。iq 的经典写法。"""
    n = len(verts)
    dx = px - verts[0][0]
    dy = py - verts[0][1]
    dist2 = dx * dx + dy * dy
    sign = 1.0
    for i in range(n):
        j = (i + 1) % n
        ex = verts[j][0] - verts[i][0]
        ey = verts[j][1] - verts[i][1]
        wx = px - verts[i][0]
        wy = py - verts[i][1]
        t = (wx * ex + wy * ey) / (ex * ex + ey * ey)
        t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
        bx = wx - ex * t
        by = wy - ey * t
        d = bx * bx + by * by
        if d < dist2:
            dist2 = d
        c1 = py >= verts[i][1]
        c2 = py < verts[j][1]
        c3 = (ex * (py - verts[i][1]) > ey * (px - verts[i][0]))
        if (c1 and c2 and c3) or ((not c1) and (not c2) and (not c3)):
            sign = -sign
    return sign * math.sqrt(dist2)


def _segment_sd(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    ex, ey = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    t = (wx * ex + wy * ey) / (ex * ex + ey * ey)
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return math.hypot(wx - ex * t, wy - ey * t)


def _polyline_sd(px: float, py: float, points) -> float:
    best = float("inf")
    for i in range(len(points) - 1):
        d = _segment_sd(px, py, *points[i], *points[i + 1])
        if d < best:
            best = d
    return best


def _mix(a, b, t: float):
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def _over(dst, src, alpha: float):
    """src over dst（两者都是预乘 alpha 的 (r,g,b,a) 元组，a 为 0..1）。"""
    sr, sg, sb, sa = src
    dr, dg, db, da = dst
    a = alpha * sa
    out_a = a + da * (1.0 - a)
    if out_a <= 0.0:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        sr * a + dr * (1.0 - a),
        sg * a + dg * (1.0 - a),
        sb * a + db * (1.0 - a),
        out_a,
    )


# --------------------------------------------------------------------------
# 绘制
# --------------------------------------------------------------------------


def render_master(n: int = MASTER) -> bytearray:
    """渲染主画布，返回预乘 alpha 的 RGBA 字节。"""
    hex_radius = n * 0.335            # 六边形外接圆半径
    ring_half = n * 0.030             # 环形描边半宽
    glow_half = n * 0.085             # 外发光半宽
    half = n * 0.462                  # 圆角方半宽
    corner = n * 0.215                # 圆角半径
    verts = _hexagon_vertices(hex_radius)
    # 注意：px/py 是「相对画布中心」的坐标，所以这里也必须用相对坐标
    check_pts = [
        (n * (0.345 - 0.5), n * (0.525 - 0.5)),
        (n * (0.448 - 0.5), n * (0.635 - 0.5)),
        (n * (0.672 - 0.5), n * (0.378 - 0.5)),
    ]
    check_half = n * 0.050

    buf = bytearray(n * n * 4)
    center = n * 0.5
    glow_outer2 = (hex_radius + glow_half * 2.2) ** 2

    for y in range(n):
        py = y + 0.5 - center
        row = y * n * 4
        # 背景渐变按行预计算
        bg = _mix(BG_TOP, BG_BOTTOM, y / max(1, n - 1))
        for x in range(n):
            px = x + 0.5 - center
            acc = (0.0, 0.0, 0.0, 0.0)

            # 1) 圆角方形底
            bsd = _rounded_rect_sd(px, py, half, corner)
            if bsd < 0.0:
                # 边缘 1.2px 内做一点羽化，避免缩小后发硬
                cover = min(1.0, max(0.0, -bsd / 1.2))
                acc = _over(acc, (bg[0] / 255, bg[1] / 255, bg[2] / 255, 1.0), cover)

            # 2) 环形（先做圆形预筛，跳过绝大多数像素）
            r2 = px * px + py * py
            if r2 < glow_outer2:
                sd = abs(_polygon_sd(px, py, verts))
                if sd < glow_half:
                    # 外发光：越靠外越淡
                    t = sd / glow_half
                    glow_a = (1.0 - t) ** 2.2 * 0.55
                    acc = _over(acc, (RING[0] / 255, RING[1] / 255, RING[2] / 255, 1.0), glow_a)
                if sd < ring_half * 1.6:
                    cover = min(1.0, max(0.0, (ring_half * 1.6 - sd) / (ring_half * 0.9)))
                    # 环本身用靠近顶部的亮色，形成金属感
                    hot = _mix(RING, RING_HOT, 0.5 - (py / n))
                    acc = _over(acc, (hot[0] / 255, hot[1] / 255, hot[2] / 255, 1.0), cover)

            # 3) 对勾
            if (n * 0.29 < x < n * 0.73) and (n * 0.31 < y < n * 0.71):
                sd = _polyline_sd(px, py, check_pts)
                if sd < check_half + 1.2:
                    cover = min(1.0, max(0.0, (check_half + 1.2 - sd) / 1.2))
                    acc = _over(acc, (CHECK[0] / 255, CHECK[1] / 255, CHECK[2] / 255, 1.0), cover)

            # 写回预乘 alpha
            i = row + x * 4
            buf[i] = int(min(255.0, acc[0] * 255.0))
            buf[i + 1] = int(min(255.0, acc[1] * 255.0))
            buf[i + 2] = int(min(255.0, acc[2] * 255.0))
            buf[i + 3] = int(min(255.0, acc[3] * 255.0))
    return buf


def downsample(buf: bytearray, n: int, size: int) -> bytes:
    """盒式降采样，返回**非预乘**的 RGBA。"""
    ratio = n / size
    out = bytearray(size * size * 4)
    for oy in range(size):
        y0 = int(oy * ratio)
        y1 = max(y0 + 1, int((oy + 1) * ratio))
        for ox in range(size):
            x0 = int(ox * ratio)
            x1 = max(x0 + 1, int((ox + 1) * ratio))
            sr = sg = sb = sa = 0
            count = (y1 - y0) * (x1 - x0)
            for y in range(y0, min(y1, n)):
                base = y * n * 4
                for x in range(x0, min(x1, n)):
                    i = base + x * 4
                    sr += buf[i]
                    sg += buf[i + 1]
                    sb += buf[i + 2]
                    sa += buf[i + 3]
            if count <= 0:
                continue
            a = sa / count
            i = (oy * size + ox) * 4
            if a <= 0.5:
                out[i] = out[i + 1] = out[i + 2] = out[i + 3] = 0
                continue
            # 反预乘
            scale = 255.0 / a if a else 0.0
            out[i] = min(255, int(sr / count * scale))
            out[i + 1] = min(255, int(sg / count * scale))
            out[i + 2] = min(255, int(sb / count * scale))
            out[i + 3] = min(255, int(a))
    return bytes(out)


def write_ico(path: str, frames) -> None:
    """frames: [(size, png_bytes)]；ICO 内嵌 PNG（Vista 以后支持）。"""
    count = len(frames)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = b""
    blob = b""
    for size, png in frames:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        blob += png
    with open(path, "wb") as fh:
        fh.write(header + entries + blob)


def main() -> int:
    os.makedirs(ASSETS, exist_ok=True)
    print(f"渲染主画布 {MASTER}×{MASTER}…")
    master = render_master(MASTER)

    frames = []
    for size in SIZES:
        rgba = downsample(master, MASTER, size)
        png = gdiimage.png_from_rgba(rgba, size, size)
        frames.append((size, png))
        print(f"  {size}×{size}  ->  {len(png)} 字节 PNG")
        if size == 256:
            with open(os.path.join(ASSETS, "icon-256.png"), "wb") as fh:
                fh.write(png)

    ico_path = os.path.join(ASSETS, "icon.ico")
    write_ico(ico_path, frames)
    print(f"已写入 {ico_path}（{os.path.getsize(ico_path)} 字节，{len(frames)} 个尺寸）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
