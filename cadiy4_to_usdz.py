#!/usr/bin/env python3
"""Convert a Cadiy3D .cadiy4 scene into a USDZ asset for ARKit / AR Quick Look.

The .cadiy4 container is JSON:

  version              format revision
  thumbnail            data-URI PNG preview (ignored)
  camera               editor camera (ignored)
  objects[]            scene graph entries, keyed by "type"
                         lumber     axis-aligned board, extents = size (metres)
                         board      sheet material, extents = size (metres)
                         steelProfile rectangular section, extents = size (metres)
                         tube       hollow round pipe, bore along local +Z
                         polygon    indexed mesh, looked up via meshRef
                         dimension  annotation (not renderable)
                         comment    annotation (not renderable)
  layers[]             visibility groups
  polygonMeshTable[]   meshId -> vertices / faces, in CENTIMETRES, origin-centred
  cutList, snaps       fabrication metadata (ignored)

Object placement is translate * orient * scale, quaternions are (x, y, z, w)
and the coordinate system is right-handed Y-up in metres -- which is exactly
what USD/ARKit want, so no axis conversion is needed.

Usage:
    python3 cadiy4_to_usdz.py single-pipe-wagon.cadiy4
    python3 cadiy4_to_usdz.py scene.cadiy4 -o out.usdz --include-doll --keep-usda
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import zlib

# .cadiy4 stores polygonMeshTable geometry in centimetres, everything else in metres.
MESH_UNITS_TO_METRES = 0.01

# Layers holding reference-only content that is unhelpful once you are standing
# in real space with the model.
DEFAULT_SKIP_LAYER_NAMES = {"人型"}

# Object types that carry no renderable surface.
ANNOTATION_TYPES = {"dimension", "comment"}

TUBE_SIDES = 24  # radial segments per pipe; 24 reads as smooth at AR scale

# textureId 1 means "wood" on lumber. The file stores no image and no UVs, so the
# grain is generated; this is the real-world size one texture tile covers.
WOOD_TEXTURE_ID = 1
WOOD_TILE_METRES = 0.15

BOARD_CUT_CORNERS = [(1, -1), (1, 1), (-1, 1), (-1, -1)]
LUMBER_CUT_CORNERS = [(-1, 1), (-1, -1), (1, -1), (1, 1)]


# --------------------------------------------------------------------------- #
# small math helpers
# --------------------------------------------------------------------------- #

def quat_to_matrix(x, y, z, w):
    """Return the 3x3 rotation matrix for quaternion (x, y, z, w), v' = R @ v."""
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    x, y, z, w = x / n, y / n, z / n, w / n
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return [
        [1 - 2 * (yy + zz), 2 * (xy - wz), 2 * (xz + wy)],
        [2 * (xy + wz), 1 - 2 * (xx + zz), 2 * (yz - wx)],
        [2 * (xz - wy), 2 * (yz + wx), 1 - 2 * (xx + yy)],
    ]


def normalize_quat(q):
    x, y, z, w = q.get("x", 0.0), q.get("y", 0.0), q.get("z", 0.0), q.get("w", 1.0)
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return (w / n, x / n, y / n, z / n)  # USD writes quats real-first


def transform_points(points, translate, quat_xyzw, scale):
    """Bake translate * orient * scale into a sequence of points."""
    rotation = quat_to_matrix(*quat_xyzw)
    tx, ty, tz = translate
    sx, sy, sz = scale
    transformed = []
    for px, py, pz in points:
        px, py, pz = px * sx, py * sy, pz * sz
        transformed.append((
            rotation[0][0] * px + rotation[0][1] * py + rotation[0][2] * pz + tx,
            rotation[1][0] * px + rotation[1][1] * py + rotation[1][2] * pz + ty,
            rotation[2][0] * px + rotation[2][1] * py + rotation[2][2] * pz + tz,
        ))
    return transformed


def transform_normals(normals, quat_xyzw, scale):
    """Bake orient * inverse-transpose(scale) into face-varying normals."""
    rotation = quat_to_matrix(*quat_xyzw)
    sx, sy, sz = scale
    inverse_scale = tuple(1.0 / v if abs(v) > 1e-12 else 0.0 for v in (sx, sy, sz))
    transformed = []
    for nx, ny, nz in normals:
        nx, ny, nz = nx * inverse_scale[0], ny * inverse_scale[1], nz * inverse_scale[2]
        rx = rotation[0][0] * nx + rotation[0][1] * ny + rotation[0][2] * nz
        ry = rotation[1][0] * nx + rotation[1][1] * ny + rotation[1][2] * nz
        rz = rotation[2][0] * nx + rotation[2][1] * ny + rotation[2][2] * nz
        length = math.sqrt(rx * rx + ry * ry + rz * rz)
        transformed.append((rx / length, ry / length, rz / length)
                           if length > 1e-12 else (0.0, 1.0, 0.0))
    return transformed


def vec3(d):
    return (float(d.get("x", 0.0)), float(d.get("y", 0.0)), float(d.get("z", 0.0)))


def usd_name(raw, fallback):
    """Sanitise an arbitrary label into a valid USD prim name (ASCII identifier)."""
    name = re.sub(r"[^0-9A-Za-z_]", "_", raw or "")
    name = re.sub(r"_+", "_", name).strip("_")
    if not name or not (name[0].isalpha() or name[0] == "_"):
        name = f"{fallback}_{name}" if name else fallback
    return name


