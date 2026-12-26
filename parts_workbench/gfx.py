# SPDX-License-Identifier: GPL-3.0-or-later
"""Small immediate-mode drawing toolkit used by the Parts Workbench overlay.

Only Blender 5.x APIs are used (no BGL).  Everything is drawn in region-local
pixels from a ``POST_PIXEL`` draw handler.
"""

from __future__ import annotations

import math
import os

import blf
import bpy
import gpu
from gpu_extras.batch import batch_for_shader

# ---------------------------------------------------------------------------
# Fonts / text
# ---------------------------------------------------------------------------

_font_id = 0
_font_path = ""
_font_ready = False


def _font_candidates():
    yield_these = []
    try:
        base = bpy.utils.system_resource("DATAFILES")
        if base:
            yield_these.append(os.path.join(base, "fonts", "Noto Sans CJK Regular.woff2"))
            yield_these.append(os.path.join(base, "fonts", "NotoSansCJK-VF.otf"))
            try:
                for name in os.listdir(os.path.join(base, "fonts")):
                    low = name.lower()
                    if "cjk" in low and low.endswith((".woff2", ".otf", ".ttf")):
                        yield_these.append(os.path.join(base, "fonts", name))
            except Exception:
                pass
    except Exception:
        pass

    if os.name == "nt":
        win = os.environ.get("WINDIR", r"C:\Windows")
        for name in ("msyh.ttc", "msyh.ttf", "simhei.ttf", "Deng.ttf", "simsun.ttc"):
            yield_these.append(os.path.join(win, "Fonts", name))
    elif os.name == "darwin":
        yield_these.extend([
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
        ])
    else:
        yield_these.extend([
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ])
    return yield_these


def load_font():
    global _font_id, _font_path, _font_ready
    if _font_ready:
        return _font_id
    _font_ready = True
    for path in _font_candidates():
        try:
            if not path or not os.path.isfile(path):
                continue
            fid = blf.load(path)
            if fid is not None and fid >= 0:
                _font_id = fid
                _font_path = path
                break
        except Exception:
            continue
    else:
        _font_id = 0
        _font_path = ""
    return _font_id


def unload_font():
    global _font_id, _font_ready, _font_path
    if _font_path:
        try:
            blf.unload(_font_path)
        except Exception:
            pass
    _font_id = 0
    _font_path = ""
    _font_ready = False


def font_id():
    return load_font()


def text_size(text, size):
    fid = load_font()
    try:
        blf.size(fid, float(size))
        return blf.dimensions(fid, str(text))
    except Exception:
        return (0.0, 0.0)


def fit_text(text, max_width, size, ellipsis="…"):
    text = str(text)
    if max_width <= 0:
        return ""
    if text_size(text, size)[0] <= max_width:
        return text
    lo, hi = 0, len(text)
    best = ellipsis
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip() + ellipsis
        if text_size(candidate, size)[0] <= max_width:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def draw_text(x, y, text, size, color, align="LEFT", valign="BOTTOM", max_width=None):
    """Draw text using region pixel coordinates (origin bottom-left)."""
    text = str(text)
    if max_width is not None:
        text = fit_text(text, max_width, size)
    if not text:
        return
    fid = load_font()
    try:
        blf.size(fid, float(size))
        w, h = blf.dimensions(fid, text)
        if align == "CENTER":
            x -= w * 0.5
        elif align == "RIGHT":
            x -= w
        if valign == "CENTER":
            y -= h * 0.5
        elif valign == "TOP":
            y -= h
        blf.color(fid, color[0], color[1], color[2], color[3] if len(color) > 3 else 1.0)
        blf.position(fid, x, y, 0)
        blf.draw(fid, text)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Shaders and batches
# ---------------------------------------------------------------------------

def uniform_shader():
    return gpu.shader.from_builtin("UNIFORM_COLOR")


def _image_shader():
    try:
        return gpu.shader.from_builtin("IMAGE_SCENE_LINEAR_TO_REC709_SRGB")
    except Exception:
        return gpu.shader.from_builtin("IMAGE")


def _draw_tris(verts, color, shader=None, blend="ALPHA"):
    if not verts:
        return
    shader = shader or uniform_shader()
    batch = batch_for_shader(shader, "TRIS", {"pos": verts})
    prev_blend = None
    try:
        prev_blend = gpu.state.blend_get()
    except Exception:
        pass
    try:
        gpu.state.blend_set(blend)
        shader.uniform_float("color", color)
        batch.draw(shader)
    finally:
        try:
            gpu.state.blend_set(prev_blend or "NONE")
        except Exception:
            try:
                gpu.state.blend_set("NONE")
            except Exception:
                pass


