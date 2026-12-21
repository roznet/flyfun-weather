"""CLI for the 3D atmosphere snapshot (#1071).

    python -m weatherbrief.atmos3d build [--model ecmwf|icon] [--init 2026-12-12T00Z]
                                         [--workers 4] [--force] [--no-open-data]
                                         [--output-dir DIR]
    python -m weatherbrief.atmos3d ingest [--inbox DIR]
    python -m weatherbrief.atmos3d list [--model ecmwf|icon]
    python -m weatherbrief.atmos3d inspect PATH/fHHH.a3d
    python -m weatherbrief.atmos3d export-fixture --model icon --init 2026-12-19T00Z
                                         --hours 9,12,15 --out DIR [--archive RUN.tar.gz]
                                         [--flight ID --pack TS] [--airports] [--title T]

``build`` is what the compute node runs right after
``python -m weatherbrief.hewson precompute`` (once per model: ``--model icon``
downloads the ICON-EU files the GRIB cache lacks, #1077); it exits 1 when the run was not
built (no complete run, a failed step), so the node withholds its deadman ping.
"""

from __future__ import annotations

import argparse
import gzip
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path


def _parse_init(s: str) -> datetime:
    s = s.strip().upper().rstrip("Z")
    for fmt in ("%Y-%m-%dT%H", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(f"--init {s!r}: expected e.g. 2026-12-12T00Z")


def _cmd_build(args) -> int:
    from weatherbrief.atmos3d.build import build_run

    r = build_run(
        model=args.model, init=args.init, output_dir=args.output_dir, workers=args.workers,
        use_open_data=not args.no_open_data, force=args.force,
    )
    if r.skipped_reason == "exists":
        print(f"{r.run_dir}: already built")
        return 0
    if r.skipped_reason:
        print(f"not built: {r.skipped_reason}", file=sys.stderr)
        return 1
    print(
        f"{r.run_dir}: {r.written} steps, {r.total_bytes / 1e6:.1f} MB, "
        f"largest {r.max_step_bytes / 1e3:.0f} KB, {len(r.wide_fallback)} wide-msl fallback, "
        f"{r.purged} old runs purged, "
        f"{r.elapsed_s:.1f}s"
    )
    if r.failed:
        print("FAILED steps: " + ", ".join(f"f{h:03d} ({e})" for h, e in sorted(r.failed.items())),
              file=sys.stderr)
        return 1
    return 0


def _cmd_ingest(args) -> int:
    from weatherbrief.atmos3d.inbox import ingest_inbox, inbox_dir

    inbox = Path(args.inbox) if args.inbox else inbox_dir()
    if inbox is None:
        print("no inbox", file=sys.stderr)
        return 1
    r = ingest_inbox(inbox, args.output_dir)
    print(f"ingested {r.ingested}, waiting {r.waiting}, rejected {[p.name for p in r.rejected]}, purged {r.purged}")
    return 1 if r.rejected else 0


def _cmd_list(args) -> int:
    from weatherbrief.atmos3d.build import list_runs

    for m in list_runs(args.output_dir, model=args.model):
        sizes = [s["bytes"] for s in m["steps"]]
        print(f"{m['init']}: {len(sizes)} steps, max {max(sizes) / 1e3:.0f} KB, "
              f"fronts {m.get('fronts', {}).get('status')}")
    return 0


def _cmd_inspect(args) -> int:
    from weatherbrief.atmos3d.encode import decode_step

    data = Path(args.path).read_bytes()
    header, arrays = decode_step(data)
    print(f"{args.path}: {len(data) / 1e3:.0f} KB raw, {len(gzip.compress(data, 6)) / 1e3:.0f} KB gzip")
    print(f"  {header['model']} init {header['init']} +{header['step']} h, valid {header['valid']}")
    print(f"  centres {len(header['centres'])}, towers {len(header['towers'])}, "
          f"fronts {sum(len(v) for v in header['fronts']['levels'].values())} lines "
          f"({header['fronts'].get('status')}), wide msl {header['provenance']['wide_msl']}")
    for spec in header["arrays"]:
        print(f"  {spec['name']:10s} {spec['dtype']:6s} {spec['shape']} {spec['length'] / 1e3:6.1f} KB")
    del arrays
    return 0


def parse_chart_fronts_arg(value: str) -> list[tuple[str, str, str]]:
    """``dwd:2026-12-21T00Z/060,metoffice:2026-12-21T00Z/ana`` → ``[(source, cycle, chart)]``."""
    from weatherbrief.api._chart_serving import RUN_CYCLE_RE
    from weatherbrief.fetch import chart_fronts

    out = []
    for item in (v.strip() for v in value.split(",")):
        if not item:
            continue
        source, _, rest = item.partition(":")
        run_cycle, _, chart_id = rest.partition("/")
        if source not in chart_fronts.SOURCES:
            raise ValueError(f"{item}: source must be one of {', '.join(chart_fronts.SOURCES)}")
        if not RUN_CYCLE_RE.match(run_cycle):
            raise ValueError(f"{item}: run cycle must look like 2026-12-21T00Z")
        if chart_id not in chart_fronts.SOURCES[source][0].CHART_IDS:
            raise ValueError(f"{item}: no chart {chart_id!r} for {source}")
        out.append((source, run_cycle, chart_id))
    return out


def _cmd_export_fixture(args) -> int:
    from weatherbrief.atmos3d.fixture import export_fixture, route_payload_for_pack

    if bool(args.flight) != bool(args.pack):
        print("--flight and --pack go together", file=sys.stderr)
        return 2
    hours = [int(h) for h in args.hours.split(",") if h.strip()]
    try:
        charts = parse_chart_fronts_arg(args.chart_fronts) if args.chart_fronts else []
    except ValueError as e:
        print(f"--chart-fronts: {e}", file=sys.stderr)
        return 2
    route = route_payload_for_pack(args.flight, args.pack) if args.flight else None
    r = export_fixture(
        model=args.model, init=args.init, hours=hours, out=Path(args.out),
        archive=Path(args.archive) if args.archive else None, route_payload=route,
        airports=args.airports, chart_fronts=charts, title=args.title, output_dir=args.output_dir,
    )
    print(f"{r.out}: {len(r.hours)} steps (+{', +'.join(map(str, r.hours))} h), "
          f"{r.bytes / 1e6:.1f} MB, route {'yes' if r.route else 'no'}, "
          f"airports at {r.airports or 'none'}, "
          f"chart fronts {', '.join(c['path'] for c in r.chart_fronts) or 'none'}")
    for n in r.notes:
        print(f"  note: {n}")
    if any(source == "metoffice" for source, _, _ in charts):
        print("  note: Met Office fronts are admin-only in the app; a public page showing them "
              "needs the Met Office's permission")
    return 0


def main(argv: list[str] | None = None) -> int:
    # Like the Hewson CLI: load the checkout's .env so ECMWF_GRIB_DIR, DATA_DIR
    # etc. are set when the node runner calls `build` without sourcing it
    # (otherwise ECMWF_GRIB_DIR falls back to /data/ecmwf: "no-complete-run").
    try:
        from weatherbrief.envfiles import load_env

        load_env()
    except ImportError:
        pass
    from weatherbrief.atmos3d.frame import MODELS

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m weatherbrief.atmos3d")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build one run of one model")
    b.add_argument("--model", choices=MODELS, default=MODELS[0])
    b.add_argument("--init", type=_parse_init, default=None)
    b.add_argument("--workers", type=int, default=4)
    b.add_argument("--force", action="store_true")
    b.add_argument("--no-open-data", action="store_true", help="wide msl from ECPDS only")
    b.add_argument("--output-dir", default=None)
    b.set_defaults(fn=_cmd_build)
    i = sub.add_parser("ingest", help="one inbox pass")
    i.add_argument("--inbox", default=None)
    i.add_argument("--output-dir", default=None)
    i.set_defaults(fn=_cmd_ingest)
    ls = sub.add_parser("list", help="complete runs on disk")
    ls.add_argument("--output-dir", default=None)
    ls.add_argument("--model", choices=MODELS, default=MODELS[0])
    ls.set_defaults(fn=_cmd_list)
    ins = sub.add_parser("inspect", help="sizes and contents of a step file")
    ins.add_argument("path")
    ins.set_defaults(fn=_cmd_inspect)
    ex = sub.add_parser("export-fixture", help="static fixture for a talk (see atmos3d/fixture.py)")
    ex.add_argument("--model", choices=MODELS, default=MODELS[0])
    ex.add_argument("--init", type=_parse_init, required=True)
    ex.add_argument("--hours", required=True, help="comma-separated step hours, e.g. 9,12,15")
    ex.add_argument("--out", required=True)
    ex.add_argument("--archive", default=None, help="a NAS archive tar.gz of the run")
    ex.add_argument("--flight", default=None)
    ex.add_argument("--pack", default=None, help="the pack's fetch timestamp")
    ex.add_argument("--airports", action="store_true", help="forecast-map dots (best effort)")
    ex.add_argument("--chart-fronts", default=None,
                    help="charts whose traced fronts go in, e.g. dwd:2026-12-21T00Z/060,metoffice:2026-12-21T00Z/048")
    ex.add_argument("--title", default=None)
    ex.add_argument("--output-dir", default=None)
    ex.set_defaults(fn=_cmd_export_fixture)
    args = p.parse_args(argv)
    return args.fn(args)