def fmt(v):
    """Compact float formatting; keeps the .usda readable and small."""
    if v == 0:
        return "0"
    s = f"{v:.6g}"
    return s


# --------------------------------------------------------------------------- #
# geometry generators
# --------------------------------------------------------------------------- #

def make_box(sx, sy, sz, uv_scale=None, uv_offset=(0.0, 0.0)):
    """Axis-aligned box centred on the origin.

    Returns (points, counts, indices, st). `st` is a faceVarying UV set laid out
    in metres so a tiling texture keeps a constant real-world grain size no
    matter how long the board is; it is None when uv_scale is None.
    `uv_offset` shifts the UVs so neighbouring boards do not share a pattern.
    """
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    pts = [
        (-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz),  # -Z
        (-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz),      # +Z
    ]
    # counter-clockwise when viewed from outside (USD/ARKit default orientation)
    faces = [
        (0, 3, 2, 1),  # -Z
        (4, 5, 6, 7),  # +Z
        (0, 1, 5, 4),  # -Y
        (3, 7, 6, 2),  # +Y
        (1, 2, 6, 5),  # +X
        (0, 4, 7, 3),  # -X
    ]
    counts = [4] * 6
    indices = [i for f in faces for i in f]

    st = None
    if uv_scale:
        # Sawn lumber has its grain along the longest axis, so V runs down that
        # axis and U across it. Each face projects along its own normal, which
        # keeps the grain continuous around the board and gives the two end-grain
        # faces the cross-section axes instead.
        long_axis = max(range(3), key=lambda i: (sx, sy, sz)[i])
        normal_axis = [2, 2, 1, 1, 0, 0]  # per face, matching `faces` above
        st = []
        for face, n_axis in zip(faces, normal_axis):
            tangents = [i for i in range(3) if i != n_axis]
            v_axis = long_axis if long_axis in tangents else tangents[1]
            u_axis = next(i for i in tangents if i != v_axis)
            for vi in face:
                p = pts[vi]
                st.append((p[u_axis] / uv_scale + uv_offset[0],
                           p[v_axis] / uv_scale + uv_offset[1]))
    return pts, counts, indices, st


def _clip_profile_corner(polygon, half_a, half_b, sign_a, sign_b,
                         dist_a, dist_b):
    """Clip one corner from a convex 2D profile."""
    dist_a = min(max(float(dist_a), 0.0), 2.0 * half_a)
    dist_b = min(max(float(dist_b), 0.0), 2.0 * half_b)
    if dist_a < 1e-9 or dist_b < 1e-9:
        return polygon

    def value(point):
        a, b = point
        from_a = half_a - sign_a * a
        from_b = half_b - sign_b * b
        return from_a / dist_a + from_b / dist_b - 1.0

    clipped = []
    previous = polygon[-1]
    previous_value = value(previous)
    previous_inside = previous_value >= -1e-9
    for current in polygon:
        current_value = value(current)
        current_inside = current_value >= -1e-9
        if current_inside != previous_inside:
            denominator = previous_value - current_value
            t = previous_value / denominator if abs(denominator) > 1e-12 else 0.0
            clipped.append((
                previous[0] + (current[0] - previous[0]) * t,
                previous[1] + (current[1] - previous[1]) * t,
            ))
        if current_inside:
            clipped.append(current)
        previous = current
        previous_value = current_value
        previous_inside = current_inside
    cleaned = []
    for point in clipped:
        if not cleaned or math.dist(point, cleaned[-1]) > 1e-9:
            cleaned.append(point)
    if len(cleaned) > 1 and math.dist(cleaned[0], cleaned[-1]) <= 1e-9:
        cleaned.pop()

    changed = True
    while changed and len(cleaned) > 3:
        changed = False
        for index in range(len(cleaned)):
            previous = cleaned[index - 1]
            current = cleaned[index]
            following = cleaned[(index + 1) % len(cleaned)]
            cross = ((current[0] - previous[0]) * (following[1] - current[1])
                     - (current[1] - previous[1]) * (following[0] - current[0]))
            if abs(cross) <= 1e-10:
                cleaned.pop(index)
                changed = True
                break
    return cleaned


def _face_normal(points, face):
    p0, p1, p2 = (points[face[i]] for i in range(3))
    ax, ay, az = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    bx, by, bz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
    return (ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx)


