#!/usr/bin/env bash
# Rebuild the vendored three.js used by /guide: only the classes the guide needs,
# tree-shaken and minified into one file. Needs node/npm; run it by hand after
# changing THREE_VERSION or the list below. Bump the file name too: browsers may
# cache it for a long time, and static/guide/kit.js imports it by name.
set -euo pipefail
THREE_VERSION=0.188.0
ESBUILD_VERSION=0.28.2
out="$(cd "$(dirname "$0")/.." && pwd)/sticker_homes/static/vendor"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
npm init -y >/dev/null
npm install --no-audit --no-fund --silent "three@$THREE_VERSION" "esbuild@$ESBUILD_VERSION"
cat > entry.js <<'JS'
export {
  WebGLRenderer, Scene, PerspectiveCamera, Group, Mesh, InstancedMesh, LineSegments,
  BufferGeometry, BufferAttribute, BoxGeometry, PlaneGeometry, CircleGeometry, SphereGeometry,
  IcosahedronGeometry, TorusGeometry, ConeGeometry, LatheGeometry, ShapeGeometry, ExtrudeGeometry,
  EdgesGeometry, Shape, Path, MeshToonMaterial, MeshBasicMaterial, LineBasicMaterial, ShadowMaterial,
  HemisphereLight, DirectionalLight, CanvasTexture, DataTexture, RedFormat, NearestFilter,
  SRGBColorSpace, PCFShadowMap, BackSide, DoubleSide, Color, Vector2, Vector3, Matrix4, Object3D, Raycaster,
} from "three";
JS
npx esbuild entry.js --bundle --format=esm --minify --legal-comments=inline \
  --outfile="$out/three-${THREE_VERSION}.min.js"
cp node_modules/three/LICENSE "$out/three-LICENSE.txt"
