"""Single-site radar volumes: ODIM_H5 polar reader, local store, collector (#1093).

The EUMETNET Open Radar Data bucket (the one the OPERA composites come from)
also holds each radar's own polar scans::

    YYYY/MM/DD/<CC>/<node>/SCAN|PVOL/<node>@<YYYYMMDDTHHMM>@<elev(s)>@<quantities>.h5

``SCAN`` is one elevation per file (DE, FR, SE, CH, ...), ``PVOL`` a whole
volume (NL, DK, BE, PL, ES, ...). The elevation part of a key is not
predictable (Danish and Hungarian angles move between scans, France spreads
its tilts over a 15-minute cycle, Belgium runs two scan strategies), so the
collector *lists* each radar's newest keys with ``start-after`` rather than
guessing them. That is one small LIST per radar per pass.

Only radars a live flight needs are fetched: the live tick writes a demand
file (:func:`note_demand`) and the collector loop reads it. Downloads are
shared across flights. Files are kept :data:`RETENTION` and then deleted; the
profile is rebuilt from what is on disk at every live tick.

Like the composites, ``nodata`` (no beam / blocked) and ``undetect`` (looked,
found nothing) are kept apart all the way to the payload.
"""

from __future__ import annotations

import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import numpy as np

from . import ord_stores
from .radar_sites import RadarSite, refresh_sites, volumes_root

logger = logging.getLogger(__name__)

VOLUMES_ENV = "WB_RADAR_VOLUMES"
SKIP_ENV = "WB_RADAR_VOLUMES_SKIP"

#: How long downloaded files are kept. A full cycle is 5 min (15 for French
#: upper tilts) and the profile only uses sweeps younger than
#: :data:`MAX_SWEEP_AGE`, so anything older is dead weight.
RETENTION = timedelta(minutes=30)
#: Oldest sweep the collector fetches and the profile uses.
MAX_SWEEP_AGE = timedelta(minutes=20)
#: A radar is listed at most this often.
LIST_INTERVAL = timedelta(minutes=2)
#: Demand written by the live tick lives this long without a refresh. The
#: tick runs every 10 min (5 for started flights).
DEMAND_TTL = timedelta(minutes=25)
#: Birdbath / vertical-pointing scans (90°) say nothing about a route.
MAX_ELEVATION_DEG = 45.0
DEMAND_FILE = "demand.json"
#: A radar with no SCAN/PVOL folder (not published, out of the bucket) is not
#: probed again for this long.
NO_FOLDER_RETRY = timedelta(minutes=15)
_REQUEST_TIMEOUT = 60

_KEY_RE = re.compile(
    r"(?P<node>[a-z]{5})@(?P<stamp>\d{8}T\d{4})@(?P<elevs>[0-9._]+)@(?P<quantities>[A-Z0-9_]+)\.h5$"
)


def volumes_enabled() -> bool:
    """Off unless ``WB_RADAR_VOLUMES`` is set (and the observed collector is on)."""
    from .collect import observed_enabled

    return observed_enabled() and os.environ.get(VOLUMES_ENV, "").strip() in ("1", "true", "yes")


def skipped_radars() -> set[str]:
    """Radars never downloaded (``WB_RADAR_VOLUMES_SKIP=nldhl,nlhrw``): the
    Dutch files bundle every moment, ~25 MB a scan."""
    raw = os.environ.get(SKIP_ENV, "")
    return {s.strip().lower() for s in raw.split(",") if s.strip()}


# --- ODIM polar reader --------------------------------------------------------


@dataclass
class Sweep:
    """One elevation of one radar, decoded to dBZ with the two masks apart."""

    node: str
    lat: float
    lon: float
    height_m: float
    elevation_deg: float
    scan_time: datetime
    rstart_m: float
    rscale_m: float
    nbins: int
    nrays: int
    #: Azimuth where ray 0 starts (deg). ODIM orders rays from north; a
    #: ``how/startazA`` array, when present, gives the exact start.
    az_offset_deg: float
    beamwidth_deg: float
    dbz: np.ndarray  # float32 (nrays, nbins), NaN where not a detection
    nodata: np.ndarray  # bool: no measurement (blocked, out of range)
    undetect: np.ndarray  # bool: measured, below detection


