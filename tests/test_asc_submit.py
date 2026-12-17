"""Pre-submit checks of scripts/asc.py `submit`: it ships only what was named."""

import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "asc", Path(__file__).resolve().parent.parent / "scripts" / "asc.py"
)
asc = importlib.util.module_from_spec(_spec)
sys.modules["asc"] = asc  # @dataclass looks its module up
_spec.loader.exec_module(asc)


def _version(v="1.27"):
    return {"id": "ver1", "attributes": {"versionString": v}}


def _build(bid="b35", number="35", state="VALID"):
    return {"id": bid, "attributes": {"version": number, "processingState": state}}


def _locs(*texts):
    return [{"attributes": {"locale": f"l{i}", "whatsNew": t}} for i, t in enumerate(texts)]


def _check(**over):
    kw = dict(
        version=_version(),
        state="PREPARE_FOR_SUBMISSION",
        attached=_build(),
        expected_build=_build(),
        localizations=_locs("- notes"),
        want_version="1.27",
        want_build="35",
    )
    kw.update(over)
    return asc.submit_blockers(**kw)


def test_matching_version_passes():
    assert _check() == []


@pytest.mark.parametrize(
    "over, fragment",
    [
        ({"version": None}, "no editable version"),
        ({"want_version": "1.28"}, "not 1.28"),
        ({"state": "INVALID_BINARY"}, "cannot be submitted"),
        ({"attached": None}, "no build is attached"),
        ({"want_build": "36"}, "not 36"),
        # Same build number, but it belongs to another marketing version.
        ({"expected_build": _build(bid="other")}, "is not the 1.27 (35) build"),
        ({"expected_build": None}, "is not the 1.27 (35) build"),
        ({"attached": _build(state="PROCESSING")}, "not VALID"),
        ({"localizations": _locs("- notes", "  ")}, "What's New is empty for l1"),
        ({"localizations": []}, "no localizations"),
    ],
)
def test_each_mismatch_blocks(over, fragment):
    problems = _check(**over)
    assert any(fragment in p for p in problems), problems


def test_rejected_version_can_be_resubmitted():
    assert _check(state="REJECTED") == []
