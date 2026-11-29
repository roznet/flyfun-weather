"""Write the phones' compare-agreement fixture (#1044).

``app/fixtures/api/compare-agreement.json`` is what mock mode (``FLYFUN_MOCK=1``)
serves for ``GET /flights/{id}/packs/{ts}/compare-agreement`` on iOS and
Android, and what their unit tests decode. It is built by the server's own
``build_compare_agreement`` from the shared ``route-analyses.json`` fixture,
over every model in it, so the phones paint exactly what the server would
send. tests/test_compare_agreement_fixture.py fails when the file drifts from
the builder: rerun this script then.

Usage:
    python scripts/export_compare_agreement_fixture.py
"""

from __future__ import annotations

import json
from pathlib import Path

from weatherbrief.analysis.compare_agreement import build_compare_agreement

API = Path(__file__).parent.parent / "app" / "fixtures" / "api"
SOURCE = API / "route-analyses.json"
OUT = API / "compare-agreement.json"


def build() -> str:
    manifest = json.loads(SOURCE.read_text())
    payload = build_compare_agreement(manifest, None)
    return json.dumps(payload, indent=1, sort_keys=True) + "\n"


if __name__ == "__main__":
    OUT.write_text(build())
    print(f"wrote {OUT}")
