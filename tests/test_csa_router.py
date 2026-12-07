"""Connection Scan correctness, on hand-built timetables.

Every case here is a commute property that must hold before any real feed is trusted:
multi-leg journeys, minimum transfer time, choosing the latest feasible departure, refusing
journeys that arrive after the deadline, and stitching two operators through a footpath.
"""

from __future__ import annotations

import numpy as np

from transit import csa

H = 3600


def _scan(connections, n_stops, targets, deadlines, footpaths=None, min_transfer_s=180):
    """connections: list of (dep_stop, arr_stop, dep_time, arr_time, trip)."""
    arr = np.array(connections, dtype=np.int64)
    return csa.scan(
        dep_stop=arr[:, 0],
        arr_stop=arr[:, 1],
        dep_time=arr[:, 2],
        arr_time=arr[:, 3],
        trip_idx=arr[:, 4],
        n_stops=n_stops,
        n_trips=int(arr[:, 4].max()) + 1,
        target_stops=targets,
        target_deadline=deadlines,
        footpaths=footpaths,
        min_transfer_s=min_transfer_s,
    )


def test_two_leg_journey_picks_the_latest_feasible_departure():
    # 0 = home station, 1 = Paris terminus, 2 = office station. Deadline 09:00.
    conns = [
        (0, 1, 6 * H + 41 * 60, 8 * H + 14 * 60, 0),   # long distance train
        (0, 1, 7 * H + 00 * 60, 8 * H + 40 * 60, 1),   # later train, misses the connection
        (1, 2, 8 * H + 20 * 60, 8 * H + 50 * 60, 2),   # local leg
        (1, 2, 8 * H + 45 * 60, 9 * H + 15 * 60, 3),   # local leg arriving too late
    ]
    r = _scan(conns, n_stops=3, targets=[2], deadlines=[9 * H])
    # the 07:00 train reaches 1 at 08:40, too late for the 08:20 leg and the 08:45 arrives 09:15
    assert r.latest_departure[0] == 6 * H + 41 * 60
    assert r.latest_departure[1] == 8 * H + 20 * 60
    door_to_door_min = (9 * H - r.latest_departure[0]) / 60
    assert door_to_door_min == 139  # 2 h 19


def test_minimum_transfer_time_is_enforced():
    conns = [
        (0, 1, 8 * H, 8 * H + 14 * 60, 0),
        (1, 2, 8 * H + 16 * 60, 8 * H + 40 * 60, 1),  # only 2 min to change, below the 3 min floor
    ]
    r = _scan(conns, n_stops=3, targets=[2], deadlines=[9 * H], min_transfer_s=180)
    assert r.latest_departure[0] == csa.NEG  # unreachable

    r2 = _scan(conns, n_stops=3, targets=[2], deadlines=[9 * H], min_transfer_s=120)
    assert r2.latest_departure[0] == 8 * H  # 2 min is enough when the floor allows it


def test_staying_on_the_same_trip_needs_no_transfer_time():
    # one train calling at 0 -> 1 -> 2 with a 1 minute dwell; no transfer penalty applies
    conns = [
        (0, 1, 8 * H, 8 * H + 30 * 60, 0),
        (1, 2, 8 * H + 31 * 60, 8 * H + 50 * 60, 0),
    ]
    r = _scan(conns, n_stops=3, targets=[2], deadlines=[9 * H], min_transfer_s=600)
    assert r.latest_departure[0] == 8 * H


def test_arrival_after_the_deadline_is_rejected():
    conns = [(0, 1, 8 * H, 9 * H + 5 * 60, 0)]
    r = _scan(conns, n_stops=2, targets=[1], deadlines=[9 * H])
    assert r.latest_departure[0] == csa.NEG


def test_footpath_stitches_two_operators_at_the_same_station():
    # stop 1 (operator A platform) and stop 2 (operator B platform) are a 60 s walk apart
    conns = [
        (0, 1, 8 * H, 8 * H + 20 * 60, 0),          # operator A arrives at its own platform
        (2, 3, 8 * H + 30 * 60, 8 * H + 50 * 60, 1),  # operator B leaves from its platform
    ]
    empty = np.zeros(0, dtype=np.int64)
    no_walk = csa.build_footpath_csr(4, empty, empty, empty)
    assert _scan(conns, 4, [3], [9 * H], footpaths=no_walk).latest_departure[0] == csa.NEG

    walk = csa.build_footpath_csr(
        4, np.array([1, 2], dtype=np.int64), np.array([2, 1], dtype=np.int64),
        np.array([60, 60], dtype=np.int64),
    )
    r = _scan(conns, 4, [3], [9 * H], footpaths=walk)
    assert r.latest_departure[0] == 8 * H


def test_walking_to_the_office_from_a_second_station():
    """The office sits between two stations; the further one is usable via a longer walk."""
    conns = [(0, 1, 8 * H, 8 * H + 40 * 60, 0)]
    # station 1 is a 10 minute walk from the door: deadline for it is 08:50
    r = _scan(conns, n_stops=2, targets=[1], deadlines=[9 * H - 10 * 60])
    assert r.latest_departure[0] == 8 * H
    # if the walk were 25 minutes, the 08:40 arrival no longer works
    r2 = _scan(conns, n_stops=2, targets=[1], deadlines=[9 * H - 25 * 60])
    assert r2.latest_departure[0] == csa.NEG


def test_unreachable_stops_stay_unreachable():
    conns = [(0, 1, 8 * H, 8 * H + 10 * 60, 0)]
    r = _scan(conns, n_stops=5, targets=[1], deadlines=[9 * H])
    assert r.latest_departure[4] == csa.NEG
    assert r.reached == 2  # stop 0 and the target itself
