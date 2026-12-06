"""Profile settings: one resolver, three layers, overrides-only storage (#1059)."""

from __future__ import annotations

import copy
import json

import pytest

from weatherbrief.analysis.advisories.profile_defaults import (
    ENGINE_METHOD_DEFAULTS,
    code_defaults,
    materialize_template,
    read_resolved_settings,
    resolve_profile_settings,
    resolved_template_settings,
    template_seed_settings,
    template_settings,
    write_resolved_settings,
)
from weatherbrief.analysis.advisories.profile_sparsify import (
    build_param_defaults,
    migrate_profile_settings,
    prune_settings,
)
from weatherbrief.analysis.advisories.registry import get_catalog

PARAM_DEFAULTS = build_param_defaults(get_catalog())

TEMPLATE = {
    "cruise_altitude_ft": 5500,
    "flight_rules": "vfr_only",
    "advisories": {
        "enabled": {"ifr_feasibility": False},
        "params": {"vmc_cruise": {"extent_pct_amber": 5}},
        "aggregation": "worst",
    },
}


# --- code defaults ---------------------------------------------------------


def test_code_defaults_match_the_inline_fallbacks_they_replace():
    from weatherbrief.digest.llm_config import DEFAULT_GUIDANCE
    from weatherbrief.pipeline import DEFAULT_MODELS

    d = code_defaults()
    assert d["digest_guidance"] == DEFAULT_GUIDANCE
    assert set(d["models"]) == {m.value for m in DEFAULT_MODELS}
    assert d["gramet_enabled"] is True and d["llm_digest_enabled"] is True
    assert d["compute_alternates"] is True
    assert d["auto_front_detection"] is False and d["icing_severity_enhance"] is False
    assert (d["cruise_altitude_ft"], d["flight_ceiling_ft"]) == (8000, 18000)
    for k, v in ENGINE_METHOD_DEFAULTS.items():
        assert d[k] == v


# --- resolver --------------------------------------------------------------


def test_layers_code_then_template_then_stored():
    r = resolve_profile_settings({"cruise_altitude_ft": 7000}, None, template=TEMPLATE)
    v = r.values
    assert v["cruise_altitude_ft"] == 7000 and r.sources["cruise_altitude_ft"] == "stored"
    assert v["flight_rules"] == "vfr_only" and r.sources["flight_rules"] == "template"
    assert v["flight_ceiling_ft"] == 18000 and r.sources["flight_ceiling_ft"] == "code"
    assert v["advisories"]["aggregation"] == "worst"
    assert v["advisories"]["params"] == {"vmc_cruise": {"extent_pct_amber": 5}}


def test_no_template_skips_the_layer():
    v = resolve_profile_settings({}, None, template={}).values
    assert v["flight_rules"] == "vfr_ifr"
    assert v["advisories"]["aggregation"] == "majority"
    assert v["advisories"]["params"] == {}


def test_advisory_models_absent_means_follow_models():
    v = resolve_profile_settings({}, None, template={}).values
    assert v["advisory_models"] is None
    v = resolve_profile_settings({"advisory_models": ["ecmwf"]}, None, template={}).values
    assert v["advisory_models"] == ["ecmwf"]


def test_enabled_map_is_stored_only_never_from_template():
    v = resolve_profile_settings({}, None, template=TEMPLATE).values
    assert "enabled" not in v["advisories"]
    v = resolve_profile_settings({"advisories": {"enabled": {"fronts": False}}}, None, template=TEMPLATE).values
    assert v["advisories"]["enabled"] == {"fronts": False}


def test_stored_params_override_template_param_by_key():
    stored = {"advisories": {"params": {"vmc_cruise": {"extent_pct_red": 30}}}}
    v = resolve_profile_settings(stored, None, template=TEMPLATE).values
    assert v["advisories"]["params"]["vmc_cruise"] == {"extent_pct_amber": 5, "extent_pct_red": 30}


def test_real_templates_list_only_differences_and_no_advisory_models():
    from weatherbrief.storage.system_profiles import load_system_templates

    defaults = code_defaults()
    for tpl in load_system_templates():
        s = tpl["settings"]
        assert "advisory_models" not in s
        for key, val in s.items():
            if key in defaults:
                assert val != defaults[key], (tpl["key"], key)


