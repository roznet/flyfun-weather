"""Static 3D fixture export (talks): from the served directory or a NAS tar."""

from __future__ import annotations

import json
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

from weatherbrief.atmos3d.build import MANIFEST_NAME, init_to_iso_z, run_dir, step_name
from weatherbrief.atmos3d.fixture import FIXTURE_NAME, export_fixture

INIT = datetime(2026, 12, 19, 0, tzinfo=timezone.utc)


def _served_run(root, model="icon", hours=(0, 3, 6, 9, 12, 15)):
    d = run_dir(INIT, root, model=model)
    d.mkdir(parents=True)
    steps = []
    for h in hours:
        (d / step_name(h)).write_bytes(f"A3D1 step {h}".encode())
        steps.append({"hour": h, "valid": init_to_iso_z(INIT + timedelta(hours=h)),
                      "file": step_name(h), "bytes": 12})
    (d / MANIFEST_NAME).write_text(json.dumps(
        {"format": 1, "model": model, "init": init_to_iso_z(INIT), "levels": [925, 850, 700],
         "steps": steps}))
    return d


def _check(out, model="icon"):
    meta = json.loads((out / FIXTURE_NAME).read_text())
    assert meta["model"] == model and meta["hours"] == [9, 12]
    assert meta["valid"]["12"] == "2026-12-19T12:00:00Z"
    m = json.loads((out / model / MANIFEST_NAME).read_text())
    assert m["model"] == model and len(m["runs"]) == 1
    assert [s["hour"] for s in m["runs"][0]["steps"]] == [9, 12]
    assert (out / model / "f012.a3d").read_bytes() == b"A3D1 step 12"
    assert not (out / model / "f015.a3d").exists()


def test_export_from_served_run(tmp_path):
    _served_run(tmp_path / "atmos3d")
    route = {"samples": [[51.0, -0.5, 1000, 0, 0], [45.0, 1.0, 1000, 9000, 400]], "note": None}
    r = export_fixture(model="icon", init=INIT, hours=[12, 9], out=tmp_path / "fx",
                       route_payload=route, output_dir=tmp_path / "atmos3d")
    _check(tmp_path / "fx")
    assert r.route and json.loads((tmp_path / "fx" / "route-3d.json").read_text()) == route
    assert json.loads((tmp_path / "fx" / FIXTURE_NAME).read_text())["route"] is True


def test_export_from_archive_tar(tmp_path):
    d = _served_run(tmp_path / "atmos3d")
    tar = tmp_path / "20261219T00Z.tar.gz"
    with tarfile.open(tar, "w:gz") as t:
        t.add(d, arcname=d.name)
    r = export_fixture(model="icon", init=INIT, hours=[9, 12], out=tmp_path / "fx", archive=tar)
    _check(tmp_path / "fx")
    assert not r.route


def test_missing_hour_and_missing_run_are_errors(tmp_path):
    _served_run(tmp_path / "atmos3d", hours=(0, 3))
    with pytest.raises(ValueError, match=r"\+\[9\]"):
        export_fixture(model="icon", init=INIT, hours=[3, 9], out=tmp_path / "fx",
                       output_dir=tmp_path / "atmos3d")
    with pytest.raises(FileNotFoundError):
        export_fixture(model="ecmwf", init=INIT, hours=[3], out=tmp_path / "fx",
                       output_dir=tmp_path / "atmos3d")


def test_failed_export_keeps_previous_fixture(tmp_path):
    d = _served_run(tmp_path / "atmos3d")
    export_fixture(model="icon", init=INIT, hours=[9, 12], out=tmp_path / "fx",
                   output_dir=tmp_path / "atmos3d")
    (d / step_name(15)).unlink()  # listed in the manifest, gone on disk
    with pytest.raises(FileNotFoundError):
        export_fixture(model="icon", init=INIT, hours=[12, 15], out=tmp_path / "fx",
                       output_dir=tmp_path / "atmos3d")
    _check(tmp_path / "fx")
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".fx")] == []


