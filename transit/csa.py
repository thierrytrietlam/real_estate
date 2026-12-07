"""Backward Connection Scan Algorithm: one-to-all latest-departure profile toward a workplace.

The question this answers is the commuter's question, not the tourist's: "if I must be at my
desk by 09:00, how late can I leave home, and therefore how long is my door-to-door journey
from this commune?" That is a single backward scan from the destination over every scheduled
connection in the morning window, which yields the answer for EVERY stop in the country at
once, in one pass. Running a forward search per origin would be ~35,000 searches instead.

Three arrays carry the state:
  D[stop] latest clock time you can be standing at the stop, ready to board, and still make it
  A[stop] latest clock time a vehicle may deliver you to the stop and still make it
  Dboard[stop] latest clock time you can actually BOARD a vehicle here, which is what the
    neighbouring stops can walk to; D can be later than that when a walk raised it
They differ by the minimum transfer time: arriving at A[s] leaves exactly enough slack to be
ready to board at D[s]. At the destination A is the arrival deadline itself, with no transfer.

Connections are scanned in decreasing departure time, so when a connection is examined every
later connection (including the rest of its own trip) has already been settled. `trip_ok`
carries "staying seated on this vehicle works", which is what makes multi-leg trips work
without enumerating paths.

Footpath relaxation is single-hop by design: it links platforms of the same station and
stations of different operators that sit within a few hundred metres, which is what network
stitching needs. Chains of walks are not explored; that is a documented approximation, not an
oversight.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

NEG = -(1 << 40)  # "unreachable"


@dataclass
class ScanResult:
    latest_departure: np.ndarray  # per stop index, clock seconds; NEG when unreachable
    reached: int


def build_footpath_csr(
    n_stops: int, from_idx: np.ndarray, to_idx: np.ndarray, cost_s: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compressed adjacency so the hot loop iterates neighbours without dict lookups."""
    order = np.argsort(from_idx, kind="stable")
    f = from_idx[order]
    indptr = np.zeros(n_stops + 1, dtype=np.int64)
    np.add.at(indptr, f + 1, 1)
    np.cumsum(indptr, out=indptr)
    return indptr, to_idx[order], cost_s[order]


def scan(
    dep_stop: np.ndarray,
    arr_stop: np.ndarray,
    dep_time: np.ndarray,
    arr_time: np.ndarray,
    trip_idx: np.ndarray,
    n_stops: int,
    n_trips: int,
    target_stops: list[int],
    target_deadline: list[int],
    footpaths: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
    min_transfer_s: int = 180,
    can_board: np.ndarray | None = None,
    can_alight: np.ndarray | None = None,
) -> ScanResult:
    order = np.argsort(-dep_time, kind="stable")
    # Python lists beat numpy scalar indexing by roughly an order of magnitude in this loop.
    dep_stop_l = dep_stop[order].tolist()
    arr_stop_l = arr_stop[order].tolist()
    dep_time_l = dep_time[order].tolist()
    arr_time_l = arr_time[order].tolist()
    trip_l = trip_idx[order].tolist()
    n = len(dep_time_l)
    board_l = can_board[order].tolist() if can_board is not None else [True] * n
    alight_l = can_alight[order].tolist() if can_alight is not None else [True] * n

    D = [NEG] * n_stops
    A = [NEG] * n_stops
    Dboard = [NEG] * n_stops
    trip_ok = bytearray(n_trips)
    is_target = bytearray(n_stops)

    for s, deadline in zip(target_stops, target_deadline, strict=False):
        if deadline > A[s]:
            A[s] = deadline
        if deadline > D[s]:
            D[s] = deadline
        is_target[s] = 1

    if footpaths is not None:
        indptr, nbr, cost = footpaths
        indptr_l, nbr_l, cost_l = indptr.tolist(), nbr.tolist(), cost.tolist()
        # A target reached on foot (e.g. the office is a 6 minute walk from two stations)
        for s in list(target_stops):
            for k in range(indptr_l[s], indptr_l[s + 1]):
                u, w = nbr_l[k], cost_l[k]
                if D[s] - w > D[u]:
                    D[u] = D[s] - w
                    # The last leg is a walk to the office, not a change of vehicle, so it is
                    # charged no transfer: alighting here at D[u] leaves exactly enough time to
                    # walk it. "At the destination A is the arrival deadline itself, with no
                    # transfer" has to hold for a stop that reaches the destination on foot too,
                    # otherwise every such journey is a flat 3 minutes pessimistic. A boarding at
                    # u still contributes dt - min_transfer_s separately, and A keeps the max.
                    if D[u] > A[u]:
                        A[u] = D[u]
    else:
        indptr_l = nbr_l = cost_l = None

    for i in range(n):
        t = trip_l[i]
        if (alight_l[i] and arr_time_l[i] <= A[arr_stop_l[i]]) or trip_ok[t]:
            trip_ok[t] = 1
            if not board_l[i]:
                continue  # you may ride through this call but not get on here
            s = dep_stop_l[i]
            dt = dep_time_l[i]
            # Gate on the boarding time, not on D. D[s] can already be later than dt because a
            # walk raised it, and gating on D then skipped this whole block, so adding a
            # beneficial footpath could make a stop unreachable (81 of them on the real network).
            if dt > Dboard[s]:
                Dboard[s] = dt
                if dt > D[s]:
                    D[s] = dt
                if not is_target[s]:
                    a = dt - min_transfer_s
                    if a > A[s]:
                        A[s] = a
                if indptr_l is not None:
                    for k in range(indptr_l[s], indptr_l[s + 1]):
                        u = nbr_l[k]
                        cand = dt - cost_l[k]
                        if cand > D[u]:
                            D[u] = cand
                            if not is_target[u]:
                                au = cand - min_transfer_s
                                if au > A[u]:
                                    A[u] = au

    latest = np.array(D, dtype=np.int64)
    return ScanResult(latest_departure=latest, reached=int((latest > NEG).sum()))
