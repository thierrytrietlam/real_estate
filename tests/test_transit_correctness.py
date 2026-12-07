"""Transit properties the shipped tests could not see, each one a measured defect.

tests/test_csa_router.py checks that the router answers correctly on hand-built timetables,
but every case there uses a single footpath, so it is blind to what happens when two walks
meet at one stop. The same blindness covered a footpath grid that only reached 297 m
east/west, a window filter that dropped the last hop of every trip, and a GTFS snapshot
served long after its own calendar had expired.
"""

from __future__ import annotations

import hashlib
import math
import random

import duckdb
import numpy as np
import pandas as pd
import pytest

from ingestion.common import Paths
from transit import commute, csa, gtfs

H = 3600


def _walk_csr(n_stops: int, undirected: list[tuple[int, int, int]]):
    """Symmetric footpath CSR from (a, b, seconds) triples, as build_footpaths emits."""
    frm = np.array([a for a, _, _ in undirected] + [b for _, b, _ in undirected], dtype=np.int64)
    to = np.array([b for _, b, _ in undirected] + [a for a, _, _ in undirected], dtype=np.int64)
    cost = np.array([w for _, _, w in undirected] * 2, dtype=np.int64)
    return csa.build_footpath_csr(n_stops, frm, to, cost)


def _one_train(undirected: list[tuple[int, int, int]]) -> np.ndarray:
    """One train 1 -> 2 leaving 08:00 arriving 08:40; the office is stop 2, deadline 09:00."""
    return csa.scan(
        dep_stop=np.array([1], dtype=np.int64),
        arr_stop=np.array([2], dtype=np.int64),
        dep_time=np.array([8 * H], dtype=np.int64),
        arr_time=np.array([8 * H + 40 * 60], dtype=np.int64),
        trip_idx=np.array([0], dtype=np.int64),
        n_stops=3, n_trips=1, target_stops=[2], target_deadline=[9 * H],
        footpaths=_walk_csr(3, undirected), min_transfer_s=180,
    ).latest_departure


def test_adding_a_footpath_never_makes_a_stop_unreachable():
    """Stop 0 is a 5 min walk from the station, so it must keep the 08:00 train whether or not
    the station also has a 200 s walk to the office. It did not: the office walk raised D[1]
    to 32200, the boarding at 28800 was then gated out, and D[0] fell to unreachable.
    """
    without = _one_train([(0, 1, 300)])
    with_office_walk = _one_train([(0, 1, 300), (1, 2, 200)])
    assert without[0] == 8 * H - 300              # leave home 07:55, board the 08:00
    assert with_office_walk[0] == 8 * H - 300     # the extra walk helps stop 1, never hurts 0
    assert (with_office_walk >= without).all()


def _random_case(rng: random.Random) -> dict:
    n_stops = rng.randint(4, 8)
    conns = []
    for t in range(rng.randint(1, 3)):
        seq = rng.sample(range(n_stops), min(n_stops, rng.randint(2, 5)))
        clock = 8 * H + rng.randrange(0, 40) * 60
        for a, b in zip(seq, seq[1:], strict=False):
            arr = clock + rng.randrange(2, 12) * 60
            conns.append((a, b, clock, arr, t))
            clock = arr + rng.randrange(0, 3) * 60
    walks = [
        (*rng.sample(range(n_stops), 2), rng.choice([60, 120, 200, 300, 420, 600]))
        for _ in range(rng.randint(1, 4))
    ]
    return {"n_stops": n_stops, "conns": conns, "walks": walks,
            "target": rng.randrange(n_stops), "min_transfer_s": rng.choice([0, 60, 120, 180])}


def _scan_case(case: dict, walks: list[tuple[int, int, int]]) -> np.ndarray:
    c = np.array(case["conns"], dtype=np.int64)
    return csa.scan(
        dep_stop=c[:, 0], arr_stop=c[:, 1], dep_time=c[:, 2], arr_time=c[:, 3], trip_idx=c[:, 4],
        n_stops=case["n_stops"], n_trips=int(c[:, 4].max()) + 1,
        target_stops=[case["target"]], target_deadline=[9 * H],
        footpaths=_walk_csr(case["n_stops"], walks), min_transfer_s=case["min_transfer_s"],
    ).latest_departure


def test_footpaths_and_a_looser_transfer_floor_are_monotone():
    """Two properties that need no oracle: removing a walk can never improve an answer, and
    neither can raising the minimum transfer time. 7 of these 200 timetables violated the
    first one, which on the real network turned 81 reachable stops unreachable.
    """
    rng = random.Random(20260907)
    for _ in range(200):
        case = _random_case(rng)
        full = _scan_case(case, case["walks"])
        assert (full >= _scan_case(case, case["walks"][:-1])).all()
        if case["min_transfer_s"] > 0:
            case_loose = dict(case, min_transfer_s=0)
            assert (_scan_case(case_loose, case["walks"]) >= full).all()