def test_moving_a_template_default_reaches_untouched_profiles_only(monkeypatch):
    """Acceptance: a template edit reaches every profile that didn't override."""
    tpl = copy.deepcopy(TEMPLATE)
    untouched = resolve_profile_settings({}, "x", template=tpl).values
    overridden = resolve_profile_settings({"cruise_altitude_ft": 4500}, "x", template=tpl).values
    assert untouched["cruise_altitude_ft"] == 5500
    tpl["cruise_altitude_ft"] = 6500
    assert resolve_profile_settings({}, "x", template=tpl).values["cruise_altitude_ft"] == 6500
    assert resolve_profile_settings({"cruise_altitude_ft": 4500}, "x", template=tpl).values[
        "cruise_altitude_ft"] == overridden["cruise_altitude_ft"] == 4500


def test_moving_a_code_default_reaches_profiles_that_never_set_it(monkeypatch):
    from weatherbrief.analysis.advisories import profile_defaults

    monkeypatch.setitem(profile_defaults._SCALAR_DEFAULTS, "compute_alternates", False)
    assert resolve_profile_settings({}, None, template={}).values["compute_alternates"] is False
    assert resolve_profile_settings({"compute_alternates": True}, None, template={}).values[
        "compute_alternates"] is True


def test_template_key_reads_the_live_file():
    assert template_settings("vfr_only")["flight_rules"] == "vfr_only"
    assert resolve_profile_settings({}, "vfr_only").values["flight_rules"] == "vfr_only"
    assert template_settings("nope") == {} and template_settings(None) == {}


# --- template helpers --------------------------------------------------------


def test_seed_copies_only_the_enable_map():
    assert template_seed_settings(TEMPLATE) == {"advisories": {"enabled": {"ifr_feasibility": False}}}
    assert template_seed_settings({"cruise_altitude_ft": 5500}) == {}


def test_resolved_template_settings_are_complete():
    v = resolved_template_settings(TEMPLATE)
    assert v["cruise_altitude_ft"] == 5500 and v["models"] == code_defaults()["models"]
    assert v["advisories"]["enabled"] == {"ifr_feasibility": False}


def test_materialize_template_keeps_a_duplicate_grading_like_its_source():
    stored = {"cruise_altitude_ft": 7000, "advisories": {"enabled": {"x": True}}}
    copy_ = materialize_template(stored, TEMPLATE)
    src = resolve_profile_settings(stored, None, template=TEMPLATE).values
    dup = resolve_profile_settings(copy_, None, template={}).values
    assert src == dup


# --- server pruning ---------------------------------------------------------


def test_prune_drops_values_equal_to_template_or_code_default():
    stored = {
        "cruise_altitude_ft": 5500,       # template value
        "flight_ceiling_ft": 18000,       # code default
        "models": ["icon", "gfs", "ecmwf"],  # code default, other order
        "gramet_enabled": False,          # override
        "advisory_models": ["gfs", "ecmwf", "icon"],  # toggle: never pruned
        "interview": {"q": "a"},          # no default: kept
        "advisories": {
            "enabled": {"fronts": False},  # never pruned (#402)
            "params": {"vmc_cruise": {"extent_pct_amber": 5, "extent_pct_red": 30}},
            "aggregation": "worst",
        },
    }
    out, stats = prune_settings(stored, TEMPLATE, PARAM_DEFAULTS)
    assert out == {
        "gramet_enabled": False,
        "advisory_models": ["gfs", "ecmwf", "icon"],
        "interview": {"q": "a"},
        "advisories": {"enabled": {"fronts": False}, "params": {"vmc_cruise": {"extent_pct_red": 30}}},
    }
    assert set(stats.keys_deleted) == {"cruise_altitude_ft", "flight_ceiling_ft", "models"}
    assert stats.aggregation_deleted
    assert stored["cruise_altitude_ft"] == 5500  # pure


def test_prune_keeps_a_catalog_default_that_differs_from_the_template():
    """A pilot who set a templated param back to the catalog default keeps it."""
    catalog_default = PARAM_DEFAULTS[("vmc_cruise", "extent_pct_amber")]
    assert catalog_default != 5
    stored = {"advisories": {"params": {"vmc_cruise": {"extent_pct_amber": catalog_default}}}}
    out, _ = prune_settings(stored, TEMPLATE, PARAM_DEFAULTS)
    assert out["advisories"]["params"] == {"vmc_cruise": {"extent_pct_amber": catalog_default}}