def draw_rect(x, y, w, h, color, radius=0.0, segments=6):
    """Filled rectangle; coordinates are bottom-left + size."""
    if w <= 0.0 or h <= 0.0 or color[3] <= 0.0:
        return
    if radius <= 0.0:
        verts = (
            (x, y), (x + w, y), (x + w, y + h),
            (x, y), (x + w, y + h), (x, y + h),
        )
    else:
        r = min(radius, w * 0.5, h * 0.5)
        if r <= 0.01:
            draw_rect(x, y, w, h, color, 0.0)
            return
        pts = []
        corners = (
            (x + w - r, y + r, -90.0, 0.0),
            (x + w - r, y + h - r, 0.0, 90.0),
            (x + r, y + h - r, 90.0, 180.0),
            (x + r, y + r, 180.0, 270.0),
        )
        for cx, cy, a0, a1 in corners:
            for i in range(segments + 1):
                ang = math.radians(a0 + (a1 - a0) * i / segments)
                pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        cxm = x + w * 0.5
        cym = y + h * 0.5
        verts = []
        n = len(pts)
        for i in range(n):
            p0 = pts[i]
            p1 = pts[(i + 1) % n]
            verts.append((cxm, cym))
            verts.append(p0)
            verts.append(p1)
    _draw_tris(verts, color)


def draw_rect_outline(x, y, w, h, color, radius=0.0, thickness=1.0):
    """Draw an outlined rectangle (transparent interior)."""
    if w <= 0 or h <= 0:
        return
    if radius > 0.0:
        _rounded_outline_only(x, y, w, h, color, radius, thickness)
    else:
        draw_rect(x, y, w, thickness, color)
        draw_rect(x, y + h - thickness, w, thickness, color)
        draw_rect(x, y, thickness, h, color)
        draw_rect(x + w - thickness, y, thickness, h, color)


def _rounded_outline_only(x, y, w, h, color, radius, thickness):
    """Draw a rounded rectangle border as a single ring mesh."""
    r = min(radius, w * 0.5, h * 0.5)
    if r <= 0.0:
        return
    segments = 6
    outer = []
    inner = []
    ri = max(r - thickness, 0.0)
    corners = (
        (x + w - r, y + r, -90.0, 0.0, x + w - ri, y + ri),
        (x + w - r, y + h - r, 0.0, 90.0, x + w - ri, y + h - ri),
        (x + r, y + h - r, 90.0, 180.0, x + ri, y + h - ri),
        (x + r, y + r, 180.0, 270.0, x + ri, y + ri),
    )
    for cx, cy, a0, a1, cxi, cyi in corners:
        for i in range(segments + 1):
            ang = math.radians(a0 + (a1 - a0) * i / segments)
            outer.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
            inner.append((cxi + math.cos(ang) * ri, cyi + math.sin(ang) * ri))
    verts = []
    n = len(outer)
    for i in range(n):
        j = (i + 1) % n
        o0, o1 = outer[i], outer[j]
        i0, i1 = inner[i], inner[j]
        verts.extend((o0[0], o0[1], o1[0], o1[1], i1[0], i1[1]))
        verts.extend((o0[0], o0[1], i1[0], i1[1], i0[0], i0[1]))
    _draw_tris(verts, color)


def draw_border(x, y, w, h, fill, border, radius=10.0, thickness=1.0):
    """Filled rounded card with a 1px border."""
    draw_rect(x, y, w, h, border, radius=radius)
    draw_rect(x + thickness, y + thickness, w - 2 * thickness, h - 2 * thickness,
              fill, radius=max(radius - thickness, 0.0))


def draw_round_outline(x, y, w, h, color, radius=10.0, thickness=1.0):
    _rounded_outline_only(x, y, w, h, color, radius, thickness)


def draw_circle(cx, cy, radius, color, segments=32, fill=True):
    if radius <= 0.0:
        return
    if fill:
        verts = []
        for i in range(segments):
            a0 = 2.0 * math.pi * i / segments
            a1 = 2.0 * math.pi * (i + 1) / segments
            verts.append((cx, cy))
            verts.append((cx + math.cos(a0) * radius, cy + math.sin(a0) * radius))
            verts.append((cx + math.cos(a1) * radius, cy + math.sin(a1) * radius))
        _draw_tris(verts, color)
    else:
        pts = [
            (cx + math.cos(2 * math.pi * i / segments) * radius,
             cy + math.sin(2 * math.pi * i / segments) * radius)
            for i in range(segments + 1)
        ]
        _draw_polyline(pts, color, 1.5, closed=False)