def _two_stops(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> pd.DataFrame:
    return pd.DataFrame({"stop_uid": ["a", "b"], "lat": [lat_a, lat_b], "lon": [lon_a, lon_b]})


def test_footpaths_reach_the_full_radius_east_west():
    """A 400 m gap is inside the 450 m radius whichever way it points. The grid hashed longitude
    with a latitude degree, so the east/west reach was 297 m at Paris and 17,858 of 441,446 real
    pairs, 68 of them cross-operator stitches, were never enumerated. Sweeping the alignment
    inside one cell is what makes this bite: only some offsets straddle two cells.
    """
    lat = 48.8621                                              # Chatelet, the densest stitch area
    east = 400.0 / (111_320.0 * math.cos(math.radians(lat)))   # 400 m east, in degrees
    north = 400.0 / 111_320.0                                  # 400 m north, in degrees
    for k in range(24):
        lon = 2.0 + k * (450.0 / 111_000.0) / 24
        ew = commute.build_footpaths(_two_stops(lat, lon, lat, lon + east), 450, 4.5)
        ns = commute.build_footpaths(_two_stops(lat, lon, lat + north, lon), 450, 4.5)
        assert len(ew[1]) == 2, f"east/west pair lost at lon {lon}"
        assert len(ns[1]) == 2, f"north/south pair lost at lon {lon}"


def _tiny_feed(folder) -> None:
    """Two trips around the edges of a 03:00-09:00 window, written as real GTFS text tables.

    T1 calls at C at 09:00 and only leaves again at 09:03, so its arrival is in the window but
    its departure is not. T2 is the mirror: it reaches C at 02:58 and leaves at 03:05.
    """
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calendar.txt").write_text(
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        "S1,1,1,1,1,1,1,1,20260101,20301231\n", encoding="utf-8")
    (folder / "stops.txt").write_text(
        "stop_id,stop_name,stop_lat,stop_lon\n"
        "A,Alpha,48.86,2.34\nB,Bravo,48.87,2.35\nC,Charlie,48.88,2.36\n", encoding="utf-8")
    (folder / "routes.txt").write_text("route_id,route_type\nR1,2\n", encoding="utf-8")
    (folder / "trips.txt").write_text(
        "trip_id,service_id,route_id\nT1,S1,R1\nT2,S1,R1\n", encoding="utf-8")
    (folder / "stop_times.txt").write_text(
        "trip_id,stop_id,stop_sequence,arrival_time,departure_time,pickup_type,drop_off_type\n"
        "T1,A,1,08:00:00,08:00:00,0,0\n"
        "T1,B,2,08:51:00,08:53:00,0,0\n"
        "T1,C,3,09:00:00,09:03:00,0,0\n"
        "T2,C,1,02:58:00,03:05:00,0,0\n"
        "T2,A,2,03:20:00,03:22:00,0,0\n", encoding="utf-8")


def test_load_feed_keeps_the_hops_at_both_window_edges(tmp_path):
    """The pre-filter ran on departure_time before lead(), so a call arriving 09:00 and leaving
    09:03 was cut and the hop into it died with it: 97 sncf, 58 transilien and 200 idfm real
    connections, every one arriving inside the window. Filtering on arrival alone loses the
    mirror case instead, so both edges are asserted here.
    """
    _tiny_feed(tmp_path / "feed")
    stops, conns = gtfs.load_feed(
        duckdb.connect(), gtfs.Feed(name="t", url=""), tmp_path / "feed",
        "2026-09-01", 3 * H, 9 * H,
    )
    hops = {
        (r.from_stop, r.to_stop, int(r.dep_time), int(r.arr_time))
        for r in conns.itertuples(index=False)
    }
    assert len(stops) == 3
    assert ("t:A", "t:B", 8 * H, 8 * H + 51 * 60) in hops
    assert ("t:B", "t:C", 8 * H + 53 * 60, 9 * H) in hops       # arrives exactly on the deadline
    assert ("t:C", "t:A", 3 * H + 5 * 60, 3 * H + 20 * 60) in hops  # dwell straddles the start
    assert len(hops) == 3                                        # and nothing invented


def _cached_gtfs(paths: Paths, name: str, start: pd.Timestamp, end: pd.Timestamp):
    """A feed already on disk exactly as download() + fetch_feed leave one: zip, sha256 sidecar
    and an unpacked folder, so the cache branch is taken and no network is touched.
    """
    folder = paths.raw / "gtfs" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "calendar.txt").write_text(
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        f"S1,1,1,1,1,1,1,1,{start:%Y%m%d},{end:%Y%m%d}\n", encoding="utf-8")
    (folder / "stop_times.txt").write_text("trip_id,stop_id\n", encoding="utf-8")
    archive = paths.raw / "gtfs" / f"{name}.zip"
    archive.write_bytes(b"")
    archive.with_suffix(".zip.sha256").write_text(
        hashlib.sha256(b"").hexdigest(), encoding="utf-8")
    return folder


