# cadiy4-usdz

Convert Cadiy3D `.cadiy4` scenes into USDZ for ARKit / AR Quick Look.

![preview](docs/preview.png)

Point it at a `.cadiy4` file and you get a `.usdz` that passes
`usdchecker --arkit`, loads in SceneKit / RealityKit, and stands on the floor at
real-world scale when opened on an iPhone or iPad.

```
$ python3 cadiy4_to_usdz.py samples/test-shelf.cadiy4 --check
converting test-shelf.cadiy4
  18 objects, 1 source meshes, 3 materials, 18 output meshes
  skipped: annotation=2, layer=1, hidden=0, missing_mesh=0
  bounds: 0.600 x 0.519 x 0.300 m
  wrote /path/to/samples/test-shelf.usdz (98 KB)
  arkit validation: PASS
```

## Requirements

| | |
|---|---|
| Python | 3.9+ (standard library only) |
| `usdcat`, `usdzip` | ship with macOS in `/usr/bin`; otherwise install [OpenUSD](https://github.com/PixarAnimationStudios/OpenUSD) and put its `bin/` on `PATH` |
| Pillow | optional — only for the generated wood grain. Without it, lumber falls back to flat colour and the tool prints a note |

There is no dependency on the `pxr` Python module: USD is written as text and
packaged by shelling out to `usdcat`/`usdzip`, so the stock macOS tools suffice.

## Usage

```bash
python3 cadiy4_to_usdz.py INPUT.cadiy4 [-o OUTPUT.usdz] [options]
```

| Option | Effect |
|---|---|
| `-o, --output` | output path (default: input path with `.usdz`) |
| `--list-layers` | print layers and object counts, then exit |
| `--include-doll` | keep the 人型 scale-reference mannequin (dropped by default) |
| `--skip-layer NAME` | drop another layer by name; repeatable |
| `--no-texture` | flat colours instead of generated wood grain |
| `--merge-by-material` | bake transforms and merge compatible meshes by material |
| `--no-recenter` | keep the file's original origin |
| `--keep-usda` | also write a readable `.usda` (plus `textures/`) beside the output |
| `--check` | run `usdchecker --arkit` on the result |

Inspecting a file before converting:

```bash
$ python3 cadiy4_to_usdz.py samples/test-shelf.cadiy4 --list-layers
layer                     id  vis   objects
test-shelf                 0  True  -
パイプ                      1  True  tube=8
板                         2  True  lumber=6
金具                        3  True  polygon=4
人型                        4  True  lumber=1
寸法線                      5  False dimension=1
コメント                     6  False comment=1
```

## Viewing in AR

No app required — Quick Look is built into iOS:

1. Convert, then get the `.usdz` onto the device (AirDrop, iCloud Drive, or a
   cable copy into the Files app).
2. **Open the `.usdz` directly in Files.** Tapping it opens Quick Look, and the
   **AR** button drops it into the room.

| generated wood grain | flat colour (`--no-texture`) | walk-up scale |
|---|---|---|
| ![grain](docs/ar/ar-quick-look-grain.jpg) | ![flat](docs/ar/ar-quick-look-flat.jpg) | ![scale](docs/ar/ar-quick-look-scale.jpg) |

Those are unretouched Quick Look screenshots of a converted scene on an iPhone.
Worth noting in them: the metallic pipes pick up a specular streak from the
room's real lighting, the grain runs lengthwise along each board with irregular
ring spacing, and the cart sits *on* the floor at roughly hip height (0.95 m) —
not floating, not sunk, not doll-sized.

That last part is deliberate. The model is emitted with `metersPerUnit = 1` and
its origin at the centre of its footprint on the ground plane (`minY = 0`), so
AR Quick Look plants it on the detected floor at true size. Getting either wrong
is the usual reason a converted model shows up buried or metres wide.

To load it yourself instead of using Quick Look:

```swift
// RealityKit
let entity = try await Entity(contentsOf: url)

// SceneKit
let scene = try SCNScene(url: url)

// AR Quick Look via QLPreviewController: return this from your data source
let item = ARQuickLookPreviewItem(fileAt: url)
```

## The `.cadiy4` format

A `.cadiy4` file is JSON. Only the keys this converter reads are listed:

| Key | Meaning |
|---|---|
| `version` | format revision (`1` is what this tool targets) |
| `objects[]` | scene entries, dispatched on `type` (below) |
| `layers[]` | named visibility groups, referenced by `objects[].layerId` |
| `polygonMeshTable[]` | `meshId` → `vertices` / `faces`, shared by `polygon` objects |
| `thumbnail`, `camera`, `snaps`, `cutList` | preview PNG, editor camera, saved views, fabrication data — ignored |

Every object carries `position`, `quaternion` (x, y, z, w), `size`, `color`,
`visible`, `layerId`, and `textureId`. Placement is `translate * orient * scale`.

| `type` | Handling |
|---|---|
| `lumber` | box with `size` as its outer extents (dimensional timber) |
| `board` | sheet material with `size` as its outer extents |
| `steelProfile` | rectangular steel section with `size` as its outer extents |
| `tube` | hollow round pipe along local ±Z, bored out by `thickness` so cut ends look right |
| `polygon` | indexed mesh fetched from `polygonMeshTable` via `meshRef` |
| `dimension`, `comment` | annotations — no surface, so they are skipped |

### Two things worth knowing

**Units are mixed.** `polygonMeshTable` vertices are in **centimetres** while
everything else is in **metres**. The ratio between each object's `size` and its
mesh bounding box is exactly 100, which is how the scale factor was pinned down.
See `MESH_UNITS_TO_METRES`.

**Coordinates already match USD.** Right-handed, Y-up, metres — no axis
conversion is needed, and all faces are wound counter-clockwise consistently
with their stored `vertexNormals`, so winding passes through unchanged.

## Materials and textures

`.cadiy4` stores **no image data and no UV coordinates**. The only material
information is `color` per object plus a `textureId` flag (`1` = wood, set on
lumber; `0` elsewhere). Everything is therefore mapped onto
`UsdPreviewSurface`:

| Source | Result |
|---|---|
| `lumber` (`textureId` 1) | generated wood grain, roughness 0.75, non-metal |
| `tube` (`subType: plated`) | object colour, roughness 0.30, metallic 0.85 |
| `tube` (other) | object colour, roughness 0.45, metallic 0.75 |
| `polygon` and the rest | object colour, roughness 0.50, metallic 0.10 |

The grain is a seamless procedural tile (`make_wood_texture`) rather than
anything extracted from the file. It layers growth rings with *irregular*
spacing (evenly spaced rings are what makes sine-only wood look like corrugated
metal), a slow lengthwise wander, fine vessel streaks, and a couple of small
knots that the rings deflect around. All frequencies divide the tile, so it
wraps cleanly; the noise is seeded, so output is reproducible.

Boards get UVs generated in metres, laid out so the grain runs along the longest
axis — ring spacing then stays physically constant no matter how long the board
is. One tile covers `WOOD_TILE_METRES` (0.15 m). Each board's UVs are also
offset by a hash of its own position, so knots and rings do not line up across
a deck while still being stable from run to run.

Use `--no-texture` for flat colour.

## Implementation notes

**`--merge-by-material` reduces draw calls without changing the source scene.**
Object transforms are baked into vertices, then meshes are grouped only when
their material and vertex-attribute layouts match. Polygon meshes and objects
with Cadiy `edgeCuts` stay separate so their authored normals, non-uniform
scales, mitres, and triangular corner cuts retain their original transforms.
This is an export-only optimisation: individual merged parts are no longer
selectable as separate nodes in the resulting USDZ.

For a large static AR scene this can turn hundreds of geometry nodes into a few
dozen while preserving UVs and material bindings. Avoid using the option when a
consumer needs to animate or address every source object independently.

**Cadiy edge cuts are preserved.** `lumber` and `board` objects can carry
`edgeCuts` describing a corner removed from the Y-Z end profile or X-Z board
profile. The converter clips that profile before extrusion instead of emitting
a plain rectangular box, so triangular sheets and mitred ends survive export.

**Geometry is duplicated per object, not instanced.** The obvious optimisation
is to write each `polygonMeshTable` entry once and reference it with
`instanceable = true`. Don't: SceneKit's USDZ importer — the one behind AR Quick
Look and RealityKit — resolves neither `class` nor `def` prototypes, and the
instances arrive with **no geometry attached**. `usdchecker --arkit` still
reports PASS, so this fails silently; in this sample it made 24 of 74 parts
(joints, saddle bands, all four casters) invisible on device. Duplicating costs
little at these sizes (~20k faces, 322 KB packaged).

**`MaterialBindingAPI` is mandatory.** Any prim with a `material:binding` needs
`prepend apiSchemas = ["MaterialBindingAPI"]` or `usdchecker --arkit` fails.

**`inputs:varname` must be `string`.** On `UsdPrimvarReader_float2` the ARKit
validator rejects the `token` type that older USD examples use.

## Verifying output

`--check` covers schema compliance. To confirm the geometry actually arrives —
which is what the instancing trap above defeats — count what the Apple loaders
see:

```swift
import SceneKit
let scene = try SCNScene(url: URL(fileURLWithPath: "test-shelf.usdz"))
var nodes = 0, withGeometry = 0
func walk(_ n: SCNNode) {
    nodes += 1
    if n.geometry != nil { withGeometry += 1 }
    n.childNodes.forEach(walk)
}
walk(scene.rootNode)
print(nodes, withGeometry)          // withGeometry must equal the object count
let (mn, mx) = scene.rootNode.boundingBox
print(mx.y - mn.y, mn.y)            // height in metres; minY ≈ 0
```

`./verify.sh` runs exactly this and fails if the count is short or the model does
not rest on the ground. For a visual check without a device:

```bash
usdrecord --imageWidth 1100 test-shelf.usdz preview.png
```

## Extending it

- **New object type** — add a branch in `build_usda`'s loop returning
  `(points, faceVertexCounts, faceVertexIndices, st)`; see `make_box` /
  `make_tube`.
- **Real textures** — pass an asset path to `UsdWriter.material(texture=...)` and
  register a writer in the `textures` dict `package_usdz` receives.
- **Annotations** — `dimension` and `comment` hold the text, font size, and
  arrow points needed to build billboards; they are skipped today because they
  have no surface. `ANNOTATION_TYPES` is the gate.

## Layout

```
cadiy4_to_usdz.py            the converter (single file, no package needed)
verify.sh                    convert the fixture, then check it loads in SceneKit
samples/make_fixture.py      generates the fixture below
samples/test-shelf.cadiy4    fixture: pipe shelf, 21 objects, all types covered
docs/preview.png             rendered output
docs/ar/                     Quick Look screenshots from a device
```

`test-shelf.cadiy4` is **synthetic** — written from the format notes above by
`make_fixture.py`, not exported from caDIY3D. That keeps the repository free of
third-party model data while still exercising every code path: `lumber`, hollow
`tube`, a `polygon` drawing from `polygonMeshTable` in centimetres, a hidden
annotation layer, and the mannequin layer `--include-doll` toggles. Regenerate it
with `python3 samples/make_fixture.py`.

## Status

Verified on macOS 26.5 against `samples/test-shelf.cadiy4` and against a real
82-object caDIY3D scene (a single-pipe wagon, not redistributable here):
`usdchecker --arkit` PASS, every renderable object loading in both ModelIO and
SceneKit with correct bounds and materials.

Known limits:

- `version: 1` is the only revision handled; other files may use fields it ignores.
- Only these two scenes have been tested, so unusual `type` or `textureId` values
  may need work — `--list-layers` is the quickest way to see what a file holds.
- `dimension` and `comment` objects are skipped rather than drawn.
- Conversion is one-way; there is no USDZ-to-`.cadiy4` path.

## License

MIT — see [LICENSE](LICENSE). This covers the converter, the fixture generator,
and the generated fixture.

caDIY3D and `.cadiy4` are products of 株式会社日本マイクロシステム, who are not
affiliated with this project. The format support here is the result of inspecting
a file, not of any published specification. Model data you convert stays yours;
note that sample designs bundled with caDIY3D are the vendor's copyright and
carry no redistribution grant, which is why no such file is included here.

The `docs/ar/` screenshots show a caDIY3D sample design (a single-pipe wagon)
converted and previewed on a device. They are included as documentation of what
the converter produces — the underlying design remains the vendor's, and the
`.cadiy4` source is deliberately **not** in this repository for the reason above.
If you want to reproduce these shots, build any equivalent scene in caDIY3D, or
run `verify.sh` against the synthetic fixture.