def make_cut_box(sx, sy, sz, edge_cuts, uv_scale=None, uv_offset=(0.0, 0.0),
                 corner_signs=BOARD_CUT_CORNERS):
    """Box with Cadiy edge cuts applied to an extruded convex profile.

    Edges 0-3 cut the Y-Z end profile and edges 4-7 cut the X-Z board
    profile. Cadiy stores the two distances along the faces adjacent to that
    edge; clipping the corresponding profile preserves triangular and mitred
    parts without changing their object transform.
    """
    active = [cut for cut in edge_cuts or [] if cut.get("mode") == "cut"]
    families = {0 if cut.get("edgeIndex", -1) < 4 else 1 for cut in active}
    if not active or len(families) != 1 or any(c.get("edgeIndex", -1) > 7 for c in active):
        return make_box(sx, sy, sz, uv_scale=uv_scale, uv_offset=uv_offset)

    family = next(iter(families))
    if family == 0:
        extrusion_axis, profile_axes = 0, (1, 2)
        half_extrusion, half_a, half_b = sx / 2.0, sy / 2.0, sz / 2.0
    else:
        extrusion_axis, profile_axes = 1, (0, 2)
        half_extrusion, half_a, half_b = sy / 2.0, sx / 2.0, sz / 2.0

    polygon = [(-half_a, -half_b), (half_a, -half_b),
               (half_a, half_b), (-half_a, half_b)]
    family_offset = 0 if family == 0 else 4
    for cut in active:
        corner = cut["edgeIndex"] - family_offset
        sign_a, sign_b = corner_signs[corner]
        polygon = _clip_profile_corner(
            polygon, half_a, half_b, sign_a, sign_b,
            cut.get("faceADist", 0.0), cut.get("faceBDist", 0.0))

    if len(polygon) < 3:
        return make_box(sx, sy, sz, uv_scale=uv_scale, uv_offset=uv_offset)

    def point(extrusion, a, b):
        coordinates = [0.0, 0.0, 0.0]
        coordinates[extrusion_axis] = extrusion
        coordinates[profile_axes[0]] = a
        coordinates[profile_axes[1]] = b
        return tuple(coordinates)

    count = len(polygon)
    points = [point(-half_extrusion, a, b) for a, b in polygon]
    points += [point(half_extrusion, a, b) for a, b in polygon]
    faces = [list(range(count)), list(range(count, count * 2))]
    desired = []
    negative = [0.0, 0.0, 0.0]
    positive = [0.0, 0.0, 0.0]
    negative[extrusion_axis], positive[extrusion_axis] = -1.0, 1.0
    desired.extend([tuple(negative), tuple(positive)])

    for index in range(count):
        following = (index + 1) % count
        faces.append([index, following, count + following, count + index])
        da = polygon[following][0] - polygon[index][0]
        db = polygon[following][1] - polygon[index][1]
        outward = [0.0, 0.0, 0.0]
        outward[profile_axes[0]] = db
        outward[profile_axes[1]] = -da
        desired.append(tuple(outward))

    for index, face in enumerate(faces):
        normal = _face_normal(points, face)
        if sum(normal[i] * desired[index][i] for i in range(3)) < 0:
            face.reverse()

    counts = [len(face) for face in faces]
    indices = [vertex for face in faces for vertex in face]
    st = None
    if uv_scale:
        dimensions = (sx, sy, sz)
        longest_axis = max(range(3), key=lambda axis: dimensions[axis])
        st = []
        for face in faces:
            normal = _face_normal(points, face)
            normal_axis = max(range(3), key=lambda axis: abs(normal[axis]))
            tangent_axes = [axis for axis in range(3) if axis != normal_axis]
            v_axis = longest_axis if longest_axis in tangent_axes else tangent_axes[1]
            u_axis = next(axis for axis in tangent_axes if axis != v_axis)
            for vertex in face:
                p = points[vertex]
                st.append((p[u_axis] / uv_scale + uv_offset[0],
                           p[v_axis] / uv_scale + uv_offset[1]))
    return points, counts, indices, st


def make_tube(outer_d_x, outer_d_y, length, thickness, sides=TUBE_SIDES):
    """Hollow pipe along local +/-Z, centred on the origin.

    Cadiy stores the pipe's outside diameter in size.x/size.y and its wall in
    `thickness`; the bore is modelled so cut ends look correct in AR.
    """
    ro_x, ro_y = outer_d_x / 2.0, outer_d_y / 2.0
    ri_x = max(ro_x - thickness, 0.0)
    ri_y = max(ro_y - thickness, 0.0)
    hollow = ri_x > 1e-6 and ri_y > 1e-6
    hz = length / 2.0

    ring = [(math.cos(2 * math.pi * i / sides), math.sin(2 * math.pi * i / sides))
            for i in range(sides)]

    pts = []
    def add_ring(rx, ry, z):
        base = len(pts)
        pts.extend((c * rx, s * ry, z) for c, s in ring)
        return base

    o_lo = add_ring(ro_x, ro_y, -hz)
    o_hi = add_ring(ro_x, ro_y, hz)
    if hollow:
        i_lo = add_ring(ri_x, ri_y, -hz)
        i_hi = add_ring(ri_x, ri_y, hz)

    counts, indices = [], []
    def quad(a, b, c, d):
        counts.append(4)
        indices.extend((a, b, c, d))

    for i in range(sides):
        j = (i + 1) % sides
        quad(o_lo + i, o_lo + j, o_hi + j, o_hi + i)          # outer wall
        if hollow:
            quad(i_lo + j, i_lo + i, i_hi + i, i_hi + j)      # bore, flipped
            quad(o_hi + i, o_hi + j, i_hi + j, i_hi + i)      # +Z annulus
            quad(o_lo + j, o_lo + i, i_lo + i, i_lo + j)      # -Z annulus

    if not hollow:  # solid rod: cap with fans
        c_hi = len(pts); pts.append((0.0, 0.0, hz))
        c_lo = len(pts); pts.append((0.0, 0.0, -hz))
        for i in range(sides):
            j = (i + 1) % sides
            counts.append(3); indices.extend((o_hi + i, o_hi + j, c_hi))
            counts.append(3); indices.extend((o_lo + j, o_lo + i, c_lo))

    return pts, counts, indices, None