def _attr(group, name: str, default=None):
    if group is None or name not in group.attrs:
        return default
    value = group.attrs[name]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, np.ndarray):
        if value.dtype.kind in "SO" and value.size == 1:
            item = value.reshape(-1)[0]
            return item.decode("utf-8", "replace") if isinstance(item, bytes) else item
        return value
    if isinstance(value, np.generic):
        return value.item()
    return value


def _time(date_str, time_str) -> datetime | None:
    if not date_str or not time_str:
        return None
    try:
        return datetime.strptime(f"{date_str}{str(time_str)[:6]}", "%Y%m%d%H%M%S").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None


def _node_from_source(source: str | None, fallback: str) -> str:
    for part in (source or "").split(","):
        if part.startswith("NOD:"):
            return part[4:].strip().lower()
    return fallback


def read_sweeps(path: Path | str, *, quantity: str = "DBZH") -> list[Sweep]:
    """Every ``quantity`` sweep in an ODIM ``SCAN`` or ``PVOL`` file.

    Tolerant of where producers put ``what`` attributes (data, dataset or
    root level), as the ODIM spec allows. A dataset without the quantity is
    skipped; a file with none returns an empty list.
    """
    import h5py

    path = Path(path)
    sweeps: list[Sweep] = []
    with h5py.File(path, "r") as handle:
        root_what = handle.get("what")
        root_where = handle.get("where")
        root_how = handle.get("how")
        node = _node_from_source(_attr(root_what, "source"), path.name.split("@", 1)[0])
        lat = float(_attr(root_where, "lat"))
        lon = float(_attr(root_where, "lon"))
        height = float(_attr(root_where, "height", 0.0) or 0.0)
        root_time = _time(_attr(root_what, "date"), _attr(root_what, "time"))
        root_beam = _attr(root_how, "beamwH", None) or _attr(root_how, "beamwidth", None)

        for name in sorted(k for k in handle.keys() if k.startswith("dataset")):
            ds = handle[name]
            ds_what, ds_where, ds_how = ds.get("what"), ds.get("where"), ds.get("how")
            data = None
            data_what = None
            for dname in sorted(k for k in ds.keys() if k.startswith("data")):
                dgroup = ds[dname]
                dw = dgroup.get("what")
                q = _attr(dw, "quantity") or _attr(ds_what, "quantity")
                if q == quantity and "data" in dgroup:
                    data, data_what = dgroup["data"], dw
                    break
            if data is None or ds_where is None:
                continue

            def pick(key, default=None):
                for grp in (data_what, ds_what, root_what):
                    value = _attr(grp, key)
                    if value is not None:
                        return value
                return default

            raw = np.asarray(data[()])
            gain = float(pick("gain", 1.0))
            offset = float(pick("offset", 0.0))
            nodata_v = pick("nodata")
            undetect_v = pick("undetect")
            nodata = raw == nodata_v if nodata_v is not None else np.zeros(raw.shape, bool)
            undetect = raw == undetect_v if undetect_v is not None else np.zeros(raw.shape, bool)
            dbz = (raw.astype(np.float32) * gain + offset).astype(np.float32)
            dbz[nodata | undetect] = np.nan

            scan_time = (
                _time(_attr(ds_what, "startdate"), _attr(ds_what, "starttime"))
                or _time(_attr(data_what, "startdate"), _attr(data_what, "starttime"))
                or root_time
            )
            if scan_time is None:
                continue
            nrays, nbins = raw.shape
            start_az = _attr(ds_how, "startazA")
            az_offset = float(np.asarray(start_az).reshape(-1)[0]) % 360.0 if start_az is not None else 0.0
            beam = _attr(ds_how, "beamwH") or _attr(ds_how, "beamwidth") or root_beam or 1.0
            sweeps.append(
                Sweep(
                    node=node,
                    lat=lat,
                    lon=lon,
                    height_m=height,
                    elevation_deg=float(_attr(ds_where, "elangle")),
                    scan_time=scan_time,
                    # ODIM rstart is in km, rscale in m.
                    rstart_m=float(_attr(ds_where, "rstart", 0.0) or 0.0) * 1000.0,
                    rscale_m=float(_attr(ds_where, "rscale")),
                    nbins=int(nbins),
                    nrays=int(nrays),
                    az_offset_deg=az_offset,
                    beamwidth_deg=float(beam),
                    dbz=dbz,
                    nodata=nodata,
                    undetect=undetect,
                )
            )
    return sweeps


