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


def test_every_server_layer_is_offered_by_each_client():
    """The layer tables are hand-copied (web, iOS, Android); the fixture test only
    checks the clients' layers exist on the server. This is the other direction:
    a layer the server adds fails here until every client lists it."""
    from weatherbrief.analysis.compare_agreement import BAND_LAYERS, LINE_LAYERS

    server_ids = {spec.layer_id for spec in BAND_LAYERS} | set(LINE_LAYERS)
    clients = {
        "web": ROOT / "web/ts/visualization/cross-section/compare-layers.ts",
        "iOS": ROOT / "app/flyfun-weather/flyfun-weather/Views/CrossSection/Compare/CompareLayers.swift",
        "Android": ROOT / "app/android/app/src/main/kotlin/aero/flyfun/weather/model/rules/CompareRules.kt",
    }
    for name, path in clients.items():
        source = path.read_text()
        missing = sorted(i for i in server_ids if f'"{i}"' not in source and f"'{i}'" not in source)
        assert not missing, f"{name} compare layers lack server layer(s) {missing}: {path.relative_to(ROOT)}"