def _tiling_value_noise(seed, freq_x, freq_y, size):
    """A seamless value-noise lattice sampler on a freq_x by freq_y grid.

    Returns f(x, y) taking pixel coordinates. The lattice wraps, so every
    frequency used here divides the tile evenly and the texture stays seamless.
    Deterministic from `seed` -- no dependency on global RNG state.
    """
    rnd = random.Random(seed)
    grid = [[rnd.random() for _ in range(freq_x)] for _ in range(freq_y)]

    def smooth(t):
        return t * t * (3.0 - 2.0 * t)  # cubic ease, cheap alternative to Perlin

    def sample(x, y):
        fx = x / size * freq_x
        fy = y / size * freq_y
        x0, y0 = int(fx) % freq_x, int(fy) % freq_y
        x1, y1 = (x0 + 1) % freq_x, (y0 + 1) % freq_y
        tx, ty = smooth(fx - int(fx)), smooth(fy - int(fy))
        top = grid[y0][x0] * (1 - tx) + grid[y0][x1] * tx
        bot = grid[y1][x0] * (1 - tx) + grid[y1][x1] * tx
        return top * (1 - ty) + bot * ty

    return sample


def make_wood_texture(path, size=512, tile_metres=WOOD_TILE_METRES, seed=7):
    """Render a seamless procedural wood-grain tile (V = along the board).

    .cadiy4 records only `textureId` (1 = wood on lumber); it carries no image
    data and no UVs, so the grain is synthesised here rather than extracted.
    Requires Pillow -- callers fall back to flat colour when it is unavailable.

    Built from four layers, because rings alone read as corrugated metal:
      1. growth rings   - irregular ring *spacing*, via a warped ring coordinate
      2. grain wander   - low-frequency noise bending the rings along the board
      3. vessel lines   - fine lengthwise streaks (the fibre/pore texture)
      4. knots          - a couple of dark whorls that rings bend around
    """
    from PIL import Image  # imported lazily so the tool still runs without Pillow

    # Ring spacing must be irregular: evenly spaced lines are what makes
    # sine-only wood look synthetic. This noise field perturbs the ring
    # coordinate itself, so ring *widths* vary across the board.
    spacing = _tiling_value_noise(seed, 4, 2, size)
    wander = _tiling_value_noise(seed + 1, 3, 5, size)
    fibre = _tiling_value_noise(seed + 2, 96, 6, size)
    blotch = _tiling_value_noise(seed + 3, 6, 8, size)

    # Knots, as (u, v, radius) in tile space; rings deflect around them. Kept
    # small and sparse -- at 0.15 m per tile a big knot repeats visibly.
    knots = [(0.28, 0.16, 0.032), (0.74, 0.63, 0.022)]

    # Pale earlywood -> tan latewood -> dark knot, sampled by ring darkness.
    pale = (234, 214, 176)
    dark = (188, 156, 112)
    knot_col = (110, 82, 54)

    rings = 7.0  # mean rings per tile width
    img = Image.new("RGB", (size, size))
    px = img.load()

    for y in range(size):
        for x in range(size):
            u, v = x / size, y / size

            # Rings bow outward around each knot, and darken sharply inside it.
            warp, knot_t = 0.0, 0.0
            for kx, ky, kr in knots:
                du = (u - kx + 0.5) % 1.0 - 0.5   # wrap: keep knots seamless
                dv = (v - ky + 0.5) % 1.0 - 0.5
                d = math.hypot(du, dv * 0.55)      # knots elongate along grain
                # Deflection scales with du/kr so it vanishes smoothly at the
                # centre; a hard sign flip here would draw a seam through the knot.
                warp += 0.16 * (du / kr) * math.exp(-1.5 * (d / kr) ** 2)
                if d < kr:
                    knot_t = max(knot_t, 1.0 - (d / kr) ** 1.5)

            # Ring coordinate: base position + irregular spacing + slow wander.
            r = (u + warp
                 + 0.16 * (spacing(x, y) - 0.5)
                 + 0.05 * (wander(x, y) - 0.5))
            ring = 0.5 - 0.5 * math.cos(2 * math.pi * rings * r)
            # Sharpen into narrow latewood lines against wide pale earlywood.
            t = ring ** 3.2
            # Fibre streaks and broad blotching keep flat areas from going dead.
            t = min(1.0, max(0.0, t
                             + 0.16 * (fibre(x, y) - 0.5)
                             + 0.10 * (blotch(x, y) - 0.5)))

            c = [pale[i] + (dark[i] - pale[i]) * t for i in range(3)]
            if knot_t > 0.0:
                k = knot_t ** 0.7
                c = [c[i] + (knot_col[i] - c[i]) * k for i in range(3)]
            px[x, y] = (int(c[0]), int(c[1]), int(c[2]))

    img.save(path)
    return tile_metres


