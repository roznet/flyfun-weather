"""SFIP ``WB_SFIP=paper``: Belo-Pereira (2015) formulation (#1049, §93).

Expected values come from the paper (eq. 3, Fig. 4, Tables 3 and 7): paper mode
uses the paper's own M_T and M_RH (``membership_temperature_paper``,
``membership_rh_paper``); legacy keeps ours.
"""

import logging

import pytest

from weatherbrief.analysis.sounding import sfip
from weatherbrief.analysis.sounding.sfip import (
    assess_sfip_zones,
    compute_sfip_level,
    membership_clw_paper,
    membership_rh_paper,
    membership_temperature_paper,
    membership_vv_paper,
    paper_formulation,
    sfip_mode,
    sfip_to_risk,
)
from weatherbrief.models import DerivedLevel, EnhancedCloudLayer, IcingRisk


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(sfip.SFIP_MODE_ENV, raising=False)
    sfip._warned_sfip_modes.clear()


def _level(mode, *, t=-8.0, rh=98.0, dd=0.3, clw=0.05, icmr=None, omega=-0.2, alt=None):
    return compute_sfip_level(
        temperature_c=t, rh_pct=rh, dewpoint_depression_c=dd,
        clw_g_kg=clw, icmr_g_kg=icmr, omega_pa_s=omega,
        cloud_cover_at_band=90.0, mode=mode, altitude_ft=alt,
    )


# ── the paper's M_T and M_RH (Fig. 4) ────────────────────────────────


@pytest.mark.parametrize("t, above, low", [
    (1.0, 0.0, 0.0), (0.8, 0.0, 0.0), (0.4, 0.1, 0.5), (0.0, 0.2, 1.0),
    (-2.25, 0.6, 1.0), (-4.5, 1.0, 1.0), (-12.0, 1.0, 1.0),
    (-20.0, 0.5, 0.5), (-28.0, 0.0, 0.0),
])
def test_paper_temperature_curve(t, above, low):
    assert membership_temperature_paper(t, 8000.0) == pytest.approx(above)
    assert membership_temperature_paper(t) == pytest.approx(above)  # unknown altitude: above FL50
    assert membership_temperature_paper(t, 3000.0) == pytest.approx(low)


@pytest.mark.parametrize("rh, above, low", [
    (60.0, 0.0, 0.0), (80.0, 0.37, 0.37), (85.0, 0.53, 0.53), (90.0, 0.75, 0.75),
    (95.0, 1.0, 0.75 + 0.25 * 5 / 7), (97.0, 1.0, 1.0), (100.0, 1.0, 1.0),
])
def test_paper_rh_curve(rh, above, low):
    assert membership_rh_paper(rh, 8000.0) == pytest.approx(above)
    assert membership_rh_paper(rh, 3000.0) == pytest.approx(low)


def test_paper_scores_near_freezing_below_fl50_only():
    # -0.5 °C, saturated, CLW 0.1, ω -0.2: M_T 1 at 3,000 ft, 0.29 at 8,000 ft.
    low = _level("paper", t=-0.5, rh=100.0, clw=0.1, alt=3000.0)
    high = _level("paper", t=-0.5, rh=100.0, clw=0.1, alt=8000.0)
    assert low[2] == "MODERATE"  # 0.35 + 0.08 + 0.1125 = 0.5425
    assert high[2] == "NONE"
    assert _level("legacy", t=-0.5, rh=100.0, clw=0.1, alt=3000.0)[1] == _level(
        "legacy", t=-0.5, rh=100.0, clw=0.1, alt=8000.0)[1]  # legacy ignores altitude


def test_paper_range_reaches_above_zero_and_below_minus_25():
    assert _level("paper", t=0.4, rh=100.0, clw=0.2, alt=3000.0)[1] > 0
    assert _level("paper", t=-26.0, rh=100.0, clw=0.4, omega=-1.0)[1] > 0
    assert _level("legacy", t=0.4, rh=100.0, clw=0.2)[1] == 0
    assert _level("legacy", t=-26.0, rh=100.0, clw=0.4, omega=-1.0)[1] == 0


# ── the switch ───────────────────────────────────────────────────────


def test_mode_defaults_to_paper(monkeypatch):
    # #1154: paper is the code default, no .env needed.
    monkeypatch.delenv(sfip.SFIP_MODE_ENV, raising=False)
    assert sfip_mode() == "paper"


def test_mode_reads_env(monkeypatch):
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, " Legacy ")
    assert sfip_mode() == "legacy"
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, " Paper ")
    assert sfip_mode() == "paper"


def test_unknown_mode_warns_once_and_is_paper(monkeypatch, caplog):
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, "bogus")
    with caplog.at_level(logging.WARNING):
        assert sfip_mode() == "paper"
        assert sfip_mode() == "paper"
    assert sum("bogus" in r.message for r in caplog.records) == 1


