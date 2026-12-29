#!/usr/bin/env python3
"""Grade stored briefings on the route and on the 30 km corridor, side by side (#1138).

For every pack, re-analyses the stored cross-section at the briefing's own
departure time twice through the same path (``run_alt_from_pack``, nothing
written): once on the route, once with corridor grading on, with the profile
settings the briefing was graded with (``resolved_settings.json``). Prints:

1. how many packs could run, and why the others could not;
2. per card, how many packs and models moved, up or down;
3. every change: pack, card, model, the two grades and the two texts, so each
   can be checked on the cross-section (30 km: graded view).

This is the agreed offline check on the issue before the profile switch is
offered: offer it only if the changes look right. Corridor grading only adds
cloud and icing to the route's, so a "down" (better on the corridor) line is
a bug to report.

Needs packs with ``cross_section.json``, ``forecasts.json`` and a version 3+
``cloud_corridor.npz`` (corridor icing, prod since 26 Dec 2026). Retention T1
strips the first two 30 days after departure, so pull packs fresh, or copy
them into the eval staging set before then. Version 3 packs read a clear
corridor point as unsampled for icing (version 4 records it), which changes
the "within 15 km" count but no grade.

Usage:
    source venv/bin/activate
    python scripts/corridor_grading_replay.py --dir "$DATA_DIR/flights"
    python scripts/corridor_grading_replay.py --area staging
    python scripts/corridor_grading_replay.py --dir ... --since 2026-12-26 --changes 100
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from weatherbrief.envfiles import load_env

load_env(Path(__file__).resolve().parent.parent)

from weatherbrief.analysis.cloud_corridor import SIDECAR_FILENAME, load_corridor  # noqa: E402
from weatherbrief.eval_workbench import corpus  # noqa: E402
from weatherbrief.eval_workbench.rerun import (  # noqa: E402
    _airports_db_path,
    load_saved_manifest,
    pack_profile_kwargs,
)
from weatherbrief.eval_workbench.situations import load_snapshot_from_pack  # noqa: E402
from weatherbrief.models import AdvisoryAggregation  # noqa: E402
from weatherbrief.tasks.advise import CORRIDOR_CLOUD_CARDS, CORRIDOR_ICING_CARDS, run_alt_from_pack  # noqa: E402

_RANK = {"green": 0, "amber": 1, "red": 2}


def pack_dirs(args) -> list[tuple[str, Path]]:
    if args.dir:
        out = []
        for root in args.dir:
            for p in sorted(Path(root).rglob(SIDECAR_FILENAME)):
                out.append((str(p.parent.relative_to(root)), p.parent))
        return out
    return [
        (p.corpus_id, corpus.pack_path(p.corpus_id, args.area))
        for p in corpus.list_corpus(args.area)
    ]


def grade(pack_dir: Path, corridor: bool):
    snap = load_snapshot_from_pack(pack_dir)
    if snap is None:
        raise RuntimeError("no briefing.json / forecasts.json (T1-stripped?)")
    saved = load_saved_manifest(pack_dir)
    kwargs = pack_profile_kwargs(pack_dir)
    kwargs.pop("corridor_grading", None)
    res = run_alt_from_pack(
        pack_dir, snap.departure_time, snap.route,
        advisory_models=(saved.models or None) if saved else None,
        aggregation=AdvisoryAggregation(saved.aggregation) if saved and saved.aggregation else None,
        equipage=saved.aircraft if saved else None,
        airports_db_path=_airports_db_path(),
        persist=False, detect_fronts=False,
        corridor_grading=corridor,
        **kwargs,
    )
    if res.manifest is None:
        raise RuntimeError(res.error or "no manifest")
    return res.manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--area", choices=("staging", "corpus"), default="corpus")
    ap.add_argument("--dir", action="append", help="Every pack with a corridor sidecar under this tree")
    ap.add_argument("--since", help="Only packs whose sidecar was written on or after this date (YYYY-MM-DD)")
    ap.add_argument("--changes", type=int, default=60, help="How many changes to list")
    args = ap.parse_args()
    since = (
        datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        if args.since else None
    )

    cards = sorted(CORRIDOR_CLOUD_CARDS | CORRIDOR_ICING_CARDS)
    moved: dict[str, Counter] = defaultdict(Counter)  # card -> up/down/same (per model)
    rows: list[tuple] = []
    skipped: Counter = Counter()
    sizes: list[int] = []
    versions: Counter = Counter()
    ran = 0
    for name, pdir in pack_dirs(args):
        side = pdir / SIDECAR_FILENAME
        if since is not None and (not side.exists() or side.stat().st_mtime < since):
            continue
        store = load_corridor(pdir)
        if store is None or store.version < 3:
            skipped["no corridor icing (sidecar < v3)"] += 1
            continue
        try:
            route_m = grade(pdir, corridor=False)
            corr_m = grade(pdir, corridor=True)
        except Exception as exc:  # stripped or partial pack
            skipped[f"{type(exc).__name__}: {exc}"[:80]] += 1
            continue
        ran += 1
        sizes.append(side.stat().st_size)
        versions[store.version] += 1
        by_id = {a.advisory_id: a for a in route_m.advisories}
        for a in corr_m.advisories:
            if a.advisory_id not in cards or a.advisory_id not in by_id:
                continue
            base = {m.model: m for m in by_id[a.advisory_id].per_model}
            for m in a.per_model:
                b = base.get(m.model)
                if b is None:
                    continue
                r0, r1 = _RANK.get(b.status.value), _RANK.get(m.status.value)
                if r0 is None or r1 is None or r0 == r1:
                    moved[a.advisory_id]["same"] += 1
                    continue
                moved[a.advisory_id]["up" if r1 > r0 else "down"] += 1
                rows.append((name, a.advisory_id, m.model, b.status.value, m.status.value,
                             b.detail, m.detail))

    print(f"\n{ran} packs graded both ways; skipped: {sum(skipped.values())}")
    for why, n in skipped.most_common(8):
        print(f"  {n:4d}  {why}")
    if sizes:
        sizes.sort()
        print(f"sidecar size: median {sizes[len(sizes) // 2] / 1024:.0f} KB, max {sizes[-1] / 1024:.0f} KB; "
              f"versions {dict(versions)}")
    print("\nPer card (model lines): up = worse on the corridor, down = better")
    for card in cards:
        c = moved.get(card, Counter())
        print(f"  {card:22s} up {c['up']:4d}   down {c['down']:4d}   same {c['same']:5d}")
    print(f"\nChanges ({min(len(rows), args.changes)} of {len(rows)}):")
    for name, card, model, s0, s1, d0, d1 in rows[: args.changes]:
        print(f"- {name}  {card}  {model}: {s0} -> {s1}")
        print(f"    route:    {d0}")
        print(f"    corridor: {d1}")


if __name__ == "__main__":
    main()