def convert_table_mesh(entry):
    """Convert one polygonMeshTable entry to metres.

    Returns (points, faceVertexCounts, faceVertexIndices, faceVarying normals or None).
    Faces are triangles or quads; `vertexNormals` is present per face on most
    meshes but not all, so normals are emitted only when every face has them.
    """
    s = MESH_UNITS_TO_METRES
    pts = [(v["x"] * s, v["y"] * s, v["z"] * s) for v in entry["vertices"]]

    counts, indices, normals = [], [], []
    has_normals = True
    for face in entry["faces"]:
        idx = face["indices"]
        if len(idx) < 3:
            continue
        counts.append(len(idx))
        indices.extend(idx)
        vns = face.get("vertexNormals")
        if vns and len(vns) == len(idx):
            normals.extend((n["x"], n["y"], n["z"]) for n in vns)
        else:
            has_normals = False

    return pts, counts, indices, (normals if has_normals and normals else None)


# --------------------------------------------------------------------------- #
# materials
# --------------------------------------------------------------------------- #

def material_params(obj):
    """Map a Cadiy object to (roughness, metallic) for UsdPreviewSurface."""
    t = obj.get("type")
    if t == "tube":
        # galvanised / plated steel scaffolding pipe
        return (0.30, 0.85) if obj.get("subType") == "plated" else (0.45, 0.75)
    if t in ("lumber", "board"):
        return (0.75, 0.0)
    if t == "steelProfile":
        return (0.35, 0.80)
    return (0.50, 0.10)


# --------------------------------------------------------------------------- #
# USD emission
# --------------------------------------------------------------------------- #

class UsdWriter:
    def __init__(self):
        self.lines = []
        self.materials = {}   # (r,g,b,rough,metal) -> prim name
        self.protos = {}      # (meshRef, colorkey) -> prim path
        self.bounds_min = [float("inf")] * 3
        self.bounds_max = [float("-inf")] * 3

    # ---- bounds bookkeeping (used to sit the model on the AR floor) -------- #
    def account(self, points, translate, quat_xyzw, scale):
        R = quat_to_matrix(*quat_xyzw)
        tx, ty, tz = translate
        sx, sy, sz = scale
        for px, py, pz in points:
            ax, ay, az = px * sx, py * sy, pz * sz
            wx = R[0][0] * ax + R[0][1] * ay + R[0][2] * az + tx
            wy = R[1][0] * ax + R[1][1] * ay + R[1][2] * az + ty
            wz = R[2][0] * ax + R[2][1] * ay + R[2][2] * az + tz
            for i, v in enumerate((wx, wy, wz)):
                if v < self.bounds_min[i]:
                    self.bounds_min[i] = v
                if v > self.bounds_max[i]:
                    self.bounds_max[i] = v

    # ---- material -------------------------------------------------------- #
    def material(self, color, rough, metal, texture=None):
        key = (round(color[0], 4), round(color[1], 4), round(color[2], 4),
               round(rough, 3), round(metal, 3), texture)
        if key in self.materials:
            return self.materials[key]
        name = f"mat_{len(self.materials):02d}"
        self.materials[key] = name
        r, g, b = color

        if texture:
            # Texture path: a reader feeds diffuseColor, with the object's own
            # colour folded in as a tint via inputs:scale so Cadiy's per-object
            # colour still shows through the shared grain image.
            diffuse = f"color3f inputs:diffuseColor.connect = </Root/Materials/{name}/albedo.outputs:rgb>"
            extra = f"""
        def Shader "uvReader"
        {{
            uniform token info:id = "UsdPrimvarReader_float2"
            string inputs:varname = "st"
            float2 outputs:result
        }}

        def Shader "albedo"
        {{
            uniform token info:id = "UsdUVTexture"
            asset inputs:file = @{texture}@
            float2 inputs:st.connect = </Root/Materials/{name}/uvReader.outputs:result>
            token inputs:wrapS = "repeat"
            token inputs:wrapT = "repeat"
            float4 inputs:scale = ({fmt(r)}, {fmt(g)}, {fmt(b)}, 1)
            float3 outputs:rgb
        }}
"""
        else:
            diffuse = f"color3f inputs:diffuseColor = ({fmt(r)}, {fmt(g)}, {fmt(b)})"
            extra = ""

        self.lines.append(f"""    def Material "{name}"
    {{
        token outputs:surface.connect = </Root/Materials/{name}/surface.outputs:surface>

        def Shader "surface"
        {{
            uniform token info:id = "UsdPreviewSurface"
            {diffuse}
            float inputs:metallic = {fmt(metal)}
            float inputs:roughness = {fmt(rough)}
            token outputs:surface
        }}
{extra}    }}""")
        return name

    # ---- mesh body ------------------------------------------------------- #
    @staticmethod
    def mesh_header(name, indent, material=None):
        """`def Mesh` line plus the MaterialBindingAPI schema usdchecker --arkit
        requires whenever a prim carries a material:binding."""
        pad = " " * indent
        if not material:
            return [f'{pad}def Mesh "{name}"']
        return [
            f'{pad}def Mesh "{name}" (',
            f'{pad}    prepend apiSchemas = ["MaterialBindingAPI"]',
            f"{pad})",
        ]

    @staticmethod
    def mesh_body(points, counts, indices, normals, indent, material=None,
                  double_sided=False, st=None):
        pad = " " * indent
        pts = ", ".join(f"({fmt(p[0])}, {fmt(p[1])}, {fmt(p[2])})" for p in points)
        out = [
            f"{pad}uniform bool doubleSided = {'1' if double_sided else '0'}",
            f"{pad}int[] faceVertexCounts = [{', '.join(str(c) for c in counts)}]",
            f"{pad}int[] faceVertexIndices = [{', '.join(str(i) for i in indices)}]",
            f"{pad}point3f[] points = [{pts}]",
            f"{pad}uniform token subdivisionScheme = \"none\"",
        ]
        if normals:
            ns = ", ".join(f"({fmt(n[0])}, {fmt(n[1])}, {fmt(n[2])})" for n in normals)
            out.append(f"{pad}normal3f[] primvars:normals = [{ns}] (")
            out.append(f"{pad}    interpolation = \"faceVarying\"")
            out.append(f"{pad})")
        if st:
            uvs = ", ".join(f"({fmt(t[0])}, {fmt(t[1])})" for t in st)
            out.append(f"{pad}texCoord2f[] primvars:st = [{uvs}] (")
            out.append(f"{pad}    interpolation = \"faceVarying\"")
            out.append(f"{pad})")
        if material:
            out.append(f"{pad}rel material:binding = </Root/Materials/{material}>")
        return out


