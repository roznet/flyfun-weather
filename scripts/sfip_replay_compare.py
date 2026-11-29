#!/usr/bin/env python3
"""Replay SFIP on stored briefings, legacy vs paper formulation, side by side (#1049).

For every pack, every route point and every model, re-runs ``assess_sfip_zones``
on the stored sounding (levels, DD and NWP cloud layers, cloud cover) once with
``WB_SFIP=legacy`` and once with ``WB_SFIP=paper``, and prints:

1. per model, the grade of every scored in-cloud supercooled level;
2. per model, the worst SFIP grade per route point, over the column and within
   ``--band`` ft of cruise (what an ``sfip_nwp`` profile's card reads);
3. the packs whose worst cruise-band grade changes, worst drop first.

Nothing is written. ``route_analyses.json`` is stored without its per-level
data, so each pack's soundings are rebuilt in memory from its stored
``cross_section`` (``run_analysis_from_pack``, no re-fetch, the same step the
workbench's ``--deep`` re-run uses), then SFIP is scored on those levels under
each formulation. Packs without ``cross_section`` / ``route_points`` (stripped
from prod after ~30 days) are skipped: pull them fresh.

Usage:
    source venv/bin/activate
    python scripts/sfip_replay_compare.py                       # eval corpus
    python scripts/sfip_replay_compare.py --area staging
    python scripts/sfip_replay_compare.py --dir "$DATA_DIR/flights"   # any tree
    python scripts/sfip_replay_compare.py --model ecmwf --changes 40
"""

from __future__ import annotations

import argparse
import os
from collections import Counter, defaultdict
from pathlib import Path

from weatherbrief.envfiles import load_env

load_env(Path(__file__).resolve().parent.parent)

from weatherbrief.analysis.sounding import sfip  # noqa: E402
from weatherbrief.eval_workbench import corpus  # noqa: E402
from weatherbrief.models import IcingRisk  # noqa: E402
from weatherbrief.eval_workbench.situations import load_snapshot_from_pack  # noqa: E402
from weatherbrief.tasks.analyze import run_analysis_from_pack  # noqa: E402

GRADES = ("none", "light", "moderate", "severe")
MODES = sfip.SFIP_MODES  # ("legacy", "paper")


def pack_dirs(args) -> list[tuple[str, Path]]:
    if args.dir:
        out = []
        for root in args.dir:
            for p in sorted(Path(root).rglob("route_points.json")):
                out.append((str(p.parent.relative_to(root)), p.parent))
        return out
    return [
        (p.corpus_id, corpus.pack_path(p.corpus_id, args.area))
        for p in corpus.list_corpus(args.area)
    ]


def rebuild_analyses(pack_dir: Path):
    """The pack's route analyses with derived levels, recomputed in memory."""
    snap = load_snapshot_from_pack(pack_dir)
    if snap is None:
        raise RuntimeError("no snapshot")
    analysis = run_analysis_from_pack(pack_dir, snap.route, snap.departure_time)
    if analysis.route_analyses_manifest is None:
        raise RuntimeError("no analyses (missing cross_section?)")
    return analysis.route_analyses_manifest


def run_sounding(sounding, mode: str):
    """(level grades, zones) for one stored sounding under one formulation."""
    os.environ[sfip.SFIP_MODE_ENV] = mode
    levels = [lv.model_copy() for lv in sounding.derived_levels]
    zones = sfip.assess_sfip_zones(
        levels,
        dd_cloud_layers=sounding.dd_cloud_layers or sounding.cloud_layers,
        nwp_cloud_layers=sounding.nwp_cloud_layers or [],
        nwp_cloud_low_pct=sounding.cloud_cover_low_pct,
        nwp_cloud_mid_pct=sounding.cloud_cover_mid_pct,
        nwp_cloud_high_pct=sounding.cloud_cover_high_pct,
        nwp_cloud_diagnostics=sounding.nwp_cloud_diagnostics,
    )
    grades = [
        ((lv.sfip_severity or "NONE").lower(), lv.sfip_variant or "?")
        for lv in levels
        if lv.sfip_variant is not None
        and lv.temperature_c is not None and -25.0 <= lv.temperature_c < 0.0
    ]
    return grades, zones


