"""Ice pellets build the warm-nose SLD zone too (#1175 item 7).

``detect_warm_nose`` calls a profile ice pellets when 3 or more cold levels
sit below the nose, whatever their depth. The same column therefore reads
"ice pellets" on 25 hPa levels and "freezing rain" on coarse ones, and only
freezing rain used to build a zone (0 zones in 57k reports, #1000).
"""

from __future__ import annotations

from weatherbrief.analysis.sounding.precipitation import assess_precipitation
from weatherbrief.analysis.sounding.sld import assess_sld_zones
from datetime import datetime

from weatherbrief.models import DerivedLevel, HourlyForecast, PrecipPhase

_RAINING = HourlyForecast(time=datetime(2026, 1, 20, 9), precipitation_mm=1.0)


def _profile(pressures: list[int]) -> list[DerivedLevel]:
    """One column: cold surface layer to ~2,500 ft, warm nose to ~10,000 ft."""
    alt = {1000: 300, 975: 1000, 950: 1700, 925: 2500, 900: 3200, 875: 4000,
           850: 4800, 825: 5600, 800: 6400, 775: 7200, 750: 8000, 700: 9900,
           600: 13800}

    def tw(a: float) -> float:
        if a < 2800:
            return -3.0
        if a < 10500:
            return 2.0
        return -4.0

    return [
        DerivedLevel(pressure_hpa=p, altitude_ft=alt[p], wet_bulb_c=tw(alt[p]),
                     temperature_c=tw(alt[p]))
        for p in pressures
    ]


_FINE = [1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 700, 600]
_COARSE = [1000, 925, 850, 700, 600]


def _zones(levels):
    precip = assess_precipitation(levels, [], hourly=_RAINING)
    return precip, assess_sld_zones(levels, precipitation=precip)


def test_fine_levels_read_ice_pellets_and_build_a_zone():
    precip, zones = _zones(_profile(_FINE))
    assert precip.surface_phase == PrecipPhase.ICE_PELLETS
    assert not precip.freezing_rain_risk
    assert [z.mechanism for z in zones] == ["warm_nose"]


def test_coarse_levels_read_freezing_rain_and_build_a_zone():
    precip, zones = _zones(_profile(_COARSE))
    assert precip.freezing_rain_risk
    assert [z.mechanism for z in zones] == ["warm_nose"]


def test_both_zones_span_the_cold_layer_under_the_nose():
    _, fine = _zones(_profile(_FINE))
    _, coarse = _zones(_profile(_COARSE))
    assert fine[0].base_ft == coarse[0].base_ft == 300
    assert fine[0].top_ft == 3200
    assert coarse[0].top_ft == 4800  # the coarse column finds the nose one level up
