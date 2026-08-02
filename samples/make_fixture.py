#!/usr/bin/env python3
"""Generate `test-shelf.cadiy4`, the fixture the tests and README examples use.

Written from the format notes in ../README.md rather than exported from Cadiy3D,
so the repository ships no third-party model data. It is deliberately small but
covers every code path the converter has: `lumber` boxes, hollow `tube` pipes,
a `polygon` object drawing from `polygonMeshTable` (in centimetres, to exercise
the unit conversion), a hidden annotation layer, and the mannequin layer that
`--include-doll` toggles.

    python3 samples/make_fixture.py            # writes samples/test-shelf.cadiy4
"""

import json
import math
import os

TUBE_D = 0.0486        # 48.6 mm outside diameter, as sold
TUBE_WALL = 0.0024
BOARD_T = 0.019        # 19 mm board
W, D, H = 0.60, 0.30, 0.50   # shelf width, depth, height


def quat_axis_angle(axis, degrees):
    ax, ay, az = axis
    n = math.sqrt(ax * ax + ay * ay + az * az)
    ax, ay, az = ax / n, ay / n, az / n
    half = math.radians(degrees) / 2.0
    s = math.sin(half)
    return {"x": ax * s, "y": ay * s, "z": az * s, "w": math.cos(half)}


IDENTITY = {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0}
# A tube's bore runs along local Z, so aim that axis where the pipe should point.
Z_TO_Y = quat_axis_angle((1, 0, 0), -90)   # upright post
Z_TO_X = quat_axis_angle((0, 1, 0), 90)    # rail running left-right


def make_bracket_mesh():
    """An L-shaped corner bracket, authored in centimetres about the origin.

    Cadiy stores polygonMeshTable geometry in cm while everything else is in
    metres; keeping the fixture faithful to that is the point of this mesh.
    """
    # 60 x 60 x 30 mm angle, 4 mm thick -> half-extents in cm
    hx, hy, hz = 3.0, 3.0, 1.5
    t = 0.4
    # Extruded L profile in the XY plane, swept along Z.
    profile = [(-hx, -hy), (hx, -hy), (hx, -hy + t), (-hx + t, -hy + t),
               (-hx + t, hy), (-hx, hy)]

    verts, faces = [], []
    n = len(profile)
    for x, y in profile:                      # back face ring, then front
        verts.append({"x": x, "y": y, "z": -hz})
    for x, y in profile:
        verts.append({"x": x, "y": y, "z": hz})

    def tri(a, b, c):
        faces.append({"indices": [a, b, c]})

    for i in range(n):                        # side walls
        j = (i + 1) % n
        tri(i, j, n + j)
        tri(i, n + j, n + i)
    for i in range(1, n - 1):                 # caps, fanned from vertex 0
        tri(0, i + 1, i)
        tri(n, n + i, n + i + 1)

    return {
        "meshId": "L字金具|60 x 60 x 30",
        "vertices": verts,
        "faces": faces,
    }


def obj(oid, name, otype, layer, pos, size, color, quat=None, **extra):
    o = {
        "id": oid,
        "name": name,
        "position": {"x": pos[0], "y": pos[1], "z": pos[2]},
        "quaternion": quat or IDENTITY,
        "size": {"x": size[0], "y": size[1], "z": size[2]},
        "visible": True,
        "locked": False,
        "groupId": 0,
        "layerId": layer,
        "color": {"r": color[0], "g": color[1], "b": color[2]},
        "textureId": 1 if otype == "lumber" else 0,
        "displayId": int(oid.rsplit("-", 1)[-1]),
        "type": otype,
    }
    o.update(extra)
    return o


