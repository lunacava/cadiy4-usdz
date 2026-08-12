#!/bin/bash
# Convert the sample and check the result the way a device would load it:
# schema compliance via usdchecker, then an actual geometry count through
# SceneKit -- which is what catches silently-empty output (see README).
set -euo pipefail
cd "$(dirname "$0")"

SAMPLE=samples/test-shelf.cadiy4
TMP=$(mktemp -d)
OUT=$TMP/shelf.usdz
MERGED_OUT=$TMP/shelf-merged.usdz
trap 'rm -rf "$TMP"' EXIT

[ -f "$SAMPLE" ] || python3 samples/make_fixture.py

echo "== convert + usdchecker --arkit"
python3 cadiy4_to_usdz.py "$SAMPLE" -o "$OUT" --check 2>&1 \
  | grep -v 'Coding Error\|connectableAPIBehavior'

# Expected geometry count is whatever the converter reported it wrote.
EXPECTED=$(python3 cadiy4_to_usdz.py "$SAMPLE" -o "$OUT" 2>/dev/null \
  | sed -n 's/.* \([0-9]*\) output meshes/\1/p')

scene_check() {
  local file=$1
  local expected=$2
  echo
  echo "== SceneKit load (expecting $expected geometry nodes)"
  if ! command -v swift >/dev/null; then
    echo "swift not found; skipping load test (macOS + Xcode CLT required)"
    return
  fi

  swift - "$file" "$expected" <<'SWIFT'
import Foundation
import SceneKit

let url = URL(fileURLWithPath: CommandLine.arguments[1])
let expected = Int(CommandLine.arguments[2])!
let scene = try SCNScene(url: url)

var withGeometry = 0
func walk(_ n: SCNNode) {
    if n.geometry != nil { withGeometry += 1 }
    n.childNodes.forEach(walk)
}
walk(scene.rootNode)

let (mn, mx) = scene.rootNode.boundingBox
print(String(format: "geometry nodes: %d (expected %d)", withGeometry, expected))
print(String(format: "size: %.3f x %.3f x %.3f m, minY %.4f",
             mx.x - mn.x, mx.y - mn.y, mx.z - mn.z, mn.y))

var ok = true
if withGeometry != expected {
    print("FAIL: \(expected - withGeometry) objects lost geometry on import")
    ok = false
}
if abs(mn.y) > 0.001 {
    print("FAIL: model does not rest on the ground plane")
    ok = false
}
print(ok ? "PASS" : "FAIL")
exit(ok ? 0 : 1)
SWIFT
}

scene_check "$OUT" "$EXPECTED"

echo
echo "== merged conversion"
python3 cadiy4_to_usdz.py "$SAMPLE" -o "$MERGED_OUT" \
  --merge-by-material --check 2>&1 \
  | grep -v 'Coding Error\|connectableAPIBehavior'

MERGED_EXPECTED=$(python3 cadiy4_to_usdz.py "$SAMPLE" -o "$MERGED_OUT" \
  --merge-by-material 2>/dev/null \
  | sed -n 's/.* \([0-9]*\) output meshes/\1/p')
scene_check "$MERGED_OUT" "$MERGED_EXPECTED"
