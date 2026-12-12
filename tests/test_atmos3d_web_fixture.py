"""The web 3D view's `.a3d` fixture (#1072) is what the server's encoder writes.

``web/tests/fixtures/atmos3d/step.a3d`` and ``step.expected.json`` are written by
``scripts/export_atmos3d_fixture.py`` through ``encode_step`` / ``decode_step``;
the web decoder's unit test reads the same file and must find the same values.
A change to the format or the quantisation fails here instead of leaving the
browser reading a file the server no longer writes. Rerun the script when it does.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_atmos3d_web_fixture_matches_the_encoder():
    sys.path.insert(0, str(ROOT / "scripts"))
    from export_atmos3d_fixture import EXPECTED, STEP, build

    data, expected = build()
    assert STEP.read_bytes() == data and EXPECTED.read_text() == expected, (
        "web/tests/fixtures/atmos3d drifted from the encoder: "
        "run python scripts/export_atmos3d_fixture.py"
    )