UNROUTABLE = "http://127.0.0.1:9/should-never-be-called"


def test_fetch_feed_refuses_a_snapshot_whose_calendar_has_expired(tmp_path):
    """download() serves a cached zip on existence alone, so the August IDFM snapshot was still
    being handed out after its calendars ran out on 2026-09-07 and every commute run died three
    frames later on a date search that never had a chance.
    """
    paths = Paths(root=tmp_path)
    today = pd.Timestamp.now("UTC").normalize()
    _cached_gtfs(paths, "alive", today - pd.Timedelta(days=30), today + pd.Timedelta(days=30))
    _cached_gtfs(paths, "dead", today - pd.Timedelta(days=30), today - pd.Timedelta(days=1))

    assert gtfs.fetch_feed(gtfs.Feed(name="alive", url=UNROUTABLE), paths).name == "alive"
    with pytest.raises(RuntimeError) as err:
        gtfs.fetch_feed(gtfs.Feed(name="dead", url=UNROUTABLE), paths)
    message = str(err.value)
    assert "dead" in message                                          # which feed
    assert f"{today - pd.Timedelta(days=1):%Y-%m-%d}" in message      # its last served day
    assert "re-download" in message and UNROUTABLE in message         # and what to do about it


def test_pick_service_date_names_the_feed_whose_calendar_ran_out(tmp_path):
    """The failure was a bare literal naming no feed, no date and no calendar range, which is why
    an expired IDFM snapshot looked like an unexplained refusal to pick any date at all.
    """
    paths = Paths(root=tmp_path)
    today = pd.Timestamp.now("UTC").normalize()
    _cached_gtfs(paths, "national", today - pd.Timedelta(days=30), today + pd.Timedelta(days=400))
    ends = today + pd.Timedelta(days=10)          # still alive, but short of the search window
    _cached_gtfs(paths, "regional", today - pd.Timedelta(days=30), ends)

    with pytest.raises(RuntimeError) as err:
        gtfs.pick_service_date(
            [gtfs.Feed(name=n, url=UNROUTABLE) for n in ("national", "regional")], paths
        )
    message = str(err.value)
    assert f"regional serves {today - pd.Timedelta(days=30):%Y-%m-%d}..{ends:%Y-%m-%d}" in message
    assert "best 0 active services" in message
    assert "national serves" in message           # and the healthy feed is named too, for contrast


def test_an_explicit_service_date_inside_an_expired_span_is_still_served(tmp_path):
    """The staleness check must test the date the caller will query, not the wall clock.

    Reproducing a published commute mart means re-running it on the date it was built for.
    Refusing that because the snapshot has since expired makes the only reproduction route
    that does not re-download 1.9 GB impossible, on a feed that answers the date perfectly.
    """
    paths = Paths(root=tmp_path)
    today = pd.Timestamp.now("UTC").normalize()
    start, end = today - pd.Timedelta(days=30), today - pd.Timedelta(days=1)
    _cached_gtfs(paths, "expired", start, end)
    feed = gtfs.Feed(name="expired", url=UNROUTABLE)
    inside = f"{today - pd.Timedelta(days=15):%Y-%m-%d}"

    assert gtfs.fetch_feed(feed, paths, inside).name == "expired"    # the span covers it: serve it
    with pytest.raises(RuntimeError):                                # after the end
        gtfs.fetch_feed(feed, paths, f"{today:%Y-%m-%d}")
    with pytest.raises(RuntimeError):                                # and before the start
        gtfs.fetch_feed(feed, paths, f"{start - pd.Timedelta(days=1):%Y-%m-%d}")
    with pytest.raises(RuntimeError):                                # no date at all: wall clock
        gtfs.fetch_feed(feed, paths)


def test_the_walk_to_the_office_is_not_charged_a_transfer():
    """A stop that reaches the destination on foot is arrival, not a change of vehicle.

    csa.py's own docstring says "at the destination A is the arrival deadline itself, with no
    transfer", but only stops flagged is_target got that treatment. A stop 200 s walk from the
    office was charged min_transfer_s on top, so every journey whose last leg ends beside the
    office rather than at it was a flat 3 minutes pessimistic, and a train arriving with the
    walk exactly in hand was rejected outright.
    """
    latest = csa.scan(
        dep_stop=np.array([0], dtype=np.int64),
        arr_stop=np.array([1], dtype=np.int64),
        dep_time=np.array([8 * H], dtype=np.int64),
        arr_time=np.array([9 * H - 200], dtype=np.int64),   # 08:56:40, exactly the walk away
        trip_idx=np.array([0], dtype=np.int64),
        n_stops=3, n_trips=1, target_stops=[2], target_deadline=[9 * H],
        footpaths=_walk_csr(3, [(1, 2, 200)]), min_transfer_s=180,
    ).latest_departure

    # board 08:00, alight 08:56:40, walk the 200 s, at the desk at 09:00
    assert latest[0] == 8 * H
    assert latest[1] == 9 * H - 200