# --- Local store --------------------------------------------------------------


@dataclass(frozen=True)
class StoredVolume:
    node: str
    nominal_time: datetime
    elevations: tuple[float, ...]
    path: Path


def parse_key(name: str) -> tuple[str, datetime, tuple[float, ...], tuple[str, ...]] | None:
    """``(node, nominal time, elevations, quantities)`` from a key or file name."""
    match = _KEY_RE.search(name)
    if not match:
        return None
    try:
        when = datetime.strptime(match["stamp"], "%Y%m%dT%H%M").replace(tzinfo=timezone.utc)
        elevs = tuple(float(e) for e in match["elevs"].split("_") if e)
    except ValueError:
        return None
    return match["node"], when, elevs, tuple(match["quantities"].split("_"))


class VolumeStore:
    """``$DATA_DIR/observed/volumes/<node>/<key basename>``."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root is not None else volumes_root()

    def node_dir(self, node: str) -> Path:
        return self.root / node

    def has(self, node: str, name: str) -> bool:
        return (self.node_dir(node) / name).exists()

    def write(self, node: str, name: str, payload: bytes) -> Path:
        target = self.node_dir(node) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".part")
        tmp.write_bytes(payload)
        os.replace(tmp, target)
        return target

    def list(self, node: str) -> list[StoredVolume]:
        out: list[StoredVolume] = []
        directory = self.node_dir(node)
        if not directory.is_dir():
            return out
        for path in directory.glob("*.h5"):
            parsed = parse_key(path.name)
            if parsed:
                out.append(StoredVolume(parsed[0], parsed[1], parsed[2], path))
        out.sort(key=lambda v: v.nominal_time, reverse=True)
        return out

    def purge(self, now: datetime, retention: timedelta = RETENTION) -> int:
        removed = 0
        if not self.root.is_dir():
            return 0
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            for path in list(directory.glob("*.h5")) + list(directory.glob("*.part")):
                parsed = parse_key(path.name.removesuffix(".part"))
                too_old = parsed is None or now - parsed[1] > retention
                if too_old:
                    path.unlink(missing_ok=True)
                    removed += 1
        return removed

    def sweeps_for(self, node: str, now: datetime, max_age: timedelta = MAX_SWEEP_AGE) -> list[Sweep]:
        """The newest sweep per elevation for ``node``, no older than ``max_age``.

        Newest first per file, so a French tilt from this cycle wins over the
        same tilt from the last one. A file that fails to read is logged and
        skipped: one bad scan must not blank the radar.
        """
        best: dict[float, Sweep] = {}
        for volume in self.list(node):
            if now - volume.nominal_time > max_age:
                continue
            try:
                sweeps = read_sweeps(volume.path)
            except Exception:
                logger.warning("Unreadable radar volume %s", volume.path, exc_info=True)
                continue
            for sweep in sweeps:
                if sweep.elevation_deg > MAX_ELEVATION_DEG:
                    continue
                if now - sweep.scan_time > max_age:
                    continue
                key = round(sweep.elevation_deg, 1)
                if key not in best or sweep.scan_time > best[key].scan_time:
                    best[key] = sweep
        return sorted(best.values(), key=lambda s: s.elevation_deg)


# --- Demand (live tick -> collector) -------------------------------------------


def note_demand(
    nodes: dict[str, datetime] | list[str], now: datetime | None = None, root: Path | None = None,
) -> None:
    """Record that live flights need these radars until ``now + DEMAND_TTL``.

    Merged with what is already there, so two writers (the 10-min tick and
    the 5-min started tick) never drop each other's radars.
    """
    now = now or datetime.now(timezone.utc)
    root = root or volumes_root()
    path = root / DEMAND_FILE
    current = read_demand(now, root)
    expires = now + DEMAND_TTL
    for node in nodes:
        current[node] = max(current.get(node, expires), expires)
    root.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({n: t.isoformat() for n, t in sorted(current.items())}))
    os.replace(tmp, path)


def read_demand(now: datetime | None = None, root: Path | None = None) -> dict[str, datetime]:
    """Radars still demanded at ``now`` -> expiry."""
    now = now or datetime.now(timezone.utc)
    path = (root or volumes_root()) / DEMAND_FILE
    try:
        raw = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}
    out: dict[str, datetime] = {}
    for node, iso in raw.items():
        try:
            expires = datetime.fromisoformat(iso)
        except (TypeError, ValueError):
            continue
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires > now:
            out[node] = expires
    return out


def demand_for_route(lats, lons, sites: list[RadarSite] | None = None) -> list[str]:
    from .radar_sites import select_radars

    return [site.node for site, _ in select_radars(lats, lons, sites)]


# --- Collector --------------------------------------------------------------


@dataclass
class VolumeCollectResult:
    radars: int = 0
    listed: int = 0
    fetched: int = 0
    bytes_in: int = 0
    failed: int = 0
    purged: int = 0
    errors: list[str] = field(default_factory=list)


def _list_keys(sess, base_url: str, prefix: str, start_after: str) -> list[str]:
    """ListObjectsV2 under ``prefix``, keys after ``start_after`` (one page:
    a radar writes well under 1000 keys in :data:`MAX_SWEEP_AGE`)."""
    url = (
        f"{base_url}/?list-type=2&prefix={quote(prefix, safe='/')}"
        f"&start-after={quote(start_after, safe='/')}"
    )
    response = sess.get(url, timeout=_REQUEST_TIMEOUT)
    response.raise_for_status()
    tree = ET.fromstring(response.content)
    ns = ""
    if tree.tag.startswith("{"):
        ns = tree.tag.split("}", 1)[0] + "}"
    return [el.text or "" for el in tree.iter(f"{ns}Key")]


def _subdir(sess, base_url: str, day_prefix: str) -> str | None:
    """``SCAN`` or ``PVOL`` for a radar, from one delimiter listing."""
    url = f"{base_url}/?list-type=2&prefix={quote(day_prefix, safe='/')}&delimiter=/"
    response = sess.get(url, timeout=_REQUEST_TIMEOUT)
    response.raise_for_status()
    text = response.text
    for kind in ("SCAN", "PVOL"):
        if f"{day_prefix}{kind}/" in text:
            return kind
    return None


class VolumeCollector:
    """Keeps the demanded radars' newest sweeps on disk.

    State (when each radar was last listed, its SCAN/PVOL folder) lives on
    the instance: the scheduler holds one for the process.
    """

    def __init__(self, store: VolumeStore | None = None, *, session=None, base_url: str | None = None):
        import requests

        self.store = store or VolumeStore()
        self.session = session or requests.Session()
        # One base when given; otherwise the ORD primary, then its backup.
        self.bases = (base_url.rstrip("/"),) if base_url else ord_stores.configured_bases()
        self._listed_at: dict[str, datetime] = {}
        self._kind: dict[str, str] = {}
        self._no_folder_until: dict[str, datetime] = {}

    def run(self, now: datetime | None = None, demand: dict[str, datetime] | None = None) -> VolumeCollectResult:
        now = now or datetime.now(timezone.utc)
        result = VolumeCollectResult()
        try:
            refresh_sites(self.store.root, session=self.session, now=now)
        except Exception:
            logger.warning("Radar sites refresh crashed", exc_info=True)
        demand = demand if demand is not None else read_demand(now, self.store.root)
        skip = skipped_radars()
        for node in sorted(demand):
            if node in skip:
                continue
            result.radars += 1
            last = self._listed_at.get(node)
            if last is not None and now - last < LIST_INTERVAL:
                continue
            self._listed_at[node] = now
            try:
                self._collect_node(node, now, result)
            except Exception as exc:
                result.failed += 1
                result.errors.append(f"{node}: {exc}")
        result.purged = self.store.purge(now)
        return result

    def _collect_node(self, node: str, now: datetime, result: VolumeCollectResult) -> None:
        """Fetch what :meth:`VolumeStore.sweeps_for` will use, and no more.

        Keys are walked newest first and a key is fetched only if it carries a
        tilt no newer key already covers. A PVOL radar therefore costs one
        volume on first discovery (not every cycle in :data:`MAX_SWEEP_AGE`),
        and a SCAN radar one file per tilt.
        """
        retry_at = self._no_folder_until.get(node)
        if retry_at is not None and now < retry_at:
            return
        # A stopped store still lists, just nothing recent: no candidates means
        # ask the next one, like an error does.
        base_url, candidates, error = "", [], None
        for base_url in ord_stores.available(self.bases):
            try:
                candidates = self._list_candidates(base_url, node, now, result)
            except Exception as exc:
                ord_stores.mark_failed(base_url, exc)
                error = exc
                continue
            if candidates:
                break
        if error is not None and not candidates:
            raise error  # not "no folder": one store could not say
        if node not in self._kind:
            self._no_folder_until[node] = now + NO_FOLDER_RETRY
            return
        self._no_folder_until.pop(node, None)
        covered: set[float] = set()
        for _, key, name, elevations in sorted(candidates, key=lambda c: c[0], reverse=True):
            if elevations <= covered:
                continue
            covered |= elevations
            if self.store.has(node, name):
                continue
            try:
                response = self.session.get(f"{base_url}/{quote(key, safe='/@')}", timeout=_REQUEST_TIMEOUT)
            except Exception as exc:
                # The next pass lists the other store.
                ord_stores.mark_failed(base_url, exc)
                raise
            if response.status_code != 200:
                if response.status_code != 404:
                    ord_stores.mark_failed(base_url, f"HTTP {response.status_code}")
                result.failed += 1
                result.errors.append(f"{name}: HTTP {response.status_code}")
                continue
            self.store.write(node, name, response.content)
            result.fetched += 1
            result.bytes_in += len(response.content)

    def _list_candidates(
        self, base_url: str, node: str, now: datetime, result: VolumeCollectResult
    ) -> list[tuple[datetime, str, str, set[float]]]:
        """``node``'s recent DBZH keys on one store: (time, key, name, tilts)."""
        country = node[:2].upper()
        cutoff = now - MAX_SWEEP_AGE
        # The day folder of the cutoff and of now: a window across midnight
        # spans two.
        days = sorted({cutoff.date(), now.date()})
        candidates: list[tuple[datetime, str, str, set[float]]] = []
        for day in days:
            day_prefix = f"{day:%Y/%m/%d}/{country}/{node}/"
            kind = self._kind.get(node)
            if kind is None:
                kind = _subdir(self.session, base_url, day_prefix)
                if kind is None:
                    continue
                self._kind[node] = kind
            prefix = f"{day_prefix}{kind}/{node}@"
            start_after = f"{day_prefix}{kind}/{node}@{cutoff:%Y%m%dT%H%M}" if day == cutoff.date() else ""
            keys = _list_keys(self.session, base_url, prefix, start_after)
            result.listed += 1
            for key in keys:
                name = key.rsplit("/", 1)[-1]
                parsed = parse_key(name)
                if parsed is None or "DBZH" not in parsed[3]:
                    continue
                if parsed[1] < cutoff - timedelta(minutes=1):
                    continue
                elevations = {round(e, 1) for e in parsed[2] if e <= MAX_ELEVATION_DEG}
                if not elevations:
                    continue
                candidates.append((parsed[1], key, name, elevations))
        return candidates
