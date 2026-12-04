"""Write the phones' inspector-rows fixture (#963).

``app/fixtures/api/inspector-rows.json`` is what mock mode (``FLYFUN_MOCK=1``)
serves for ``GET /flights/{id}/packs/{ts}/inspector-rows`` on iOS and Android,
and what their unit tests decode. It is built by the server's own
``build_inspector_rows`` from the shared ``route-analyses.json`` and
``elevation.json`` fixtures, so the phones list exactly what the server would
send. tests/test_inspector_rows_fixture.py fails when the file drifts from the
builder: rerun this script then.

Usage:
    python scripts/export_inspector_rows_fixture.py
"""

from __future__ import annotations

import json
from pathlib import Path

from weatherbrief.storage.inspector_rows import build_inspector_rows

API = Path(__file__).parent.parent / "app" / "fixtures" / "api"
OUT = API / "inspector-rows.json"


def build() -> str:
    manifest = json.loads((API / "route-analyses.json").read_text())
    elevation = json.loads((API / "elevation.json").read_text())
    payload = build_inspector_rows(manifest, elevation)
    return json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUT.write_text(build())
    print(f"wrote {OUT}")
