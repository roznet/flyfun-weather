"""Every profile-setting default, and the one resolver that layers them (#1059).

A flight profile stores only what the pilot deliberately overrode. Everything
else follows a default that can move later and reach every profile that never
overrode it. This module grows :mod:`engine_methods` (#403, which did this for
the three grading methods only) into a declaration for **every** key, and adds
the resolver all readers go through.

Three layers, later wins:

1. **code defaults**: :data:`PROFILE_CODE_DEFAULTS` (+ the advisory
   aggregation default; advisory params default to the catalog, merged by
   ``evaluate_all`` as before);
2. **template**: the ``system_template_key`` entry of
   ``configs/system_profiles.json``, a *live* link. Templates list only what
   differs from the code defaults. Profiles with no template skip this layer;
3. **stored overrides**: the profile's ``settings_json``.

Two keys do not follow the simple "later wins" rule:

* ``advisory_models``: no default. Absent means "grade advisories on every
  briefing model"; present (even equal to ``models``) is the settings-page
  toggle "Use a different set of models for advisories". It is never pruned.
* ``advisories.enabled``: passed through from the stored profile only. Enable
  flags are out of scope for the live link (``fronts: false`` equals the
  catalog default yet is a real opt-out, #402), so seeding a profile from a
  template still copies the template's enable map once.

Pure and DB-free so the API, the pipeline, the migration and tests share it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from weatherbrief.analysis.advisories.engine_methods import ENGINE_METHOD_DEFAULTS

#: Default briefing models: the model slots flagged ``default`` in
#: ``fetch/variables.MODEL_ENDPOINTS`` (resolved lazily, see
#: :func:`code_defaults`). Kept here as the literal the tests pin it against.
_DEFAULT_MODELS_FALLBACK = ["ecmwf", "gfs", "icon"]

#: Code defaults for every scalar / list profile key. Inline fallbacks such as
#: ``settings.get("gramet_enabled", True)`` used to carry these; they now live
#: here once. ``digest_guidance`` mirrors ``digest/llm_config.DEFAULT_GUIDANCE``
#: (a test pins the two; importing it would pull LangChain into every reader).
_SCALAR_DEFAULTS: dict[str, Any] = {
    "cruise_altitude_ft": 8000,
    "flight_ceiling_ft": 18000,
    "flight_rules": "vfr_ifr",
    "gramet_enabled": True,
    "llm_digest_enabled": True,
    "icing_severity_enhance": False,
    "auto_front_detection": True,
    "compute_alternates": True,
    "digest_guidance": "balanced",
    # Grade en-route cloud and icing on the 30 km corridor (#1138). Opt-in.
    "corridor_grading": False,
    **ENGINE_METHOD_DEFAULTS,
}

#: Advisory aggregation when neither template nor profile sets one.
ADVISORY_AGGREGATION_DEFAULT = "majority"

#: Keys compared as sets, not lists: the order the pilot ticked models in does
#: not change what is fetched or graded.
_SET_KEYS = frozenset({"models", "advisory_models"})

#: Keys the resolver never fills from a default (absence carries meaning).
NO_DEFAULT_KEYS = frozenset({"advisory_models"})


def code_defaults() -> dict[str, Any]:
    """A fresh copy of the code-default layer (every defaulted key)."""
    out = dict(_SCALAR_DEFAULTS)
    out["models"] = list(_default_models())
    return out


@lru_cache(maxsize=1)
def _default_models() -> tuple[str, ...]:
    try:
        from weatherbrief.fetch.variables import MODEL_ENDPOINTS
    except Exception:  # pragma: no cover - import guard for minimal envs
        return tuple(_DEFAULT_MODELS_FALLBACK)
    return tuple(k for k, v in MODEL_ENDPOINTS.items() if v.default)


def template_settings(template_key: str | None) -> dict[str, Any]:
    """The template layer for ``template_key`` ({} for none / unknown)."""
    if not template_key:
        return {}
    from weatherbrief.storage.system_profiles import get_system_template

    tpl = get_system_template(template_key)
    if not tpl:
        return {}
    settings = tpl.get("settings")
    return settings if isinstance(settings, dict) else {}


def values_equal(key: str, a: Any, b: Any) -> bool:
    """Equality used for pruning: model lists compare as sets."""
    if key in _SET_KEYS and isinstance(a, list) and isinstance(b, list):
        return set(a) == set(b)
    return a == b


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


@dataclass
class ResolvedSettings:
    """A profile's settings after the three layers, plus where each came from.

    ``values`` is a plain dict with the same shape as stored settings, so every
    reader keeps its ``settings.get(...)`` calls. ``sources`` maps each
    top-level key (and ``advisories.aggregation`` /
    ``advisories.params.<id>.<key>``) to ``"code"``, ``"template"`` or
    ``"stored"``.
    """

    values: dict[str, Any]
    sources: dict[str, str] = field(default_factory=dict)
    template_key: str | None = None

    def record(self, **provenance: Any) -> dict[str, Any]:
        """The ``resolved_settings.json`` body for a briefing pack."""
        return {
            "schema": 1,
            "values": self.values,
            "sources": self.sources,
            "template_key": self.template_key,
            "template_hash": templates_file_hash(),
            "code_commit": code_commit(),
            **provenance,
        }


def resolve_profile_settings(
    stored: dict[str, Any] | None,
    template_key: str | None,
    *,
    template: dict[str, Any] | None = None,
) -> ResolvedSettings:
    """Layer code defaults → template → stored overrides.

    ``template`` overrides the lookup of ``template_key`` (the migration passes
    ``{}`` to reproduce the pre-#1059 "no template layer" semantics).
    """
    stored = stored if isinstance(stored, dict) else {}
    tpl = template if template is not None else template_settings(template_key)

    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for key, dflt in code_defaults().items():
        values[key] = copy.deepcopy(dflt)
        sources[key] = "code"
    for layer_name, layer in (("template", tpl), ("stored", stored)):
        for key, val in layer.items():
            if key == "advisories":
                continue
            if layer_name == "template" and key in NO_DEFAULT_KEYS:
                continue  # a template never sets the advisory-models toggle
            if val is None:
                continue
            values[key] = copy.deepcopy(val)
            sources[key] = layer_name

    values["advisories"] = _resolve_advisories(tpl.get("advisories"), stored.get("advisories"), sources)
    values.setdefault("advisory_models", None)
    if values["advisory_models"] is None:
        sources.pop("advisory_models", None)
    return ResolvedSettings(values=values, sources=sources, template_key=template_key or None)


def _resolve_advisories(tpl_adv: Any, stored_adv: Any, sources: dict[str, str]) -> dict[str, Any]:
    tpl_adv = tpl_adv if isinstance(tpl_adv, dict) else {}
    stored_adv = stored_adv if isinstance(stored_adv, dict) else {}

    out: dict[str, Any] = {}
    # Enable flags: stored only (see module docstring).
    if stored_adv.get("enabled") is not None:
        out["enabled"] = copy.deepcopy(stored_adv["enabled"])

    aggregation = ADVISORY_AGGREGATION_DEFAULT
    sources["advisories.aggregation"] = "code"
    for name, layer in (("template", tpl_adv), ("stored", stored_adv)):
        if layer.get("aggregation"):
            aggregation = layer["aggregation"]
            sources["advisories.aggregation"] = name
    out["aggregation"] = aggregation

    params: dict[str, dict[str, Any]] = {}
    for name, layer in (("template", tpl_adv), ("stored", stored_adv)):
        layer_params = layer.get("params")
        if not isinstance(layer_params, dict):
            continue
        for adv_id, adv_params in layer_params.items():
            if not isinstance(adv_params, dict):
                continue
            for key, val in adv_params.items():
                params.setdefault(adv_id, {})[key] = val
                sources[f"advisories.params.{adv_id}.{key}"] = name
    out["params"] = params

    # Anything else stored under advisories (unknown / future keys) rides along.
    for key, val in stored_adv.items():
        if key not in ("enabled", "aggregation", "params"):
            out[key] = copy.deepcopy(val)
    return out


def layer_default(key: str, template: dict[str, Any]) -> Any:
    """What ``key`` resolves to when the profile does not store it."""
    if key in template and key not in NO_DEFAULT_KEYS and template[key] is not None:
        return template[key]
    return code_defaults().get(key)


# ---------------------------------------------------------------------------
# Template helpers
# ---------------------------------------------------------------------------


def template_seed_settings(template: dict[str, Any]) -> dict[str, Any]:
    """Stored settings for a profile freshly seeded (or reset) from a template.

    Only the enable map is copied: it is outside the live link. Everything else
    follows the template.
    """
    enabled = (template.get("advisories") or {}).get("enabled")
    if isinstance(enabled, dict) and enabled:
        return {"advisories": {"enabled": copy.deepcopy(enabled)}}
    return {}


def materialize_template(stored: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    """``stored`` with the template layer written in, for a profile that loses
    its template link (duplicate): the copy grades the same as its source."""
    out = copy.deepcopy(stored)
    for key, val in template.items():
        if key == "advisories" or key in NO_DEFAULT_KEYS or val is None:
            continue
        out.setdefault(key, copy.deepcopy(val))
    tpl_adv = template.get("advisories") or {}
    if tpl_adv:
        adv = out.setdefault("advisories", {})
        if tpl_adv.get("aggregation") and not adv.get("aggregation"):
            adv["aggregation"] = tpl_adv["aggregation"]
        tpl_params = tpl_adv.get("params") or {}
        if tpl_params:
            params = adv.setdefault("params", {})
            for adv_id, adv_params in tpl_params.items():
                if isinstance(adv_params, dict):
                    slot = params.setdefault(adv_id, {})
                    for k, v in adv_params.items():
                        slot.setdefault(k, v)
        if tpl_adv.get("enabled") and adv.get("enabled") is None:
            adv["enabled"] = copy.deepcopy(tpl_adv["enabled"])
    return out


def resolved_template_settings(template: dict[str, Any]) -> dict[str, Any]:
    """A template's full effective settings (code defaults + template), for
    clients that show what a template means."""
    return resolve_profile_settings(template_seed_settings(template), None, template=template).values


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


def templates_file_hash() -> str | None:
    """sha256 (first 16 hex) of the templates file, or None if unreadable."""
    from weatherbrief.storage.system_profiles import _templates_path

    try:
        data = Path(_templates_path()).read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()[:16]


@lru_cache(maxsize=1)
def code_commit() -> str | None:
    """The deployed code commit: ``WB_GIT_COMMIT`` when set, else ``git
    rev-parse`` of the source tree, else None (a Docker image carries no .git)."""
    env = os.environ.get("WB_GIT_COMMIT")
    if env:
        return env.strip() or None
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and sha else None


RESOLVED_SETTINGS_FILENAME = "resolved_settings.json"


def write_resolved_settings(pack_dir: Path, resolved: ResolvedSettings, **provenance: Any) -> None:
    """Write ``resolved_settings.json`` into a pack directory."""
    path = Path(pack_dir) / RESOLVED_SETTINGS_FILENAME
    path.write_text(json.dumps(resolved.record(**provenance), indent=1, sort_keys=True), encoding="utf-8")


def read_resolved_settings(pack_dir: Path) -> dict[str, Any] | None:
    """The pack's resolved settings record, or None (packs before #1059)."""
    path = Path(pack_dir) / RESOLVED_SETTINGS_FILENAME
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None