def test_env_selects_formulation(monkeypatch):
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, "legacy")
    legacy = _level(None)
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, "paper")
    paper = _level(None)
    assert paper == _level("paper")
    assert legacy == _level("legacy")
    assert paper[1] < legacy[1]


# ── membership curves (Fig. 4c, 4d) ──────────────────────────────────


@pytest.mark.parametrize("clw, expected", [
    (-0.01, 0.0), (0.0, 0.0), (0.01, 0.025), (0.1, 0.25), (0.2, 0.5),
    (0.4, 1.0), (0.6, 1.0),
])
def test_clw_paper_linear_to_04(clw, expected):
    assert membership_clw_paper(clw) == pytest.approx(expected)


@pytest.mark.parametrize("omega, expected", [
    (None, 0.0), (-2.0, 1.0), (-0.5, 1.0), (-0.25, 0.5), (0.0, 0.0),
    (0.5, -0.2), (1.0, -0.4), (3.0, -0.4),
])
def test_vv_paper_curve(omega, expected):
    assert membership_vv_paper(omega) == pytest.approx(expected)


@pytest.mark.parametrize("variant, form", [
    ("full", "sfipo"), ("full_no_vv", "sfipo"), ("interp", "sfipo"),
    ("interp_no_vv", "sfipo"), ("proxy", "sfip2"), ("proxy_no_vv", "sfip2"),
])
def test_paper_formulation(variant, form):
    assert paper_formulation(variant) == form


# ── thresholds (Table 7) ─────────────────────────────────────────────


@pytest.mark.parametrize("value, risk", [
    (24.9, IcingRisk.NONE), (25.0, IcingRisk.LIGHT), (34.9, IcingRisk.LIGHT),
    (35.0, IcingRisk.MODERATE), (54.9, IcingRisk.MODERATE), (55.0, IcingRisk.SEVERE),
])
def test_sfipo_thresholds(value, risk):
    assert sfip_to_risk(value, variant="full", mode="paper") == risk


@pytest.mark.parametrize("value, risk", [
    (44.9, IcingRisk.NONE), (45.0, IcingRisk.LIGHT), (79.9, IcingRisk.LIGHT),
    (80.0, IcingRisk.MODERATE), (100.0, IcingRisk.MODERATE),
])
def test_sfip2_thresholds_capped_at_moderate(value, risk):
    assert sfip_to_risk(value, variant="proxy", mode="paper") == risk


def test_legacy_thresholds_unchanged():
    assert sfip_to_risk(15.0, mode="legacy") == IcingRisk.LIGHT
    assert sfip_to_risk(30.0, mode="legacy") == IcingRisk.MODERATE
    assert sfip_to_risk(55.0, mode="legacy") == IcingRisk.SEVERE


# ── worked examples from the review ──────────────────────────────────


def test_stratiform_deck_moderate_not_severe():
    # paper: M_T(-8)=1, M_RH(98)=1, M_ω(-0.2)=0.4, M_CLW(0.05)=0.125
    #   0.35 + 0.20*0.4 + 0.45*0.125 = 0.48625
    # legacy (our M_RH(98)=0.96): 0.35 + 0.15*0.96 + 0.35*0.7 = 0.739
    _, paper100, paper_sev, _ = _level("paper")
    _, legacy100, legacy_sev, _ = _level("legacy")
    assert paper100 == pytest.approx(48.6, abs=0.1)
    assert paper_sev == "MODERATE"
    assert legacy100 == pytest.approx(73.9, abs=0.1)
    assert legacy_sev == "SEVERE"


def test_wet_frontal_cloud_still_severe():
    # M_RH(100)=1, M_ω(-0.6)=1, M_CLW(0.2)=0.5: 0.35 + 0.20 + 0.225 = 0.775
    _, v, sev, _ = _level("paper", t=-5.0, rh=100.0, clw=0.2, omega=-0.6)
    assert v == pytest.approx(77.5, abs=0.1)
    assert sev == "SEVERE"


def test_subsidence_lowers_the_score():
    _, still, _, _ = _level("paper", omega=0.0)
    _, sinking, _, _ = _level("paper", omega=0.5)
    assert sinking < still


def test_temperature_multiplies_everything():
    # Paper M_T(-20) = 0.5 halves a level that is otherwise 1.0; M_T(-27) = 1/16.
    _, v, sev, _ = _level("paper", t=-20.0, rh=100.0, clw=0.4, omega=-1.0)
    assert v == pytest.approx(50.0, abs=0.1)
    assert sev == "MODERATE"
    _, v, sev, _ = _level("paper", t=-27.0, rh=100.0, clw=0.4, omega=-1.0)
    assert v == pytest.approx(6.2, abs=0.1)
    assert sev == "NONE"