def build_usda(doc, skip_layer_names, recenter, wood_texture=None,
               merge_by_material=False):
    layers = {l["id"]: l for l in doc.get("layers", [])}
    mesh_table = {m["meshId"]: m for m in doc.get("polygonMeshTable", [])}

    skipped = {"annotation": 0, "layer": 0, "hidden": 0, "missing_mesh": 0}

    def wanted(obj):
        if obj.get("type") in ANNOTATION_TYPES:
            skipped["annotation"] += 1
            return False
        if not obj.get("visible", True):
            skipped["hidden"] += 1
            return False
        layer = layers.get(obj.get("layerId"))
        if layer is not None:
            if not layer.get("visible", True) or layer.get("name") in skip_layer_names:
                skipped["layer"] += 1
                return False
        return True

    objects = [o for o in doc.get("objects", []) if wanted(o)]

    w = UsdWriter()
    body_lines = []    # /Root/Geometry contents
    used_names = {}
    merge_groups = {}
    output_meshes = 0

    def unique(base):
        n = used_names.get(base, 0)
        used_names[base] = n + 1
        return base if n == 0 else f"{base}_{n}"

    def add_mesh(prim, points, counts, indices, normals, st, material,
                 translate, quat_xyzw, scale, merge_safe=True):
        nonlocal output_meshes
        w.account(points, translate, quat_xyzw, scale)

        if merge_by_material and merge_safe:
            key = (material, normals is not None, st is not None)
            group = merge_groups.setdefault(key, {
                "points": [], "counts": [], "indices": [],
                "normals": [] if normals is not None else None,
                "st": [] if st is not None else None,
            })
            index_offset = len(group["points"])
            group["points"].extend(transform_points(
                points, translate, quat_xyzw, scale))
            group["counts"].extend(counts)
            group["indices"].extend(index + index_offset for index in indices)
            if normals is not None:
                group["normals"].extend(transform_normals(normals, quat_xyzw, scale))
            if st is not None:
                group["st"].extend(st)
            return

        qw, qx, qy, qz = normalize_quat({
            "x": quat_xyzw[0], "y": quat_xyzw[1],
            "z": quat_xyzw[2], "w": quat_xyzw[3],
        })
        body_lines.extend(UsdWriter.mesh_header(prim, 8, material))
        body_lines.append("        {")
        body_lines.extend(UsdWriter.mesh_body(
            points, counts, indices, normals, 12, material, st=st))
        body_lines.append(
            f"            float3 xformOp:translate = ({fmt(translate[0])}, "
            f"{fmt(translate[1])}, {fmt(translate[2])})")
        body_lines.append(
            f"            quatf xformOp:orient = ({fmt(qw)}, {fmt(qx)}, "
            f"{fmt(qy)}, {fmt(qz)})")
        order = ["xformOp:translate", "xformOp:orient"]
        if scale != (1.0, 1.0, 1.0):
            body_lines.append(
                f"            float3 xformOp:scale = ({fmt(scale[0])}, "
                f"{fmt(scale[1])}, {fmt(scale[2])})")
            order.append("xformOp:scale")
        body_lines.append(
            '            uniform token[] xformOpOrder = ['
            + ", ".join(f'"{op}"' for op in order) + "]")
        body_lines.append("        }")
        output_meshes += 1

    for obj in objects:
        otype = obj.get("type")
        size = vec3(obj.get("size", {}))
        pos = vec3(obj.get("position", {}))
        q = obj.get("quaternion", {})
        quat_xyzw = (q.get("x", 0.0), q.get("y", 0.0), q.get("z", 0.0), q.get("w", 1.0))
        col = obj.get("color", {})
        color = (float(col.get("r", 0.8)), float(col.get("g", 0.8)), float(col.get("b", 0.8)))
        rough, metal = material_params(obj)
        textured = bool(wood_texture) and obj.get("textureId") == WOOD_TEXTURE_ID
        # The grain image is already pine-coloured, so tinting it by Cadiy's own
        # pale lumber colour would darken it twice; use white for textured prims.
        mat = w.material((1.0, 1.0, 1.0) if textured else color, rough, metal,
                         texture=wood_texture if textured else None)
        prim = unique(usd_name(obj.get("name"), f"{otype}_{obj.get('displayId', 0)}"))

        if otype == "polygon":
            ref = obj.get("meshRef")
            entry = mesh_table.get(ref)
            if entry is None:
                skipped["missing_mesh"] += 1
                continue
            # Geometry is written out in full per object rather than shared through
            # `instanceable` references: SceneKit's USDZ importer (what AR Quick
            # Look and RealityKit read) resolves neither `class` nor `def`
            # prototypes -- the instances arrive with no geometry attached, so an
            # instanced file previews as a partly invisible model. The scenes here
            # are a few tens of thousands of faces, so the duplication is cheap.
            if ref not in w.protos:
                w.protos[ref] = convert_table_mesh(entry)
            pts, counts, indices, normals = w.protos[ref]

            # Honour size overrides: stretch the source mesh to the object extents.
            ext = [max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3)]
            scale = tuple(size[i] / ext[i] if ext[i] > 1e-9 and size[i] > 0 else 1.0
                          for i in range(3))
            add_mesh(prim, pts, counts, indices, normals, None, mat,
                     pos, quat_xyzw, scale, merge_safe=False)
            continue

        if otype in ("lumber", "board", "steelProfile"):
            # Offset each board's UVs so the knots and rings do not line up
            # across a deck. Derived from the object's own position, so it stays
            # stable across runs instead of shuffling on every conversion.
            uv_off = (0.0, 0.0)
            if textured and otype != "steelProfile":
                h = zlib.crc32(f"{pos[0]:.4f},{pos[1]:.4f},{pos[2]:.4f}".encode())
                uv_off = ((h & 0xFFFF) / 0xFFFF, ((h >> 16) & 0xFFFF) / 0xFFFF)
            box = make_cut_box if obj.get("edgeCuts") else make_box
            kwargs = {
                "uv_scale": WOOD_TILE_METRES if textured and otype != "steelProfile" else None,
                "uv_offset": uv_off,
            }
            if box is make_cut_box:
                corners = (BOARD_CUT_CORNERS if otype == "board"
                           else LUMBER_CUT_CORNERS)
                pts, counts, indices, st = box(
                    *size, obj.get("edgeCuts"), corner_signs=corners, **kwargs)
            else:
                pts, counts, indices, st = box(*size, **kwargs)
        elif otype == "tube":
            pts, counts, indices, st = make_tube(size[0], size[1], size[2],
                                                 float(obj.get("thickness", 0.0024)))
        else:
            continue

        add_mesh(prim, pts, counts, indices, None, st, mat,
                 pos, quat_xyzw, (1.0, 1.0, 1.0),
                 merge_safe=not bool(obj.get("edgeCuts")))

    if merge_by_material:
        for index, ((material, _, _), group) in enumerate(merge_groups.items()):
            prim = f"Merged_{material}_{index:02d}"
            body_lines.extend(UsdWriter.mesh_header(prim, 8, material))
            body_lines.append("        {")
            body_lines.extend(UsdWriter.mesh_body(
                group["points"], group["counts"], group["indices"],
                group["normals"], 12, material, st=group["st"]))
            body_lines.append("        }")
        output_meshes += len(merge_groups)

    if not body_lines:
        raise SystemExit("no renderable geometry found in this .cadiy4 file")

    # Drop the model's origin at the centre of its footprint, on the ground plane,
    # so AR Quick Look places it standing on the detected floor.
    if recenter and all(math.isfinite(v) for v in w.bounds_min):
        off = (-(w.bounds_min[0] + w.bounds_max[0]) / 2.0,
               -w.bounds_min[1],
               -(w.bounds_min[2] + w.bounds_max[2]) / 2.0)
    else:
        off = (0.0, 0.0, 0.0)

    head = [
        "#usda 1.0",
        "(",
        '    defaultPrim = "Root"',
        "    metersPerUnit = 1",
        '    upAxis = "Y"',
        ")",
        "",
        'def Xform "Root" (',
        '    kind = "component"',
        ")",
        "{",
        f"    float3 xformOp:translate = ({fmt(off[0])}, {fmt(off[1])}, {fmt(off[2])})",
        '    uniform token[] xformOpOrder = ["xformOp:translate"]',
        "",
        '    def Scope "Materials"',
        "    {",
    ]
    out = head + w.lines + ["    }", ""]
    out += ['    def Scope "Geometry"', "    {"] + body_lines + ["    }", "}", ""]

    stats = {
        "objects": len(objects),
        "meshes": len(w.protos),
        "output_meshes": output_meshes,
        "materials": len(w.materials),
        "skipped": skipped,
        "size": tuple(w.bounds_max[i] - w.bounds_min[i] for i in range(3)),
    }
    return "\n".join(out), stats