def _draw_polyline(points, color, width=1.5, closed=False):
    if len(points) < 2:
        return
    pts = list(points)
    if closed and pts[0] != pts[-1]:
        pts.append(pts[0])
    shader = uniform_shader()
    batch = batch_for_shader(shader, "LINE_STRIP", {"pos": pts})
    prev_blend = None
    try:
        prev_blend = gpu.state.blend_get()
    except Exception:
        pass
    try:
        gpu.state.blend_set("ALPHA")
        gpu.state.line_width_set(width)
        shader.uniform_float("color", color)
        batch.draw(shader)
    finally:
        try:
            gpu.state.line_width_set(1.0)
            gpu.state.blend_set(prev_blend or "NONE")
        except Exception:
            pass


def draw_line(x1, y1, x2, y2, color, width=1.5):
    _draw_polyline([(x1, y1), (x2, y2)], color, width)


def draw_ellipse(cx, cy, rx, ry, color, width=1.5, segments=32):
    pts = [
        (cx + math.cos(2 * math.pi * i / segments) * rx,
         cy + math.sin(2 * math.pi * i / segments) * ry)
        for i in range(segments + 1)
    ]
    _draw_polyline(pts, color, width)


def draw_arc(cx, cy, radius, a0, a1, color, width=1.5, segments=20):
    pts = []
    for i in range(segments + 1):
        ang = math.radians(a0 + (a1 - a0) * i / segments)
        pts.append((cx + math.cos(ang) * radius, cy + math.sin(ang) * radius))
    _draw_polyline(pts, color, width)


# ---------------------------------------------------------------------------
# Textures
# ---------------------------------------------------------------------------

def draw_image(texture, x, y, w, h):
    if texture is None or w <= 0 or h <= 0:
        return
    shader = _image_shader()
    coords = (
        (x, y), (x + w, y), (x + w, y + h),
        (x, y), (x + w, y + h), (x, y + h),
    )
    uvs = (
        (0.0, 0.0), (1.0, 0.0), (1.0, 1.0),
        (0.0, 0.0), (1.0, 1.0), (0.0, 1.0),
    )
    batch = batch_for_shader(
        shader, "TRIS",
        {"pos": coords, "texCoord": uvs},
    )
    prev_blend = None
    try:
        prev_blend = gpu.state.blend_get()
    except Exception:
        pass
    try:
        gpu.state.blend_set("ALPHA")
        try:
            shader.bind()
        except Exception:
            pass
        shader.uniform_sampler("image", texture)
        batch.draw(shader)
    finally:
        try:
            gpu.state.blend_set(prev_blend or "NONE")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Vector icons
# ---------------------------------------------------------------------------

def _hexagon_points(cx, cy, s):
    return [
        (cx, cy + 0.45 * s),
        (cx + 0.40 * s, cy + 0.22 * s),
        (cx + 0.40 * s, cy - 0.22 * s),
        (cx, cy - 0.45 * s),
        (cx - 0.40 * s, cy - 0.22 * s),
        (cx - 0.40 * s, cy + 0.22 * s),
    ]