def test_no_omega_is_neutral_not_reweighted():
    _, no_vv, _, variant = _level("paper", omega=None)
    _, still, _, _ = _level("paper", omega=0.0)
    assert variant == "full_no_vv"
    assert no_vv == still


def test_saturated_without_omega_not_severe():
    # The paper's SFIP4 would give 0.55 here (SEVERE at 0.50); SFIPO with a
    # neutral ω term gives 0.35 + 0.45*0.025 = 0.361: MODERATE.
    _, v, sev, _ = _level("paper", rh=100.0, clw=0.01, omega=None)
    assert v == pytest.approx(36.1, abs=0.1)
    assert sev == "MODERATE"


def test_glaciation_still_reduces_clw():
    _, wet, _, _ = _level("paper", clw=0.1)
    _, icy, _, _ = _level("paper", clw=0.1, icmr=0.3)
    assert icy < wet


def test_clw_zero_still_none():
    assert _level("paper", clw=0.0)[2] == "NONE"


def test_proxy_saturated_capped_at_moderate():
    # SFIP2 = M_T * M_RH = 1 * 1 (paper M_RH saturates at 95 %)
    _, v, sev, variant = _level("paper", rh=99.0, clw=None, omega=None)
    assert variant == "proxy_no_vv"
    assert v == pytest.approx(100.0, abs=0.1)
    assert sev == "MODERATE"
    assert _level("legacy", rh=99.0, clw=None, omega=None)[2] == "SEVERE"


# ── zones carry the paper grade ──────────────────────────────────────


def test_zone_risk_follows_paper_mode(monkeypatch):
    def levels():
        return [
            DerivedLevel(
                pressure_hpa=p, altitude_ft=alt, temperature_c=-8.0,
                relative_humidity_pct=98.0, dewpoint_depression_c=0.3,
                cloud_liquid_water_g_kg=0.05, omega_pa_s=-0.2,
            )
            for p, alt in ((750, 8000.0), (700, 10000.0))
        ]
    clouds = [EnhancedCloudLayer(base_ft=7000, top_ft=11000, coverage="ovc")]

    monkeypatch.setenv(sfip.SFIP_MODE_ENV, "legacy")
    legacy = assess_sfip_zones(levels(), nwp_cloud_layers=clouds)
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, "paper")
    paper_levels = levels()
    paper = assess_sfip_zones(paper_levels, nwp_cloud_layers=clouds)

    assert [z.risk for z in legacy] == [IcingRisk.SEVERE]
    assert [z.risk for z in paper] == [IcingRisk.MODERATE]
    assert paper_levels[0].sfip_severity == "MODERATE"

    # An explicit mode wins over the environment.
    assert [z.risk for z in assess_sfip_zones(levels(), nwp_cloud_layers=clouds, mode="legacy")] == [
        IcingRisk.SEVERE
    ]


def test_paper_value_needs_clw_for_sfipo():
    with pytest.raises(ValueError):
        sfip._paper_value(1.0, 1.0, None, None, -0.2, -8.0, "full")


# ── the Mac replay script's per-sounding step ────────────────────────


def test_replay_script_scores_both_modes(monkeypatch):
    import importlib.util
    from pathlib import Path

    from weatherbrief.models import SoundingAnalysis

    path = Path(__file__).resolve().parent.parent / "scripts" / "sfip_replay_compare.py"
    spec = importlib.util.spec_from_file_location("sfip_replay_compare", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sounding = SoundingAnalysis(
        derived_levels=[
            DerivedLevel(
                pressure_hpa=p, altitude_ft=alt, temperature_c=-8.0,
                relative_humidity_pct=98.0, dewpoint_depression_c=0.3,
                cloud_liquid_water_g_kg=0.05, omega_pa_s=-0.2,
            )
            for p, alt in ((750, 8000.0), (700, 10000.0))
        ],
        nwp_cloud_layers=[EnhancedCloudLayer(base_ft=7000, top_ft=11000, coverage="ovc")],
    )
    monkeypatch.setenv(sfip.SFIP_MODE_ENV, "paper")  # the explicit mode must win
    legacy_grades, legacy_zones = mod.run_sounding(sounding, "legacy")
    paper_grades, paper_zones = mod.run_sounding(sounding, "paper")

    assert [g for g, _ in legacy_grades] == ["severe", "severe"]
    assert [g for g, _ in paper_grades] == ["moderate", "moderate"]
    assert mod.worst(legacy_zones, 9000, 11000) == "severe"
    assert mod.worst(paper_zones, 9000, 11000) == "moderate"
    assert mod.worst(paper_zones, 20000, 22000) == "none"
    # The stored sounding itself is not touched.
    assert sounding.derived_levels[0].sfip_severity is None