# --------------------------------------------------------------------------- #
# packaging
# --------------------------------------------------------------------------- #

def require(tool):
    path = shutil.which(tool)
    if not path:
        raise SystemExit(
            f"'{tool}' not found. It ships with macOS (/usr/bin/{tool}); "
            "otherwise install OpenUSD and put its bin/ on PATH."
        )
    return path


def package_usdz(usda_text, out_usdz, keep_usda=False, textures=None):
    """usda -> crate-encoded usdc -> usdz (uncompressed, aligned) via system tools.

    `textures` maps the relative asset path referenced from the .usda to a
    callable that writes that image to a given path; usdzip resolves the
    reference and embeds the file in the archive.
    """
    usdcat, usdzip = require("usdcat"), require("usdzip")
    out_usdz = os.path.abspath(out_usdz)
    stem = os.path.splitext(os.path.basename(out_usdz))[0]
    textures = textures or {}

    if keep_usda:
        side = os.path.join(os.path.dirname(out_usdz), stem + ".usda")
        with open(side, "w", encoding="utf-8") as f:
            f.write(usda_text)
        for rel, write in textures.items():
            write(os.path.join(os.path.dirname(side), rel))
        print(f"  wrote {side}")

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, stem + ".usda")
        crate = os.path.join(tmp, stem + ".usdc")
        with open(src, "w", encoding="utf-8") as f:
            f.write(usda_text)
        for rel, write in textures.items():
            write(os.path.join(tmp, rel))
        subprocess.run([usdcat, "-o", crate, src], check=True)
        if os.path.exists(out_usdz):
            os.remove(out_usdz)
        # -a arkitAsset applies the ARKit layout constraints usdzip knows about.
        r = subprocess.run([usdzip, "-a", crate, out_usdz],
                           capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(out_usdz):
            r = subprocess.run([usdzip, out_usdz, crate],
                               capture_output=True, text=True)
            if r.returncode != 0:
                sys.stderr.write(r.stdout + r.stderr)
                raise SystemExit("usdzip failed")
    return out_usdz


def main():
    ap = argparse.ArgumentParser(description="Convert Cadiy3D .cadiy4 to USDZ for ARKit.")
    ap.add_argument("input", help="path to a .cadiy4 file")
    ap.add_argument("-o", "--output", help="output .usdz (default: alongside input)")
    ap.add_argument("--include-doll", action="store_true",
                    help=f"keep the scale-reference mannequin layer "
                         f"({'/'.join(sorted(DEFAULT_SKIP_LAYER_NAMES))})")
    ap.add_argument("--skip-layer", action="append", metavar="NAME", default=[],
                    help="drop an additional layer by name (repeatable)")
    ap.add_argument("--list-layers", action="store_true",
                    help="print the layers and object types in the file, then exit")
    ap.add_argument("--no-recenter", action="store_true",
                    help="keep the original origin instead of footprint-centre-on-floor")
    ap.add_argument("--no-texture", action="store_true",
                    help="use flat colours instead of generated wood grain on "
                         "lumber (textureId 1); the .cadiy4 file ships no images")
    ap.add_argument("--merge-by-material", action="store_true",
                    help="bake object transforms and merge meshes that share "
                         "material and vertex-attribute layout")
    ap.add_argument("--keep-usda", action="store_true",
                    help="also write a human-readable .usda next to the .usdz")
    ap.add_argument("--check", action="store_true",
                    help="run usdchecker --arkit on the result")
    args = ap.parse_args()

    with open(args.input, encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("version") != 1:
        print(f"note: unexpected .cadiy4 version {doc.get('version')!r}; "
              "continuing on the v1 layout", file=sys.stderr)

    if args.list_layers:
        counts = {}
        for o in doc.get("objects", []):
            key = (o.get("layerId"), o.get("type"))
            counts[key] = counts.get(key, 0) + 1
        print(f"{'layer':<24} {'id':>3}  {'vis':<5} objects")
        for layer in doc.get("layers", []):
            types = {t: n for (lid, t), n in counts.items() if lid == layer["id"]}
            desc = ", ".join(f"{t}={n}" for t, n in sorted(types.items())) or "-"
            print(f"{layer['name']:<24} {layer['id']:>3}  "
                  f"{str(bool(layer.get('visible', True))):<5} {desc}")
        return

    skip = set(args.skip_layer)
    if not args.include_doll:
        skip |= DEFAULT_SKIP_LAYER_NAMES

    textures = {}
    wood_texture = None
    if not args.no_texture:
        try:
            import PIL  # noqa: F401  -- availability probe only
        except ImportError:
            print("note: Pillow not installed, falling back to flat colours "
                  "(pip install Pillow for wood grain)", file=sys.stderr)
        else:
            wood_texture = "textures/wood.png"
            textures[wood_texture] = lambda dst: (
                os.makedirs(os.path.dirname(dst), exist_ok=True),
                make_wood_texture(dst),
            )

    usda, stats = build_usda(
        doc, skip, not args.no_recenter, wood_texture,
        merge_by_material=args.merge_by_material)

    out = args.output or os.path.splitext(args.input)[0] + ".usdz"
    print(f"converting {os.path.basename(args.input)}")
    print(f"  {stats['objects']} objects, {stats['meshes']} source meshes, "
          f"{stats['materials']} materials, {stats['output_meshes']} output meshes")
    print("  skipped: " + ", ".join(f"{k}={v}" for k, v in stats["skipped"].items()))
    print("  bounds: %.3f x %.3f x %.3f m" % stats["size"])
    path = package_usdz(usda, out, keep_usda=args.keep_usda, textures=textures)
    print(f"  wrote {path} ({os.path.getsize(path) / 1024:.0f} KB)")

    if args.check:
        checker = shutil.which("usdchecker")
        if not checker:
            print("  usdchecker not available; skipping validation")
        else:
            r = subprocess.run([checker, "--arkit", "--verbose", path],
                               capture_output=True, text=True)
            print((r.stdout + r.stderr).rstrip())
            print("  arkit validation:", "PASS" if r.returncode == 0 else "FAIL")


if __name__ == "__main__":
    main()
