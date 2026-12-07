"""Commune -> workplace door-to-door commute times, from real timetables.

Pipeline: GTFS feeds -> connections in the morning window -> one backward Connection Scan
from the workplace -> per-commune access to the best usable stop -> mart_commute.

Door-to-door duration for a commune = access time to a stop + (deadline - latest departure
from that stop). The minimum over reachable stops wins, and the access mode that produced it
is kept, because "drive 20 minutes to a TGV station" is a different life from "walk 8 minutes
to the RER" even when the totals match.

Access is deliberately two-mode. Walking alone would make every rural commune unreachable and
would answer the wrong question for someone deciding how far out to buy.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import duckdb
import numpy as np
import pandas as pd

from ingestion.common import REPO_ROOT, Config, Paths, log, update_source_state
from transit import csa, gtfs

EARTH_R = 6_371_000.0


@dataclass
class AccessMode:
    name: str
    max_km: float
    speed_kmh: float
    fixed_penalty_min: float = 0.0  # parking, ticketing, getting out of the car
    rail_only: bool = False         # park and ride happens at train stations, not bus stops
    requires_transit: bool = False  # forbid "drive the whole way" from a transit metric


# Speeds are door-to-platform averages at morning peak, not free-flow. 32 km/h for the car
# leg is deliberately pessimistic: a faster figure lets the model "drive" deep into the Paris
# suburbs in minutes and undercut the train, which is not what 8 a.m. looks like.
ACCESS_MODES = [
    AccessMode("marche", max_km=1.6, speed_kmh=4.5),
    AccessMode("velo", max_km=5.0, speed_kmh=14.0, fixed_penalty_min=3),
    AccessMode(
        "voiture + train",
        max_km=30.0,
        speed_kmh=32.0,
        fixed_penalty_min=10,
        rail_only=True,
        requires_transit=True,
    ),
]

RAIL_ROUTE_TYPES = {2}  # GTFS: 2 = rail. Metro/tram/bus are reachable on foot or by bike.


@dataclass
class Destination:
    key: str
    label: str
    lat: float
    lon: float
    radius_m: int = 900          # stops this close to the office count as "arrived"
    walk_speed_kmh: float = 4.5
    arrival_time: str = "09:00"
    window_hours: float = 6.0    # how far back the scan looks; caps the longest journey
    stop_name_hints: list[str] = field(default_factory=list)


# Published in METHODOLOGY.md, so it is named rather than inlined: tests/test_published_claims.py
# compares the documented radius against this value.
FOOTPATH_RADIUS_M = 450


def _haversine(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Metres between two coordinate arrays (or an array and a scalar)."""
    p1 = np.radians(lat1)
    p2 = np.radians(lat2)
    a = (
        np.sin((p2 - p1) / 2) ** 2
        + np.cos(p1) * np.cos(p2) * np.sin(np.radians(np.asarray(lon2) - np.asarray(lon1)) / 2) ** 2
    )
    return 2 * EARTH_R * np.arcsin(np.sqrt(a))