def test_resaving_resolved_values_stores_nothing_new():
    """Acceptance: the form shows resolved values; saving them unchanged doesn't grow."""
    stored = {"advisories": {"enabled": {"cloud_top": True}}, "gramet_enabled": False}
    shown = resolve_profile_settings(stored, None, template=TEMPLATE).values
    sent = {k: v for k, v in shown.items() if v is not None}
    out, _ = prune_settings(sent, TEMPLATE, PARAM_DEFAULTS)
    assert out == stored


# --- migration rule -----------------------------------------------------------


def _effective(settings, template):
    """What grading reads, with catalog params filled in."""
    v = resolve_profile_settings(settings, None, template=template).values
    adv = v["advisories"]
    # Graded params only: a key the catalog doesn't declare is never read (the
    # VFR Only template still carries pre-#571 names, e.g. bkn_pct_amber).
    params: dict = {}
    for (aid, key), dflt in PARAM_DEFAULTS.items():
        params.setdefault(aid, {})[key] = adv["params"].get(aid, {}).get(key, dflt)
    models = v["advisory_models"] or v["models"]
    return {**{k: v[k] for k in code_defaults()}, "advisory_set": set(models),
            "models": set(v["models"]), "params": params,
            "aggregation": adv["aggregation"], "enabled": adv.get("enabled")}


def _old_effective(settings):
    return _effective(settings, {})


@pytest.mark.parametrize("stored, kind", [
    ({"models": ["gfs", "ecmwf", "icon"], "advisory_models": ["ecmwf", "gfs", "icon"]}, "equal"),
    ({"models": ["gfs", "ecmwf", "icon", "ukmo"], "advisory_models": ["gfs", "ecmwf", "icon"]}, "seed_subset"),
    ({"models": ["gfs", "ecmwf", "icon", "ukmo"], "advisory_models": ["ecmwf", "ukmo"]}, "custom_subset"),
    ({"models": ["gfs", "ecmwf"], "advisory_models": ["gfs", "ecmwf", "icon"]}, "other"),
    ({"advisory_models": []}, "empty"),
    ({}, None),
])
def test_advisory_models_classification(stored, kind):
    out = migrate_profile_settings(stored, {}, PARAM_DEFAULTS)
    assert out.advisory_models == kind
    assert ("advisory_models" in out.settings) == (kind in ("custom_subset", "other"))


def test_seed_subset_is_the_only_grading_change():
    stored = {"models": ["gfs", "ecmwf", "icon", "ukmo"], "advisory_models": ["gfs", "ecmwf", "icon"]}
    out = migrate_profile_settings(stored, {}, PARAM_DEFAULTS)
    assert out.grading_changes
    assert _effective(out.settings, {})["advisory_set"] == {"gfs", "ecmwf", "icon", "ukmo"}


def _prod_shaped_profiles():
    """Template-seeded, edited, partial and 079-pruned shapes seen in prod."""
    from weatherbrief.storage.system_profiles import load_system_templates

    # The pre-#1059 templates: full copies with the seed advisory models.
    old_templates = {
        "vfr_only": {"cruise_altitude_ft": 5500, "flight_ceiling_ft": 10000, "flight_rules": "vfr_only",
                     "models": ["gfs", "ecmwf", "icon"], "advisory_models": ["gfs", "ecmwf", "icon"],
                     "gramet_enabled": True, "llm_digest_enabled": True, "digest_guidance": "conservative",
                     "advisories": {"enabled": {"ifr_feasibility": False, "vfr_feasibility": True},
                                    "params": {"vmc_cruise": {"bkn_pct_amber": 5, "ovc_pct_red": 10},
                                               "vfr_feasibility": {"imc_pct_amber": 5, "imc_pct_red": 10}},
                                    "aggregation": "majority"}},
        "ifr_conservative": {"cruise_altitude_ft": 8000, "flight_ceiling_ft": 18000, "flight_rules": "vfr_ifr",
                             "models": ["gfs", "ecmwf", "icon"], "advisory_models": ["gfs", "ecmwf", "icon"],
                             "gramet_enabled": True, "llm_digest_enabled": True, "digest_guidance": "balanced",
                             "advisories": {"enabled": {"ifr_feasibility": True},
                                            "params": {"ifr_feasibility": {"min_dep_ceiling_ft": 600,
                                                                           "min_arr_ceiling_ft": 800}},
                                            "aggregation": "worst"}},
        "ifr_fiki": {"cruise_altitude_ft": 10000, "flight_ceiling_ft": 25000, "flight_rules": "vfr_ifr",
                     "models": ["gfs", "ecmwf", "icon"], "advisory_models": ["gfs", "ecmwf", "icon"],
                     "gramet_enabled": True, "llm_digest_enabled": True, "digest_guidance": "tolerant",
                     "advisories": {"enabled": {"ifr_feasibility": True}, "params": {},
                                    "aggregation": "majority"}},
    }
    assert {t["key"] for t in load_system_templates()} == set(old_templates)
    cases = []
    for key, tpl in old_templates.items():
        cases.append((key, copy.deepcopy(tpl)))
        edited = copy.deepcopy(tpl)
        edited["models"] = ["gfs", "ecmwf", "icon", "ukmo", "meteofrance"]
        edited["cruise_altitude_ft"] = 6500
        edited["advisories"]["aggregation"] = "majority"
        edited["advisories"]["params"].setdefault("airport_wind", {})["crosswind_red_kt"] = 22
        cases.append((key, edited))
        # A 079-pruned param: set back to the catalog default, so not stored.
        pruned = copy.deepcopy(tpl)
        for params in pruned["advisories"]["params"].values():
            params.clear()
        cases.append((key, pruned))
        cases.append((key, {"cruise_altitude_ft": 9000}))  # partial writer, no advisories
        cases.append((key, {}))
    cases.append((None, {"models": ["ecmwf"], "icing_method": "ogimet_dd",
                         "advisories": {"enabled": {"fronts": False}, "aggregation": "worst"}}))
    cases.append((None, {}))
    return cases


