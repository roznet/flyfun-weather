"""API tests for the flight-independent /api/synoptic-charts/* endpoints."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from flyfun_common.db import current_user_id, get_db, DEV_USER_ID
from flyfun_common.db.models import UserPreferencesRow, UserRow
from weatherbrief.api.app import create_app
from weatherbrief.fetch import dwd_charts, metoffice_charts

_PNG = b"\x89PNG\r\n\x1a\n" + b"y" * 64
_GIF = b"GIF89a" + b"z" * 64
_DWD_CYCLE = "2026-05-08T06Z"
_MO_CYCLE = "2026-05-29T00Z"


@pytest.fixture
def app_db():
    from conftest import make_app_engine

    engine = make_app_engine()
    TestSession = sessionmaker(bind=engine)
    session = TestSession()
    session.add(UserRow(
        id=DEV_USER_ID, provider="local", provider_sub="dev",
        email="dev@localhost", display_name="Dev User", approved=True,
    ))
    session.flush()
    session.add(UserPreferencesRow(user_id=DEV_USER_ID))
    session.commit()
    session.close()
    yield TestSession
    engine.dispose()


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def client(app_db, data_dir: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("JWT_SECRET", "test-secret-for-api-tests")
    # Default: Met Office not public (admin-gated).
    monkeypatch.delenv("METOFFICE_CHARTS_PUBLIC", raising=False)

    app = create_app()

    def _override_get_db():
        session = app_db()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[current_user_id] = lambda: DEV_USER_ID
    return TestClient(app, raise_server_exceptions=False)


def _write(module, data_dir: Path, run_cycle: str, chart_id: str, body: bytes) -> None:
    cdir = module.cycle_dir(data_dir, run_cycle)
    cdir.mkdir(parents=True, exist_ok=True)
    ext = "png" if module is dwd_charts else "gif"
    (cdir / f"{chart_id}.{ext}").write_bytes(body)
    # Minimal meta so the manifest can surface an issuance time for ana.
    meta_path = cdir / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta[chart_id] = {"last_modified": datetime.now(timezone.utc).isoformat()}
    meta_path.write_text(json.dumps(meta))


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


def test_manifest_lists_dwd_only_for_non_admin(client, data_dir):
    _write(dwd_charts, data_dir, _DWD_CYCLE, "ana", _PNG)
    _write(dwd_charts, data_dir, _DWD_CYCLE, "060", _PNG)
    _write(metoffice_charts, data_dir, _MO_CYCLE, "ana", _GIF)

    resp = client.get("/api/synoptic-charts/manifest")
    assert resp.status_code == 200
    slugs = [s["slug"] for s in resp.json()["sources"]]
    assert slugs == ["dwd"]  # Met Office hidden for non-admin

    dwd = resp.json()["sources"][0]
    assert dwd["run_cycle"] == _DWD_CYCLE
    ids = [c["id"] for c in dwd["charts"]]
    assert ids == ["ana", "060"]
    ana = next(c for c in dwd["charts"] if c["id"] == "ana")
    assert ana["chart_type"] == "analysis"
    assert ana["native_size"] == [4389, 3114]
    assert ana["valid_time"] == "2026-05-08T06:00:00Z"
    # Only the analysis has a downscaled copy to show before zooming in.
    assert ana["small_width"] == dwd_charts.ANALYSIS_SMALL_WIDTH
    assert next(c for c in dwd["charts"] if c["id"] == "060")["small_width"] is None


def test_manifest_includes_metoffice_when_public(client, data_dir, monkeypatch):
    monkeypatch.setenv("METOFFICE_CHARTS_PUBLIC", "1")
    _write(dwd_charts, data_dir, _DWD_CYCLE, "ana", _PNG)
    _write(metoffice_charts, data_dir, _MO_CYCLE, "ana", _GIF)
    _write(metoffice_charts, data_dir, _MO_CYCLE, "024", _GIF)

    resp = client.get("/api/synoptic-charts/manifest")
    assert resp.status_code == 200
    slugs = {s["slug"] for s in resp.json()["sources"]}
    assert slugs == {"dwd", "metoffice"}
    mo = next(s for s in resp.json()["sources"] if s["slug"] == "metoffice")
    assert mo["run_cycle"] == _MO_CYCLE
    assert [c["id"] for c in mo["charts"]] == ["ana", "024"]
    assert all(c["chart_type"] == "colour" for c in mo["charts"])


def test_manifest_empty_when_nothing_cached(client):
    resp = client.get("/api/synoptic-charts/manifest")
    assert resp.status_code == 200
    assert resp.json() == {"sources": []}


# ---------------------------------------------------------------------------
# serve bytes
# ---------------------------------------------------------------------------


def test_serve_dwd_png(client, data_dir):
    _write(dwd_charts, data_dir, _DWD_CYCLE, "ana", _PNG)
    resp = client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/ana")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == _PNG
    assert "immutable" in resp.headers["cache-control"]


def test_serve_downscaled_dwd_analysis(client, data_dir):
    from PIL import Image

    cdir = dwd_charts.cycle_dir(data_dir, _DWD_CYCLE)
    cdir.mkdir(parents=True, exist_ok=True)
    Image.new("P", dwd_charts.CHART_NATIVE_SIZE["analysis"], color=3).save(cdir / "ana.png")

    resp = client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/ana?w={dwd_charts.ANALYSIS_SMALL_WIDTH}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(resp.content)) as im:
        assert im.size[0] == dwd_charts.ANALYSIS_SMALL_WIDTH


def test_serve_downscaled_400_outside_dwd_analysis(client, data_dir, monkeypatch):
    monkeypatch.setenv("METOFFICE_CHARTS_PUBLIC", "1")
    _write(dwd_charts, data_dir, _DWD_CYCLE, "060", _PNG)
    _write(metoffice_charts, data_dir, _MO_CYCLE, "ana", _GIF)
    w = dwd_charts.ANALYSIS_SMALL_WIDTH
    assert client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/060?w={w}").status_code == 400
    assert client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/ana?w=800").status_code == 400
    assert client.get(f"/api/synoptic-charts/metoffice/{_MO_CYCLE}/ana?w={w}").status_code == 400


def test_serve_downscaled_410_when_analysis_missing(client):
    resp = client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/ana?w={dwd_charts.ANALYSIS_SMALL_WIDTH}")
    assert resp.status_code == 410


def test_serve_410_when_missing(client):
    resp = client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/060")
    assert resp.status_code == 410


def test_serve_400_bad_chart_id(client):
    resp = client.get(f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/999")
    assert resp.status_code == 400


def test_serve_400_bad_run_cycle(client):
    resp = client.get("/api/synoptic-charts/dwd/not-a-cycle/ana")
    assert resp.status_code == 400


def test_serve_404_unknown_source(client):
    resp = client.get(f"/api/synoptic-charts/bogus/{_DWD_CYCLE}/ana")
    assert resp.status_code == 404


def test_serve_metoffice_404_for_non_admin(client, data_dir):
    _write(metoffice_charts, data_dir, _MO_CYCLE, "ana", _GIF)
    resp = client.get(f"/api/synoptic-charts/metoffice/{_MO_CYCLE}/ana")
    assert resp.status_code == 404  # gated sources are 404, not 403, to non-admins


def test_serve_metoffice_when_public(client, data_dir, monkeypatch):
    monkeypatch.setenv("METOFFICE_CHARTS_PUBLIC", "1")
    _write(metoffice_charts, data_dir, _MO_CYCLE, "ana", _GIF)
    resp = client.get(f"/api/synoptic-charts/metoffice/{_MO_CYCLE}/ana")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/gif"
    assert resp.content == _GIF
    assert "immutable" in resp.headers["cache-control"]


def test_manifest_uses_recorded_forecast_run_and_valid_time(client, data_dir):
    cycle = "2026-09-14T18Z"
    _write(dwd_charts, data_dir, cycle, "ana", _PNG)
    _write(dwd_charts, data_dir, cycle, "108", _PNG)
    meta_path = dwd_charts.cycle_dir(data_dir, cycle) / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["108"].update({
        "init_time": "2026-09-14T00:00:00Z",
        "lead_h": 108,
        "valid_time": "2026-09-18T12:00:00Z",
        "time_source": "ocr",
    })
    meta_path.write_text(json.dumps(meta))

    dwd = client.get("/api/synoptic-charts/manifest").json()["sources"][0]
    charts = {c["id"]: c for c in dwd["charts"]}
    assert charts["108"]["valid_time"] == "2026-09-18T12:00:00Z"
    assert charts["108"]["init_time"] == "2026-09-14T00:00:00Z"
    # No stamp on the analysis: its valid time is still the cycle.
    assert charts["ana"]["valid_time"] == "2026-09-14T18:00:00Z"
    assert charts["ana"]["init_time"] is None


# --- DWD fronts -------------------------------------------------------------


def test_dwd_fronts_index_and_lines(client, data_dir):
    from PIL import Image, ImageDraw

    cdir = dwd_charts.cycle_dir(data_dir, "2026-12-18T12Z")
    cdir.mkdir(parents=True)
    im = Image.new("RGB", (900, 700), (200, 200, 200))
    ImageDraw.Draw(im).line([(100, 300), (800, 300)], fill=(0, 0, 255), width=7)
    im.save(cdir / "ana.png")

    body = client.get("/api/synoptic-charts/dwd/fronts").json()
    assert [(t["run_cycle"], t["chart_id"]) for t in body["times"]] == [("2026-12-18T12Z", "ana")]
    assert "Deutscher Wetterdienst" in body["attribution_html"]

    resp = client.get("/api/synoptic-charts/dwd/2026-12-18T12Z/ana/fronts")
    assert resp.status_code == 200
    (feature,) = resp.json()["features"]
    assert feature["properties"]["kind"] == "cold"
    assert (cdir / "ana_fronts.geojson").exists()
    # Served with the source's name and plain-text credit (the 3D embed shows them, #1128).
    assert resp.json()["label"] == "DWD"
    assert resp.json()["attribution"] == "© Deutscher Wetterdienst (DWD), CC BY 4.0"


@pytest.mark.parametrize("path, status", [
    ("2026-12-18T12Z/036", 410), ("2026-12-18T12Z/nope", 400), ("..%2E/ana", 400),
])
def test_dwd_fronts_bad_requests(client, path, status):
    assert client.get(f"/api/synoptic-charts/dwd/{path}/fronts").status_code == status


def _met_office_front_chart(data_dir):
    from PIL import Image, ImageDraw

    cdir = metoffice_charts.cycle_dir(data_dir, _MO_CYCLE)
    cdir.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (800, 540), (100, 205, 228))
    ImageDraw.Draw(im).line([(300, 300), (500, 300)], fill=(0, 50, 254), width=2)
    im.save(cdir / "ana.gif")


def test_met_office_fronts_are_hidden_from_non_admins(client, data_dir):
    """Even when the lines are already saved beside the chart."""
    from weatherbrief.fetch import chart_fronts

    _met_office_front_chart(data_dir)
    assert chart_fronts.trace_missing(data_dir, "metoffice") == [f"{_MO_CYCLE}/ana"]
    for path in ("fronts", f"{_MO_CYCLE}/ana/fronts", "2026-01-01T00Z/ana/fronts", "nope/nope/fronts"):
        resp = client.get(f"/api/synoptic-charts/metoffice/{path}")
        assert resp.status_code == 404, path
        assert resp.json() == {"detail": "Unknown chart source"}


@pytest.mark.parametrize("admin, public", [(True, False), (False, True)])
def test_met_office_fronts_for_admins_or_once_public(client, data_dir, monkeypatch, admin, public):
    from weatherbrief.api import admin as admin_api

    _met_office_front_chart(data_dir)
    if admin:
        monkeypatch.setattr(admin_api, "is_admin_request", lambda request, db: True)
    if public:
        monkeypatch.setenv("METOFFICE_CHARTS_PUBLIC", "1")
    index = client.get("/api/synoptic-charts/metoffice/fronts").json()
    assert index["label"] == "Met Office" and index["admin_only"] is admin
    assert [t["chart_id"] for t in index["times"]] == ["ana"]
    resp = client.get(f"/api/synoptic-charts/metoffice/{_MO_CYCLE}/ana/fronts")
    assert resp.json()["features"][0]["properties"]["kind"] == "cold"
    assert resp.headers["cache-control"].startswith("private")


def test_sources_without_traced_fronts_are_404(client):
    for source in ("meteofrance", "nope"):
        assert client.get(f"/api/synoptic-charts/{source}/fronts").status_code == 404


def test_a_chart_that_cannot_be_traced_is_unavailable_not_an_error(client, data_dir, monkeypatch):
    from weatherbrief.fetch import chart_fronts

    _write(dwd_charts, data_dir, _DWD_CYCLE, "ana", _PNG)       # not a real image
    url = f"/api/synoptic-charts/dwd/{_DWD_CYCLE}/ana/fronts"
    assert client.get(url).status_code == 410
    monkeypatch.setattr(chart_fronts, "trace_chart_file", lambda *a: pytest.fail("tried again"))
    assert client.get(url).status_code == 410
