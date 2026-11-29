"""The phones' compare-agreement fixture (#1044) is what the server builds.

``app/fixtures/api/compare-agreement.json`` is served in mock mode and decoded
by the iOS and Android unit tests. It is written by
``scripts/export_compare_agreement_fixture.py`` from the shared
``route-analyses.json`` fixture through ``build_compare_agreement``, so a change
to the agreement rules or the payload shape fails here instead of leaving the
phones drawing a shape the server no longer sends. Rerun the script when it does.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_compare_agreement_fixture_matches_the_server():
    sys.path.insert(0, str(ROOT / "scripts"))
    from export_compare_agreement_fixture import OUT, build

    assert OUT.read_text() == build(), (
        "app/fixtures/api/compare-agreement.json drifted from the server: "
        "run python scripts/export_compare_agreement_fixture.py"
    )