@pytest.mark.parametrize("template_key, stored", _prod_shaped_profiles())
def test_migration_keeps_grades_byte_identical(template_key, stored):
    """Acceptance: every profile but the seed subset resolves exactly as before."""
    tpl = template_settings(template_key)
    out = migrate_profile_settings(stored, tpl, PARAM_DEFAULTS)
    before = _old_effective(stored)
    after = _effective(out.settings, tpl)
    if out.grading_changes:
        before.pop("advisory_set"), after.pop("advisory_set")
    assert after == before
    # Stable under the server's own pruning: the next save keeps the pins.
    assert prune_settings(out.settings, tpl, PARAM_DEFAULTS)[0] == out.settings


def test_migration_shrinks_a_template_copy_to_its_enable_map():
    stored = {"cruise_altitude_ft": 10000, "flight_ceiling_ft": 25000, "flight_rules": "vfr_ifr",
              "models": ["gfs", "ecmwf", "icon"], "advisory_models": ["gfs", "ecmwf", "icon"],
              "gramet_enabled": True, "llm_digest_enabled": True, "digest_guidance": "tolerant",
              "advisories": {"enabled": {"ifr_feasibility": True}, "params": {}, "aggregation": "majority"}}
    out = migrate_profile_settings(stored, template_settings("ifr_fiki"), PARAM_DEFAULTS)
    assert out.settings == {"advisories": {"enabled": {"ifr_feasibility": True}}}


# --- pack record ---------------------------------------------------------------


def test_resolved_settings_round_trip(tmp_path):
    r = resolve_profile_settings({"icing_method": "ogimet_dd"}, "vfr_only")
    write_resolved_settings(tmp_path, r, profile_id=7)
    rec = read_resolved_settings(tmp_path)
    assert rec["values"]["icing_method"] == "ogimet_dd"
    assert rec["values"]["flight_rules"] == "vfr_only"
    assert rec["profile_id"] == 7 and rec["template_key"] == "vfr_only"
    assert rec["template_hash"] and len(rec["template_hash"]) == 16
    assert json.loads((tmp_path / "resolved_settings.json").read_text())["schema"] == 1
    assert read_resolved_settings(tmp_path / "missing") is None


def test_eval_rerun_reads_the_pack_record(tmp_path):
    from weatherbrief.eval_workbench.rerun import pack_profile_kwargs

    assert pack_profile_kwargs(tmp_path) == {}
    stored = {"icing_method": "ogimet_dd",
              "advisories": {"enabled": {"fronts": False}, "params": {"airport_wind": {"crosswind_red_kt": 22}}}}
    write_resolved_settings(tmp_path, resolve_profile_settings(stored, None, template={}))
    kw = pack_profile_kwargs(tmp_path)
    assert kw["icing_method"] == "ogimet_dd"
    assert kw["cloud_source"] == ENGINE_METHOD_DEFAULTS["cloud_source"]
    assert kw["advisory_enabled"] == {"fronts": False}
    assert kw["user_params"] == {"airport_wind": {"crosswind_red_kt": 22}}
    assert "fronts" not in kw["enabled_ids"]