def _grid_pairs(lat: np.ndarray, lon: np.ndarray, radius_m: float) -> tuple[np.ndarray, np.ndarray]:
    """All index pairs within radius, via a lat/lon grid hash. Avoids an O(n^2) blow-up."""
    cell_lat = radius_m / 111_000.0
    # A degree of longitude is 111_320*cos(lat) m, so reusing the latitude cell for gx left the
    # east/west reach at 297 m against 451 m north/south: 17,858 of 441,446 true pairs were never
    # enumerated, 68 of them cross-operator stitches. Size the cell on the most poleward stop,
    # where a longitude degree is shortest, so one cell is at least radius_m wide for every stop.
    widest = max(math.cos(math.radians(float(np.abs(lat).max(initial=0.0)))), 0.2)
    cell_lon = radius_m / (111_320.0 * widest)
    keys: dict[tuple[int, int], list[int]] = {}
    gx = np.floor(lon / cell_lon).astype(np.int64)
    gy = np.floor(lat / cell_lat).astype(np.int64)
    for i in range(len(lat)):
        keys.setdefault((int(gx[i]), int(gy[i])), []).append(i)
    left, right = [], []
    for (cx, cy), members in keys.items():
        near: list[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                near.extend(keys.get((cx + dx, cy + dy), ()))
        for i in members:
            for j in near:
                if i < j:
                    left.append(i)
                    right.append(j)
    return np.array(left, dtype=np.int64), np.array(right, dtype=np.int64)


def build_footpaths(stops: pd.DataFrame, radius_m: float, speed_kmh: float) -> tuple:
    """Symmetric walking links between nearby stops.

    This is also what stitches operators together: an SNCF platform and an IDFM platform at
    the same station are two unrelated stop_ids that happen to sit 40 m apart, and this is
    what lets a journey step from one network to the other.
    """
    lat = stops["lat"].to_numpy()
    lon = stops["lon"].to_numpy()
    i, j = _grid_pairs(lat, lon, radius_m)
    if len(i) == 0:
        empty = np.zeros(0, dtype=np.int64)
        return csa.build_footpath_csr(len(stops), empty, empty, empty)
    dist = _haversine(lat[i], lon[i], lat[j], lon[j])
    keep = dist <= radius_m
    i, j, dist = i[keep], j[keep], dist[keep]
    seconds = (dist / (speed_kmh * 1000 / 3600)).astype(np.int64) + 30  # 30 s platform slack
    frm = np.concatenate([i, j])
    to = np.concatenate([j, i])
    cost = np.concatenate([seconds, seconds])
    log.info("footpaths: %s links within %d m", f"{len(frm):,}", radius_m)
    return csa.build_footpath_csr(len(stops), frm, to, cost)


def _hhmm_to_seconds(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 3600 + int(m) * 60


def compute(
    cfg: Config,
    paths: Paths,
    feeds: list[gtfs.Feed],
    destination: Destination,
    service_date: str,
) -> pd.DataFrame:
    deadline = _hhmm_to_seconds(destination.arrival_time)
    window_start = deadline - int(destination.window_hours * 3600)

    stops, connections = gtfs.load_all(feeds, paths, service_date, window_start, deadline)
    if connections.empty:
        raise RuntimeError("no connections in the window; check the service date")

    stops = stops.reset_index(drop=True)
    stop_index = {uid: i for i, uid in enumerate(stops["stop_uid"])}
    n_stops = len(stops)

    trips = {t: i for i, t in enumerate(connections["trip_uid"].unique())}
    dep_idx = connections["from_stop"].map(stop_index)
    arr_idx = connections["to_stop"].map(stop_index)
    valid = dep_idx.notna() & arr_idx.notna()
    connections = connections[valid]
    dep_idx = dep_idx[valid].to_numpy(dtype=np.int64)
    arr_idx = arr_idx[valid].to_numpy(dtype=np.int64)

    # 450 m, not 350: Gare de l'Est and Magenta (its RER E station) are ~400 m apart and have
    # no declared transfer, so a tighter radius silently severs that interchange.
    footpaths = build_footpaths(stops, radius_m=FOOTPATH_RADIUS_M, speed_kmh=destination.walk_speed_kmh)

    # Stops that count as "at the office": within radius of the workplace, entered with the
    # walking time from that stop to the door already deducted from the deadline.
    dist_to_office = _haversine(
        stops["lat"].to_numpy(), stops["lon"].to_numpy(), destination.lat, destination.lon
    )
    near = np.where(dist_to_office <= destination.radius_m)[0]
    if destination.stop_name_hints:
        hint = stops["stop_name"].str.contains(
            "|".join(destination.stop_name_hints), case=False, na=False, regex=True
        )
        near = np.union1d(near, np.where(hint.to_numpy() & (dist_to_office <= 3000))[0])
    if len(near) == 0:
        raise RuntimeError(f"no stop within {destination.radius_m} m of {destination.label}")

    walk_ms = destination.walk_speed_kmh * 1000 / 3600
    targets = [int(i) for i in near]
    deadlines = [int(deadline - dist_to_office[i] / walk_ms) for i in near]
    log.info(
        "destination %s: %d stops count as arrival (e.g. %s)",
        destination.label, len(targets), ", ".join(stops.loc[targets[:4], "stop_name"]),
    )

    result = csa.scan(
        dep_stop=dep_idx,
        arr_stop=arr_idx,
        dep_time=connections["dep_time"].to_numpy(dtype=np.int64),
        arr_time=connections["arr_time"].to_numpy(dtype=np.int64),
        trip_idx=connections["trip_uid"].map(trips).to_numpy(dtype=np.int64),
        n_stops=n_stops,
        n_trips=len(trips),
        target_stops=targets,
        target_deadline=deadlines,
        footpaths=footpaths,
        min_transfer_s=180,
        can_board=connections["can_board"].to_numpy(dtype=bool),
        can_alight=connections["can_alight"].to_numpy(dtype=bool),
    )
    log.info("scan: %s of %s stops can reach %s", f"{result.reached:,}", f"{n_stops:,}", destination.label)

    # transit_minutes per usable stop
    latest = result.latest_departure
    usable = latest > csa.NEG
    # Stops where you can park: served by an actual train, and not the office itself.
    rail_stop_idx = set(
        connections.loc[connections["route_type"].isin(RAIL_ROUTE_TYPES), "from_stop"]
        .map(stop_index)
        .dropna()
        .astype(int)
        .tolist()
    )
    target_set = set(targets)
    stops = stops.assign(
        latest_departure=latest,
        transit_min=(deadline - latest) / 60.0,
        is_rail=[i in rail_stop_idx for i in range(n_stops)],
        is_target=[i in target_set for i in range(n_stops)],
    )
    usable_stops = stops[usable & (stops["transit_min"] >= 0)].reset_index(drop=True)
    if usable_stops.empty:
        raise RuntimeError("scan reached no stop; window or destination is wrong")

    # commune access: best (access + transit) over stops in range, per mode
    con = duckdb.connect(str(paths.db_path), read_only=True)
    communes = con.execute(
        "select code_insee, nom, code_departement, lon, lat from stg_dim_commune "
        "where lat is not null and lon is not null"
    ).df()

    s_lat = usable_stops["lat"].to_numpy()
    s_lon = usable_stops["lon"].to_numpy()
    s_transit = usable_stops["transit_min"].to_numpy()
    s_name = usable_stops["stop_name"].tolist()
    s_rail = usable_stops["is_rail"].to_numpy()
    s_target = usable_stops["is_target"].to_numpy()

    max_km = max(m.max_km for m in ACCESS_MODES)
    rows = []
    # coarse pre-filter by bounding box before the exact distance, keeps this near-linear
    for c in communes.itertuples(index=False):
        dlat = max_km / 111.0
        dlon = max_km / (111.0 * max(math.cos(math.radians(c.lat)), 0.2))
        box = (
            (s_lat >= c.lat - dlat) & (s_lat <= c.lat + dlat)
            & (s_lon >= c.lon - dlon) & (s_lon <= c.lon + dlon)
        )
        if not box.any():
            continue
        idx = np.where(box)[0]
        d_m = _haversine(s_lat[idx], s_lon[idx], c.lat, c.lon)
        best = None
        for mode in ACCESS_MODES:
            within = d_m <= mode.max_km * 1000
            if mode.rail_only:
                within &= s_rail[idx]
            if mode.requires_transit:
                within &= ~s_target[idx]
            if not within.any():
                continue
            access_min = (d_m[within] / (mode.speed_kmh * 1000 / 60)) + mode.fixed_penalty_min
            total = access_min + s_transit[idx[within]]
            k = int(np.argmin(total))
            cand = (
                float(total[k]),
                mode.name,
                float(access_min[k]),
                float(s_transit[idx[within]][k]),
                s_name[int(idx[within][k])],
            )
            if best is None or cand[0] < best[0]:
                best = cand
        if best is None:
            continue
        rows.append(
            {
                "code_insee": c.code_insee,
                "destination": destination.key,
                "minutes": round(best[0]),
                "access_mode": best[1],
                "access_min": round(best[2]),
                "transit_min": round(best[3]),
                "stop_name": best[4],
            }
        )

    df = pd.DataFrame(rows)
    out_dir = paths.stage / "commute"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"commute_{destination.key}.parquet"
    df.to_parquet(out, index=False)
    update_source_state(
        paths,
        "commute",
        status="loaded",
        destination=destination.label,
        service_date=service_date,
        arrival_time=destination.arrival_time,
        communes=len(df),
        stops_reached=int(result.reached),
        citation="Horaires GTFS via transport.data.gouv.fr (operateurs SNCF, IDFM)",
        note="latest-departure Connection Scan; door-to-door = access + in-vehicle + waiting, "
             "single-hop footpath transfers, no real-time disruption data",
    )
    log.info("commute %s: %s communes reachable", destination.key, f"{len(df):,}")
    return df


def _config() -> dict:
    with open(REPO_ROOT / "config" / "commute.json", encoding="utf-8") as fh:
        return json.load(fh)


def load_destinations(keys: list[str] | None = None) -> list[Destination]:
    raw = _config()
    dests = [Destination(**{k: v for k, v in d.items() if not k.startswith("_")})
             for d in raw["destinations"]]
    if keys:
        dests = [d for d in dests if d.key in keys]
    return dests


def load_feeds() -> list[gtfs.Feed]:
    return [gtfs.Feed(**f) for f in _config().get("feeds", [])]


def service_date() -> str | None:
    return _config().get("service_date")
