"""The phones' inspector-rows fixture (#963) is what the server builds.

``app/fixtures/api/inspector-rows.json`` is served in mock mode and decoded by
the iOS and Android unit tests. Rerun ``scripts/export_inspector_rows_fixture.py``
when this fails.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_inspector_rows_fixture_matches_the_server():
    sys.path.insert(0, str(ROOT / "scripts"))
    from export_inspector_rows_fixture import OUT, build

    assert OUT.read_text() == build(), (
        "app/fixtures/api/inspector-rows.json drifted from the server: "
        "run python scripts/export_inspector_rows_fixture.py"
    )
