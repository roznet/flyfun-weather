"""The Android observed-conditions fixture (#1139) is what the server produces.

``app/fixtures/api/observed-conditions.json`` feeds the Android decode test.
It is written by ``scripts/export_observed_conditions_fixture.py`` from the
server's own payload builder, so a field renamed on the server fails here
rather than silently decoding as null on the phone. Rerun the script when it
does.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_observed_conditions_fixture_matches_the_server():
    sys.path.insert(0, str(ROOT / "scripts"))
    from export_observed_conditions_fixture import OUT, build

    assert OUT.read_text() == build(), (
        "app/fixtures/api/observed-conditions.json drifted from the server: "
        "run python scripts/export_observed_conditions_fixture.py"
    )
