#!/bin/bash
# Convert the sample and check the result the way a device would load it:
# schema compliance via usdchecker, then an actual geometry count through
# SceneKit -- which is what catches silently-empty output (see README).
set -euo pipefail
cd "$(dirname "$0")"

SAMPLE=samples/test-shelf.cadiy4
OUT=$(mktemp -d)/shelf.usdz
trap 'rm -rf "$(dirname "$OUT")"' EXIT

[ -f "$SAMPLE" ] || python3 samples/make_fixture.py

echo "== convert + usdchecker --arkit"
python3 cadiy4_to_usdz.py "$SAMPLE" -o "$OUT" --check 2>&1 \
  | grep -v 'Coding Error\|connectableAPIBehavior'

# Expected object count is whatever the converter reported it wrote.
EXPECTED=$(python3 cadiy4_to_usdz.py "$SAMPLE" -o "$OUT" 2>/dev/null \
  | sed -n 's/^  \([0-9]*\) objects.*/\1/p')

echo
echo "== SceneKit load (expecting $EXPECTED geometry nodes)"
if ! command -v swift >/dev/null; then
  echo "swift not found; skipping load test (macOS + Xcode CLT required)"
  exit 0
fi

swift - "$OUT" "$EXPECTED" <<'SWIFT'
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