def worst(zones, lo: float | None = None, hi: float | None = None) -> str:
    best = IcingRisk.NONE
    for z in zones:
        if lo is not None and (z.top_ft < lo or z.base_ft > hi):
            continue
        if GRADES.index(z.risk.value) > GRADES.index(best.value):
            best = z.risk
    return best.value


def pct_row(counter: Counter) -> str:
    n = sum(counter.values()) or 1
    return "  ".join(f"{g[:3].upper()} {100 * counter[g] / n:5.1f}%" for g in GRADES) + f"   (n={sum(counter.values())})"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--area", choices=("staging", "corpus"), default="corpus")
    ap.add_argument("--dir", action="append", help="Replay every route_analyses.json under this tree")
    ap.add_argument("--model", help="Only this model (ecmwf, gfs, icon, ...)")
    ap.add_argument("--band", type=float, default=1000.0, help="Cruise band half-width, ft")
    ap.add_argument("--changes", type=int, default=25, help="How many changed packs to list")
    args = ap.parse_args()

    saved_mode = os.environ.get(sfip.SFIP_MODE_ENV)
    level_counts = {m: defaultdict(Counter) for m in MODES}      # mode -> model -> grade
    variant_counts = {m: defaultdict(Counter) for m in MODES}    # mode -> variant -> grade
    column_counts = {m: defaultdict(Counter) for m in MODES}
    band_counts = {m: defaultdict(Counter) for m in MODES}
    pack_worst: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    packs = pack_dirs(args)
    skipped = 0

    try:
        for name, pdir in packs:
            try:
                manifest = rebuild_analyses(pdir)
            except Exception as exc:  # old, stripped or partial pack
                skipped += 1
                print(f"skip {name}: {type(exc).__name__}: {exc}"[:160])
                continue
            cruise = manifest.cruise_altitude_ft
            lo, hi = cruise - args.band, cruise + args.band
            per_model_worst = {m: defaultdict(lambda: "none") for m in MODES}
            for rpa in manifest.analyses:
                for model, sounding in rpa.sounding.items():
                    if args.model and model != args.model:
                        continue
                    for mode in MODES:
                        grades, zones = run_sounding(sounding, mode)
                        for g, variant in grades:
                            level_counts[mode][model][g] += 1
                            variant_counts[mode][variant][g] += 1
                        column_counts[mode][model][worst(zones)] += 1
                        b = worst(zones, lo, hi)
                        band_counts[mode][model][b] += 1
                        if GRADES.index(b) > GRADES.index(per_model_worst[mode][model]):
                            per_model_worst[mode][model] = b
            for model in per_model_worst["legacy"].keys() | per_model_worst["paper"].keys():
                pack_worst[(name, model)] = {m: per_model_worst[m][model] for m in MODES}
    finally:
        if saved_mode is None:
            os.environ.pop(sfip.SFIP_MODE_ENV, None)
        else:
            os.environ[sfip.SFIP_MODE_ENV] = saved_mode

    print(f"\n{len(packs) - skipped} packs replayed ({skipped} skipped), cruise band ±{args.band:.0f} ft\n")
    for title, table in (
        ("1. In-cloud supercooled levels scored, by model", level_counts),
        ("1b. Same levels, by variant (proxy = no cloud water)", variant_counts),
        ("2a. Worst SFIP per route point, whole column", column_counts),
        ("2b. Worst SFIP per route point, cruise band", band_counts),
    ):
        print(title)
        keys = sorted(table["legacy"].keys() | table["paper"].keys())
        for k in keys:
            for mode in MODES:
                print(f"  {k:14s} {mode:6s}  {pct_row(table[mode][k])}")
        print()

    changed = [
        (name, model, w["legacy"], w["paper"])
        for (name, model), w in pack_worst.items()
        if w["legacy"] != w["paper"]
    ]
    changed.sort(key=lambda r: GRADES.index(r[3]) - GRADES.index(r[2]))
    moves = Counter(f"{a} -> {b}" for _, _, a, b in changed)
    print(f"3. Pack x model worst cruise-band grade changed: {len(changed)} of {len(pack_worst)}")
    for move, n in moves.most_common():
        print(f"  {move:22s} {n}")
    for name, model, a, b in changed[: args.changes]:
        print(f"  {name}  {model:10s} {a} -> {b}")


if __name__ == "__main__":
    main()