def build():
    pipe = (0.78, 0.78, 0.78)
    wood = (1.0, 1.0, 0.8)
    metal = (0.8, 0.8, 0.8)

    objects = []
    k = 0

    def nid():
        nonlocal k
        k += 1
        return f"fixture-{k}"

    # Four upright posts.
    inset = TUBE_D / 2
    for sx in (-1, 1):
        for sz in (-1, 1):
            objects.append(obj(
                nid(), "単管パイプ", "tube", 1,
                (sx * (W / 2 - inset), H / 2, sz * (D / 2 - inset)),
                (TUBE_D, TUBE_D, H), pipe, Z_TO_Y,
                thickness=TUBE_WALL, subType="plated", unitPrice=2200,
                specificGravity=7.85))

    # Rails front and back, at two heights, spanning the width.
    for y in (0.14, H - TUBE_D / 2):
        for sz in (-1, 1):
            objects.append(obj(
                nid(), "単管パイプ", "tube", 1,
                (0.0, y, sz * (D / 2 - inset)),
                (TUBE_D, TUBE_D, W - TUBE_D * 2), pipe, Z_TO_X,
                thickness=TUBE_WALL, subType="plated", unitPrice=2200,
                specificGravity=7.85))

    # Deck boards on each tier: three planks running across the depth.
    plank_w = 0.089
    for y in (0.14 + TUBE_D / 2 + BOARD_T / 2, H + BOARD_T / 2):
        for i in (-1, 0, 1):
            objects.append(obj(
                nid(), "SPF 1x4材", "lumber", 2,
                (i * (plank_w + 0.012), y, 0.0),
                (plank_w, BOARD_T, D), wood,
                cutAngles=[0] * 8, unitPrice=300, specificGravity=0.4))

    # Brackets under the top deck corners, all sharing one mesh entry.
    for sx in (-1, 1):
        for sz in (-1, 1):
            objects.append(obj(
                nid(), "L字金具", "polygon", 3,
                (sx * (W / 2 - 0.055), H - 0.03, sz * (D / 2 - inset)),
                (0.06, 0.06, 0.03), metal,
                quat_axis_angle((0, 1, 0), 0 if sx > 0 else 180),
                modelName="", meshRef="L字金具|60 x 60 x 30"))

    # A scale reference on its own layer, which --include-doll switches back on.
    objects.append(obj(
        nid(), "身長基準ブロック", "lumber", 4,
        (W / 2 + 0.25, 0.85, 0.0), (0.30, 1.70, 0.12), (0.467, 0.792, 1.0)))

    # Annotations: no surface, so the converter should skip both of these.
    objects.append(obj(
        nid(), "600", "dimension", 5, (0.0, -0.06, D / 2), (W, 0.0, 0.0),
        (0, 0, 0), linePattern=0, auxLinePattern=0, lineWidth=1,
        arrowType="inside", textVisible=True, valuePosition="top",
        symbol="", fontSize=24, billboard=False))
    objects.append(obj(
        nid(), "天板は取り外し可", "comment", 6,
        (0.0, H + 0.12, 0.0), (0, 0, 0), (0, 0, 0),
        text="天板は取り外し可",
        arrowPoint={"x": 0.0, "y": H, "z": 0.0},
        fontSize=20, backgroundColor={"r": 1, "g": 1, "b": 0.85},
        remarks=""))

    layers = [
        (0, "test-shelf", True, (0.31, 0.50, 1.0)),
        (1, "パイプ", True, (0.7, 0.7, 0.7)),
        (2, "板", True, (0.9, 0.8, 0.5)),
        (3, "金具", True, (0.6, 0.6, 0.6)),
        (4, "人型", True, (0.5, 0.8, 1.0)),
        (5, "寸法線", False, (0.2, 0.2, 0.2)),
        (6, "コメント", False, (0.2, 0.2, 0.2)),
    ]

    return {
        "version": 1,
        "camera": {
            "position": {"x": 1.1, "y": 0.9, "z": 1.2},
            "target": {"x": 0.0, "y": 0.3, "z": 0.0},
        },
        "objects": objects,
        "layers": [
            {"id": i, "name": n, "visible": v, "locked": False,
             "color": {"r": c[0], "g": c[1], "b": c[2]},
             "colorMode": False, "parentId": None}
            for i, n, v, c in layers
        ],
        "snaps": [],
        "polygonMeshTable": [make_bracket_mesh()],
    }


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "test-shelf.cadiy4")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(build(), f, ensure_ascii=False, separators=(",", ":"))
    print(f"wrote {out}")
