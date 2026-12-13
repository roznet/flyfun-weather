"""Single-site radar positions and per-route radar selection (#1093).

Positions come from the EUMETNET Open Radar Data API
(``/collections/observations/locations``), cached daily in
``$DATA_DIR/observed/volumes/sites.json`` by the collector; the bundled
:mod:`.radar_sites_seed` is the fallback. Only :func:`refresh_sites` touches
the network, and only the collector calls it.

A route needs the radars within :data:`SELECT_RANGE_KM` of its line. At that
range the lowest 0.5° beam is already ~8,600 ft above the antenna, so a radar
further out adds little the nearer ones do not, and costs a download every
5 minutes.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from .grid import haversine_km
from .radar_sites_seed import RADAR_SITES_SEED

logger = logging.getLogger(__name__)

SITES_API_URL = (
    "https://api.meteogate.eu/eu-eumetnet-weather-radar/collections/observations/locations"
)
SITES_FILE = "sites.json"
SITES_MAX_AGE = timedelta(days=1)
SELECT_RANGE_KM = 150.0
_REQUEST_TIMEOUT = 30


@dataclass(frozen=True)
class RadarSite:
    node: str
    name: str
    lon: float
    lat: float

    @property
    def country(self) -> str:
        """Bucket country folder: the ODIM node's first two letters."""
        return self.node[:2].upper()


def volumes_root(data_dir: Path | str | None = None) -> Path:
    from .frames import observed_root

    return observed_root(data_dir) / "volumes"


def _seed_sites() -> list[RadarSite]:
    return [RadarSite(node, name, lon, lat) for node, name, lon, lat in RADAR_SITES_SEED]


def _parse_api(payload: dict) -> list[RadarSite]:
    """Sites from the API's GeoJSON. The node is the WIGOS local id
    (``0-276-0-deoft`` -> ``deoft``); the composite (``OPERA``) is skipped."""
    sites: list[RadarSite] = []
    for feature in payload.get("features") or []:
        wigos = str(feature.get("id") or "")
        node = wigos.rsplit("-", 1)[-1]
        if len(node) != 5 or not node.isalpha() or not node.islower():
            continue
        coords = (feature.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        name = str((feature.get("properties") or {}).get("name") or "")
        if name.startswith("["):
            name = name.split("]", 1)[-1].strip()
        sites.append(RadarSite(node, name, float(coords[0]), float(coords[1])))
    return sites


def load_sites(root: Path | None = None) -> list[RadarSite]:
    """The cached API list, else the bundled seed. Never touches the network."""
    path = (root or volumes_root()) / SITES_FILE
    try:
        data = json.loads(path.read_text())
        sites = [RadarSite(**row) for row in data.get("sites", [])]
        if sites:
            return sites
    except FileNotFoundError:
        pass
    except Exception:
        logger.warning("Radar sites cache unreadable (%s); using the seed list", path, exc_info=True)
    return _seed_sites()


def refresh_sites(root: Path | None = None, *, session=None, now: datetime | None = None) -> bool:
    """Refresh the cached site list once a day. Returns True when it wrote one.

    A failed fetch keeps whatever is cached (or the seed): positions do not
    move, so a stale list is fine for days.
    """
    import requests

    root = root or volumes_root()
    path = root / SITES_FILE
    now = now or datetime.now(timezone.utc)
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        if now - mtime < SITES_MAX_AGE:
            return False
    except FileNotFoundError:
        pass
    sess = session or requests.Session()
    try:
        response = sess.get(SITES_API_URL, timeout=_REQUEST_TIMEOUT)
        response.raise_for_status()
        sites = _parse_api(response.json())
    except Exception as exc:
        logger.warning("Radar sites refresh failed (%s); keeping the cached list", exc)
        return False
    if len(sites) < 50:
        logger.warning("Radar sites refresh returned only %d radars; keeping the cached list", len(sites))
        return False
    root.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "fetched_at": now.isoformat(),
        "sites": [s.__dict__ for s in sites],
    }))
    os.replace(tmp, path)
    return True


def select_radars(
    lats, lons, sites: list[RadarSite] | None = None, *, max_range_km: float = SELECT_RANGE_KM,
) -> list[tuple[RadarSite, float]]:
    """Radars within ``max_range_km`` of any of the points, nearest first,
    with that distance. Pass points dense enough to stand for the line
    (the payload passes its 1 NM columns)."""
    sites = sites if sites is not None else load_sites()
    lats = np.asarray(lats, dtype=float)
    lons = np.asarray(lons, dtype=float)
    if lats.size == 0:
        return []
    chosen: list[tuple[RadarSite, float]] = []
    for site in sites:
        # Cheap box reject first: 150 km is under 1.4° of latitude, and the
        # longitude box widens with latitude.
        if abs(site.lat - lats).min() > max_range_km / 100.0:
            continue
        d = float(haversine_km(site.lat, site.lon, lats, lons).min())
        if d <= max_range_km:
            chosen.append((site, d))
    chosen.sort(key=lambda item: item[1])
    return chosen