def test_refuses_to_replace_a_directory_that_is_not_a_fixture(tmp_path):
    _served_run(tmp_path / "atmos3d")
    precious = tmp_path / "notes"
    precious.mkdir()
    (precious / "talk.md").write_text("keep me")
    with pytest.raises(ValueError, match="not a fixture"):
        export_fixture(model="icon", init=INIT, hours=[9, 12], out=precious,
                       output_dir=tmp_path / "atmos3d")
    assert (precious / "talk.md").read_text() == "keep me"
    (tmp_path / "empty").mkdir()
    export_fixture(model="icon", init=INIT, hours=[9, 12], out=tmp_path / "empty",
                   output_dir=tmp_path / "atmos3d")
    _check(tmp_path / "empty")


# --- chart fronts (#1128) ----------------------------------------------------


def _dwd_front_chart(data_dir, cycle="2026-12-19T12Z"):
    from PIL import Image, ImageDraw

    from weatherbrief.fetch import dwd_charts

    cdir = dwd_charts.cycle_dir(data_dir, cycle)
    cdir.mkdir(parents=True)
    im = Image.new("RGB", (900, 700), (200, 200, 200))
    ImageDraw.Draw(im).line([(100, 300), (800, 300)], fill=(0, 0, 255), width=7)
    im.save(cdir / "ana.png")


def test_export_carries_the_chart_fronts_asked_for(tmp_path):
    _served_run(tmp_path / "atmos3d")
    _dwd_front_chart(tmp_path / "data")
    _dwd_front_chart(tmp_path / "data", "2026-12-18T00Z")
    r = export_fixture(model="icon", init=INIT, hours=[9, 12], out=tmp_path / "fx",
                       output_dir=tmp_path / "atmos3d", data_dir=tmp_path / "data",
                       chart_fronts=[("dwd", "2026-12-19T12Z", "ana"), ("dwd", "2026-12-18T00Z", "ana")])
    _check(tmp_path / "fx")
    listed = json.loads((tmp_path / "fx" / FIXTURE_NAME).read_text())["chart_fronts"]
    assert listed == r.chart_fronts
    assert [c["path"] for c in listed] == ["chart-fronts/dwd-2026-12-19T12Z-ana.geojson",
                                           "chart-fronts/dwd-2026-12-18T00Z-ana.geojson"]
    assert listed[0]["valid_time"] == "2026-12-19T12:00:00Z" and listed[0]["fronts"] == 1
    body = json.loads((tmp_path / "fx" / listed[0]["path"]).read_text())
    assert body["type"] == "FeatureCollection" and body["label"] == "DWD"
    assert body["attribution"].startswith("© Deutscher Wetterdienst")
    assert body["features"][0]["properties"]["kind"] == "cold"
    # The 18 Dec chart is far from every step: exported all the same, with a note.
    assert [n for n in r.notes if "2026-12-18T00Z/ana" in n and "3 h" in n]


def test_a_missing_chart_fails_the_export(tmp_path):
    _served_run(tmp_path / "atmos3d")
    with pytest.raises(FileNotFoundError, match="dwd chart 2026-12-19T12Z/ana"):
        export_fixture(model="icon", init=INIT, hours=[9, 12], out=tmp_path / "fx",
                       output_dir=tmp_path / "atmos3d", data_dir=tmp_path / "data",
                       chart_fronts=[("dwd", "2026-12-19T12Z", "ana")])
    assert not (tmp_path / "fx").exists()


def test_chart_fronts_argument():
    from weatherbrief.atmos3d.cli import parse_chart_fronts_arg

    assert parse_chart_fronts_arg("dwd:2026-12-21T00Z/060, metoffice:2026-12-21T00Z/ana") == [
        ("dwd", "2026-12-21T00Z", "060"), ("metoffice", "2026-12-21T00Z", "ana")]
    for bad in ("meteofrance:2026-12-21T00Z/ana", "dwd:2026-12-21/ana", "dwd:2026-12-21T00Z/048",
                "dwd:../x/ana"):
        with pytest.raises(ValueError):
            parse_chart_fronts_arg(bad)
