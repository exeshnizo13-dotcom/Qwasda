"""Create the M9 portable artifact from dist-m9-5e79b80 (release.py steps 81-92).

Writes package-manifest.json (schema 1, sha256 per file), zips the onedir
``Qwasda`` folder into artifacts/, then verifies --version/--smoke-test.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qwasda.updater import canonical_json  # noqa: E402  (path bootstrap ordering)
from qwasda.version import __version__  # noqa: E402  (path bootstrap ordering)

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist-m9-5e79b80" / "Qwasda"
ARTIFACTS = ROOT / "artifacts"

if not (DIST_DIR / "Qwasda.exe").is_file():
    raise SystemExit("onedir output is missing Qwasda.exe")

package_manifest: dict[str, object] = {"schema": 1, "version": __version__, "files": {}}
files: dict[str, str] = {}
for path in sorted(DIST_DIR.rglob("*")):
    if path.is_file() and path.name != "package-manifest.json":
        rel = str(path.relative_to(DIST_DIR)).replace("\\", "/")
        files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
package_manifest["files"] = files
(DIST_DIR / "package-manifest.json").write_bytes(canonical_json(package_manifest))

portable = ARTIFACTS / f"Qwasda-{__version__}-m9-5e79b80-x64.zip"
shutil.make_archive(str(portable.with_suffix("")), "zip", root_dir=DIST_DIR.parent, base_dir="Qwasda")

version_result = subprocess.run(
    [str(DIST_DIR / "Qwasda.exe"), "--version"], cwd=ROOT, check=True,
    capture_output=True, text=True, timeout=120,
)
if version_result.stdout.strip() != __version__:
    raise SystemExit(f"packaged version mismatch: {version_result.stdout!r}")
subprocess.run(
    [str(DIST_DIR / "Qwasda.exe"), "--smoke-test"], cwd=ROOT, check=True,
    capture_output=True, text=True, timeout=120,
)
digest = hashlib.sha256(portable.read_bytes()).hexdigest()
print(f"artifact: {portable.name}")
print(f"sha256:   {digest}")
print(f"files:    {len(files)}")
print("version/--smoke-test: OK")