def draw_icon(name, cx, cy, size, color, width=1.5):
    """Draw a small vector icon centred at (cx, cy)."""
    s = float(size)
    w = width

    if name == "plus":
        draw_line(cx - 0.32 * s, cy, cx + 0.32 * s, cy, color, w)
        draw_line(cx, cy - 0.32 * s, cx, cy + 0.32 * s, color, w)
    elif name == "arrow_left":
        draw_line(cx + 0.30 * s, cy, cx - 0.26 * s, cy, color, w)
        draw_line(cx - 0.26 * s, cy, cx - 0.02 * s, cy + 0.24 * s, color, w)
        draw_line(cx - 0.26 * s, cy, cx - 0.02 * s, cy - 0.24 * s, color, w)
    elif name == "arrow_down":
        draw_line(cx - 0.22 * s, cy + 0.12 * s, cx, cy - 0.12 * s, color, w)
        draw_line(cx + 0.22 * s, cy + 0.12 * s, cx, cy - 0.12 * s, color, w)
    elif name == "arrow_up":
        draw_line(cx - 0.22 * s, cy - 0.12 * s, cx, cy + 0.12 * s, color, w)
        draw_line(cx + 0.22 * s, cy - 0.12 * s, cx, cy + 0.12 * s, color, w)
    elif name == "chevron_right":
        draw_line(cx - 0.12 * s, cy + 0.24 * s, cx + 0.14 * s, cy, color, w)
        draw_line(cx - 0.12 * s, cy - 0.24 * s, cx + 0.14 * s, cy, color, w)
    elif name == "check":
        draw_line(cx - 0.28 * s, cy + 0.0 * s, cx - 0.07 * s, cy - 0.23 * s, color, w)
        draw_line(cx - 0.07 * s, cy - 0.23 * s, cx + 0.30 * s, cy + 0.26 * s, color, w)
    elif name == "cube":
        pts = _hexagon_points(cx, cy, s)
        _draw_polyline(pts, color, w, closed=True)
        draw_line(cx, cy, cx - 0.40 * s, cy + 0.22 * s, color, w)
        draw_line(cx, cy, cx + 0.40 * s, cy + 0.22 * s, color, w)
        draw_line(cx, cy, cx, cy - 0.45 * s, color, w)
    elif name == "object_mode":
        r = 0.24 * s
        draw_rect_outline(cx - r, cy - r, 2.0 * r, 2.0 * r, color,
                          radius=0.03 * s, thickness=w)
        outer = 0.43 * s
        arm = 0.15 * s
        for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            px = cx + sx * outer
            py = cy + sy * outer
            draw_line(px, py, px - sx * arm, py, color, w)
            draw_line(px, py, px, py - sy * arm, color, w)
    elif name == "cylinder":
        rx, ry = 0.36 * s, 0.13 * s
        top_y, bot_y = cy + 0.28 * s, cy - 0.28 * s
        draw_ellipse(cx, top_y, rx, ry, color, w, segments=24)
        draw_ellipse(cx, bot_y, rx, ry, color, w, segments=24)
        draw_line(cx - rx, top_y, cx - rx, bot_y, color, w)
        draw_line(cx + rx, top_y, cx + rx, bot_y, color, w)
    elif name == "sphere":
        draw_circle(cx, cy, 0.40 * s, color, segments=28, fill=False)
        draw_ellipse(cx, cy, 0.17 * s, 0.40 * s, color, w, segments=24)
        draw_ellipse(cx, cy, 0.40 * s, 0.16 * s, color, w, segments=24)
    elif name == "cone":
        draw_line(cx, cy + 0.42 * s, cx - 0.35 * s, cy - 0.30 * s, color, w)
        draw_line(cx, cy + 0.42 * s, cx + 0.35 * s, cy - 0.30 * s, color, w)
        draw_ellipse(cx, cy - 0.30 * s, 0.35 * s, 0.11 * s, color, w, segments=24)
    elif name == "torus":
        draw_circle(cx, cy, 0.43 * s, color, segments=32, fill=False)
        draw_circle(cx, cy, 0.19 * s, color, segments=24, fill=False)
    elif name == "plane":
        pts = [
            (cx - 0.43 * s, cy - 0.10 * s),
            (cx + 0.24 * s, cy - 0.30 * s),
            (cx + 0.43 * s, cy + 0.10 * s),
            (cx - 0.24 * s, cy + 0.30 * s),
        ]
        _draw_polyline(pts, color, w, closed=True)
    elif name == "empty":
        draw_circle(cx, cy, 0.38 * s, color, segments=28, fill=False)
        draw_icon("plus", cx, cy, s * 0.72, color, w)
    elif name == "selection":
        # dashed selection frame + cursor arrow
        for dx, dy, ex, ey in (
            (-0.36, 0.36, -0.12, 0.36), (-0.36, 0.36, -0.36, 0.12),
            (0.36, 0.36, 0.12, 0.36), (0.36, 0.36, 0.36, 0.12),
            (-0.36, -0.36, -0.12, -0.36), (-0.36, -0.36, -0.36, -0.12),
            (0.36, -0.36, 0.12, -0.36), (0.36, -0.36, 0.36, -0.12),
        ):
            draw_line(cx + dx * s, cy + dy * s, cx + ex * s, cy + ey * s, color, w)
        draw_line(cx - 0.08 * s, cy + 0.12 * s, cx + 0.18 * s, cy - 0.06 * s, color, w)
        draw_line(cx - 0.08 * s, cy + 0.12 * s, cx - 0.03 * s, cy - 0.20 * s, color, w)
        draw_line(cx - 0.03 * s, cy - 0.20 * s, cx + 0.18 * s, cy - 0.06 * s, color, w)
    elif name == "modifier":
        for i, yy in enumerate((0.28, 0.0, -0.28)):
            y = cy + yy * s
            draw_line(cx - 0.40 * s, y, cx + 0.40 * s, y, color, w)
            kx = cx + (0.12, -0.18, 0.24)[i] * s
            draw_circle(kx, y, 0.075 * s, color, segments=16, fill=True)
    elif name == "more":
        for dx in (-0.28, 0.0, 0.28):
            draw_circle(cx + dx * s, cy, 0.065 * s, color, segments=16, fill=True)
    elif name == "trash":
        draw_line(cx - 0.34 * s, cy + 0.28 * s, cx + 0.34 * s, cy + 0.28 * s, color, w)
        draw_line(cx - 0.13 * s, cy + 0.28 * s, cx - 0.10 * s, cy + 0.41 * s, color, w)
        draw_line(cx + 0.13 * s, cy + 0.28 * s, cx + 0.10 * s, cy + 0.41 * s, color, w)
        draw_line(cx - 0.10 * s, cy + 0.41 * s, cx + 0.10 * s, cy + 0.41 * s, color, w)
        draw_line(cx - 0.25 * s, cy + 0.28 * s, cx - 0.18 * s, cy - 0.38 * s, color, w)
        draw_line(cx + 0.25 * s, cy + 0.28 * s, cx + 0.18 * s, cy - 0.38 * s, color, w)
        draw_line(cx - 0.18 * s, cy - 0.38 * s, cx + 0.18 * s, cy - 0.38 * s, color, w)
        draw_line(cx - 0.08 * s, cy + 0.14 * s, cx - 0.06 * s, cy - 0.24 * s, color, w)
        draw_line(cx + 0.08 * s, cy + 0.14 * s, cx + 0.06 * s, cy - 0.24 * s, color, w)
    elif name == "pencil":
        draw_line(cx - 0.30 * s, cy - 0.32 * s, cx + 0.28 * s, cy + 0.26 * s, color, w)
        draw_line(cx - 0.30 * s, cy - 0.32 * s, cx - 0.36 * s, cy - 0.12 * s, color, w)
        draw_line(cx - 0.30 * s, cy - 0.32 * s, cx - 0.10 * s, cy - 0.36 * s, color, w)
        draw_line(cx + 0.28 * s, cy + 0.26 * s, cx + 0.38 * s, cy + 0.34 * s, color, w)
    elif name == "copy":
        draw_rect_outline(cx - 0.38 * s, cy - 0.36 * s, 0.52 * s, 0.54 * s,
                          color, radius=0.08 * s, thickness=w)
        draw_rect_outline(cx - 0.12 * s, cy - 0.10 * s, 0.52 * s, 0.54 * s,
                          color, radius=0.08 * s, thickness=w)
    elif name == "mirror":
        # Two opposing triangles around a dashed mirror line.
        for dash_top in (0.40, 0.14, -0.14, -0.40):
            draw_line(cx, cy + dash_top * s, cx, cy + (dash_top - 0.13) * s, color, w)
        _draw_polyline([
            (cx - 0.12 * s, cy + 0.30 * s),
            (cx - 0.38 * s, cy),
            (cx - 0.12 * s, cy - 0.30 * s),
        ], color, w)
        _draw_polyline([
            (cx + 0.12 * s, cy + 0.30 * s),
            (cx + 0.38 * s, cy),
            (cx + 0.12 * s, cy - 0.30 * s),
        ], color, w)
    elif name == "vertex_paint":
        pts = [
            (cx - 0.36 * s, cy - 0.28 * s),
            (cx + 0.34 * s, cy - 0.28 * s),
            (cx - 0.02 * s, cy + 0.36 * s),
        ]
        _draw_polyline(pts, color, w, closed=True)
        for px, py in pts:
            draw_circle(px, py, 0.085 * s, color, segments=14, fill=True)
    elif name == "weight_paint":
        # Stylized brush: diagonal handle and a broad wedge-shaped tip.
        draw_line(cx + 0.30 * s, cy + 0.30 * s, cx - 0.02 * s, cy - 0.02 * s, color, w)
        _draw_polyline([
            (cx - 0.36 * s, cy - 0.02 * s),
            (cx - 0.30 * s, cy - 0.38 * s),
            (cx + 0.02 * s, cy - 0.32 * s),
        ], color, w, closed=True)
    elif name == "texture_paint":
        draw_rect_outline(cx - 0.36 * s, cy - 0.36 * s, 0.72 * s, 0.72 * s,
                          color, radius=0.04 * s, thickness=w)
        draw_rect(cx - 0.28 * s, cy, 0.28 * s, 0.28 * s, color, radius=0.0)
        draw_rect(cx, cy - 0.28 * s, 0.28 * s, 0.28 * s, color, radius=0.0)
    elif name == "pose":
        draw_circle(cx - 0.28 * s, cy - 0.23 * s, 0.14 * s, color, segments=18, fill=False)
        draw_circle(cx + 0.28 * s, cy + 0.23 * s, 0.14 * s, color, segments=18, fill=False)
        draw_line(cx - 0.16 * s, cy - 0.12 * s, cx + 0.16 * s, cy + 0.12 * s, color, w)
    elif name == "refresh":
        draw_arc(cx, cy, 0.34 * s, 35.0, 310.0, color, w, segments=26)
        end_x = cx + math.cos(math.radians(35.0)) * 0.34 * s
        end_y = cy + math.sin(math.radians(35.0)) * 0.34 * s
        draw_line(end_x, end_y, end_x + 0.17 * s, end_y + 0.01 * s, color, w)
        draw_line(end_x, end_y, end_x - 0.02 * s, end_y - 0.17 * s, color, w)
    elif name == "overflow":
        draw_icon("more", cx, cy, s, color, w)
    elif name == "exit":
        draw_line(cx - 0.34 * s, cy, cx + 0.10 * s, cy, color, w)
        draw_line(cx - 0.10 * s, cy + 0.20 * s, cx - 0.32 * s, cy, color, w)
        draw_line(cx - 0.10 * s, cy - 0.20 * s, cx - 0.32 * s, cy, color, w)
        draw_line(cx + 0.08 * s, cy + 0.32 * s, cx + 0.34 * s, cy + 0.32 * s, color, w)
        draw_line(cx + 0.34 * s, cy + 0.32 * s, cx + 0.34 * s, cy - 0.32 * s, color, w)
        draw_line(cx + 0.34 * s, cy - 0.32 * s, cx + 0.08 * s, cy - 0.32 * s, color, w)
    elif name == "monitor":
        draw_rect_outline(cx - 0.40 * s, cy - 0.24 * s, 0.80 * s, 0.56 * s, color, radius=0.06 * s)
        draw_line(cx - 0.16 * s, cy - 0.38 * s, cx + 0.16 * s, cy - 0.38 * s, color, w)
        draw_line(cx, cy - 0.24 * s, cx, cy - 0.38 * s, color, w)
    elif name == "wire":
        # Square mesh with diagonals.
        draw_rect_outline(cx - 0.36 * s, cy - 0.36 * s, 0.72 * s, 0.72 * s, color, radius=0.0, thickness=w)
        draw_line(cx - 0.36 * s, cy - 0.36 * s, cx + 0.36 * s, cy + 0.36 * s, color, w)
        draw_line(cx - 0.36 * s, cy + 0.36 * s, cx + 0.36 * s, cy - 0.36 * s, color, w)
        draw_line(cx - 0.36 * s, cy, cx + 0.36 * s, cy, color, w)
    elif name == "layers":
        # Stacked diamonds.
        top = [(cx, cy + 0.42 * s), (cx + 0.38 * s, cy + 0.18 * s),
               (cx, cy - 0.06 * s), (cx - 0.38 * s, cy + 0.18 * s)]
        _draw_polyline(top, color, w, closed=True)
        for off in (-0.20, -0.36):
            _draw_polyline([
                (cx - 0.38 * s, cy + (0.18 + off) * s),
                (cx, cy + (-0.06 + off) * s),
                (cx + 0.38 * s, cy + (0.18 + off) * s),
            ], color, w)
    elif name == "warning":
        draw_circle(cx, cy, 0.40 * s, color, segments=28, fill=False)
        draw_line(cx, cy - 0.22 * s, cx, cy + 0.24 * s, color, w)
        draw_circle(cx, cy - 0.34 * s, 0.055 * s, color, segments=12, fill=True)
    else:
        draw_circle(cx, cy, 0.30 * s, color, segments=20, fill=False)
