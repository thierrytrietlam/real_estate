"""GTFS loading: feeds -> (stops, connections) for one reference service day.

A "connection" is an elementary vehicle hop between two consecutive stops of a trip:
(from_stop, to_stop, departure_s, arrival_s, trip_id). The Connection Scan Algorithm in
transit/csa.py consumes nothing else, so every feed reduces to this one shape and networks
from different operators compose by construction.

Times can exceed 24:00:00 in GTFS (a trip after midnight belongs to the previous service
day); seconds-since-service-midnight is kept as-is, never wrapped.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd

from ingestion.common import Paths, download, log

WEEKDAY_COLUMNS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


@dataclass
class Feed:
    name: str
    url: str
    license: str = "ODbL"


def fetch_feed(feed: Feed, paths: Paths, service_date: str | None = None) -> Path:
    """Download and unzip one GTFS feed; returns the directory holding its .txt tables.

    service_date is the day the caller will query, YYYY-MM-DD. A snapshot is stale only for a
    date it cannot answer, so an explicit --service-date inside an expired snapshot's own span
    still runs: that is the only way to reproduce a published mart without re-downloading.
    """
    archive = download(feed.url, paths.raw / "gtfs" / f"{feed.name}.zip")
    target = paths.raw / "gtfs" / feed.name
    if not (target.exists() and (target / "stop_times.txt").exists()):
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(target)
        log.info("gtfs %s: unpacked to %s", feed.name, target)
    # download() serves a cached zip on existence alone, but a timetable perishes: a snapshot whose
    # calendars ran out can answer for no date at all, so say which feed died and how to replace it
    # rather than letting the caller fail on a date search that never had a chance.
    span = calendar_span(duckdb.connect(), target)
    if span:
        wanted = (service_date or "").replace("-", "")
        if wanted:
            # both bounds: a date before the snapshot starts yields zero service just as silently
            expired = not span[0] <= wanted <= span[1]
        else:
            # no date yet, so only death matters: pick_service_date searches three weeks out and a
            # freshly published feed may legitimately start after today.
            wanted = pd.Timestamp.now("UTC").strftime("%Y%m%d")
            expired = span[1] < wanted
        if expired:
            raise RuntimeError(
                f"gtfs {feed.name}: cached snapshot cannot answer for {_iso(wanted)}, its calendar "
                f"runs {_iso(span[0])} to {_iso(span[1])}; delete {archive} and {target} to "
                f"re-download {feed.url}"
            )
    return target


def _table(folder: Path, name: str) -> str | None:
    p = folder / f"{name}.txt"
    return p.as_posix() if p.exists() else None


def _iso(compact: str) -> str:
    """GTFS YYYYMMDD -> YYYY-MM-DD, for error messages an operator has to act on."""
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def calendar_span(con: duckdb.DuckDBPyConnection, folder: Path) -> tuple[str, str] | None:
    """First and last day this feed's own calendars can answer for, YYYYMMDD, None if it has none.

    A GTFS snapshot carries its own expiry date, which is what makes a stale cache detectable
    without a network round trip.
    """
    lo = hi = None
    for csv, lo_col, hi_col, where in (
        (_table(folder, "calendar"), "start_date", "end_date", ""),
        (_table(folder, "calendar_dates"), "date", "date",
         "where cast(exception_type as varchar) = '1'"),
    ):
        if not csv:
            continue
        a, b = con.execute(
            f"select min(cast({lo_col} as bigint)), max(cast({hi_col} as bigint)) "
            f"from read_csv('{csv}', header=true, all_varchar=true) {where}"
        ).fetchone()
        if a is not None:
            lo = a if lo is None else min(lo, a)
            hi = b if hi is None else max(hi, b)
    return (str(lo), str(hi)) if lo is not None else None


def _span_text(span: tuple[str, str] | None) -> str:
    return f"{_iso(span[0])}..{_iso(span[1])}" if span else "no calendar at all"


def _seconds_expr(col: str) -> str:
    """GTFS HH:MM:SS -> seconds; tolerates hours >= 24 and a missing leading zero."""
    return (
        f"cast(split_part({col}, ':', 1) as bigint) * 3600 "
        f"+ cast(split_part({col}, ':', 2) as bigint) * 60 "
        f"+ cast(split_part({col}, ':', 3) as bigint)"
    )


def active_services(con: duckdb.DuckDBPyConnection, folder: Path, service_date: str) -> list[str]:
    """service_ids running on service_date (YYYY-MM-DD), calendar + calendar_dates exceptions."""
    date_compact = service_date.replace("-", "")
    weekday = WEEKDAY_COLUMNS[pd.Timestamp(service_date).weekday()]
    services: set[str] = set()

    cal = _table(folder, "calendar")
    if cal:
        rows = con.execute(
            f"""
            select cast(service_id as varchar)
            from read_csv('{cal}', header=true, all_varchar=true)
            where {weekday} = '1'
              and cast(start_date as bigint) <= {date_compact}
              and cast(end_date as bigint) >= {date_compact}
            """
        ).fetchall()
        services.update(r[0] for r in rows)

    cal_dates = _table(folder, "calendar_dates")
    if cal_dates:
        rows = con.execute(
            f"""
            select cast(service_id as varchar), cast(exception_type as varchar)
            from read_csv('{cal_dates}', header=true, all_varchar=true)
            where cast(date as varchar) = '{date_compact}'
            """
        ).fetchall()
        for sid, exc in rows:
            if exc == "1":
                services.add(sid)
            elif exc == "2":
                services.discard(sid)
    return sorted(services)


def load_feed(
    con: duckdb.DuckDBPyConnection,
    feed: Feed,
    folder: Path,
    service_date: str,
    window_start_s: int,
    window_end_s: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (stops, connections) for one feed, restricted to the time window.

    stop ids are namespaced with the feed name so two operators never collide; physical
    stations shared between operators are re-linked later by proximity footpaths.
    """
    services = active_services(con, folder, service_date)
    if not services:
        log.warning("gtfs %s: no service active on %s", feed.name, service_date)
        return pd.DataFrame(), pd.DataFrame()
    service_list = ", ".join("'" + s.replace("'", "''") + "'" for s in services)

    stops_csv = _table(folder, "stops")
    trips_csv = _table(folder, "trips")
    times_csv = _table(folder, "stop_times")
    if not (stops_csv and trips_csv and times_csv):
        raise RuntimeError(f"gtfs {feed.name}: incomplete feed in {folder}")

    stops = con.execute(
        f"""
        select '{feed.name}:' || stop_id            as stop_uid,
               stop_id,
               coalesce(stop_name, '')              as stop_name,
               try_cast(stop_lat as double)         as lat,
               try_cast(stop_lon as double)         as lon,
               '{feed.name}'                        as feed
        from read_csv('{stops_csv}', header=true, all_varchar=true)
        where try_cast(stop_lat as double) is not null
        """
    ).df()

    routes_csv = _table(folder, "routes")
    route_join = (
        f"left join read_csv('{routes_csv}', header=true, all_varchar=true) r using (route_id)"
        if routes_csv
        else ""
    )
    route_type = "try_cast(r.route_type as int)" if routes_csv else "cast(null as int)"

    connections = con.execute(
        f"""
        with trips as (
            select cast(trip_id as varchar) as trip_id, {route_type} as route_type
            from read_csv('{trips_csv}', header=true, all_varchar=true) t
            {route_join}
            where cast(service_id as varchar) in ({service_list})
        ),
        st as (
            -- Filtering to the morning window BEFORE the window function is what keeps the
            -- 169 MB IDFM feed cheap: times are monotonic within a trip, so a time range
            -- keeps a contiguous run of calls and consecutive pairs stay correct. Keeping a call
            -- when EITHER of its times is in the window is what makes that true at both edges: a
            -- call arriving 08:59 and leaving 09:03 is past a 09:00 window_end on departure, and
            -- cutting it made lead() null the hop before it (97 sncf / 58 transilien / 200 idfm
            -- hops lost, all arriving in window); testing arrival alone loses the mirror case, a
            -- call arriving 02:58 and leaving 03:05. The two runs overlap, so their union is
            -- still one contiguous run and no phantom pair can appear.
            select cast(trip_id as varchar)                   as trip_id,
                   cast(stop_id as varchar)                   as stop_id,
                   try_cast(stop_sequence as int)             as seq,
                   {_seconds_expr("departure_time")}          as dep_s,
                   {_seconds_expr("arrival_time")}            as arr_s,
                   coalesce(try_cast(pickup_type as int), 0)   as pickup_type,
                   coalesce(try_cast(drop_off_type as int), 0) as drop_off_type
            from read_csv('{times_csv}', header=true, all_varchar=true)
            where departure_time is not null and arrival_time is not null
              and length(departure_time) >= 7 and length(arrival_time) >= 7
              and ({_seconds_expr("departure_time")} between {window_start_s} and {window_end_s}
                   or {_seconds_expr("arrival_time")} between {window_start_s} and {window_end_s})
        ),
        joined as (
            select st.*, trips.route_type from st join trips using (trip_id)
        ),
        hops as (
            select
                '{feed.name}:' || trip_id as trip_uid,
                '{feed.name}:' || stop_id as from_stop,
                '{feed.name}:' || lead(stop_id) over w as to_stop,
                dep_s as dep_time,
                lead(arr_s) over w as arr_time,
                route_type,
                -- pickup_type=1 means "no boarding here" and drop_off_type=1 "no alighting":
                -- ignoring them invents boardings at drop-off-only calls (681k rows in IDFM).
                (pickup_type <> 1)               as can_board,
                (lead(drop_off_type) over w <> 1) as can_alight
            from joined
            window w as (partition by trip_id order by seq)
        )
        select * from hops
        where to_stop is not null
          and arr_time is not null
          and arr_time >= dep_time
          and dep_time >= {window_start_s}
          and arr_time <= {window_end_s}
        """
    ).df()

    log.info(
        "gtfs %s: %s stops, %s connections in window (%d services on %s)",
        feed.name, f"{len(stops):,}", f"{len(connections):,}", len(services), service_date,
    )
    return stops, connections


def pick_service_date(feeds: list[Feed], paths: Paths, weekday: int = 1, min_days_ahead: int = 21) -> str:
    """A representative weekday covered by every feed.

    Defaults to a Tuesday at least three weeks out: near-term dates fall in school holidays
    or engineering works, and a date outside a feed's calendar silently yields zero service.
    """
    con = duckdb.connect()
    folders = {f.name: fetch_feed(f, paths) for f in feeds}
    best: tuple[int, str] | None = None
    seen = dict.fromkeys(folders, 0)
    start = pd.Timestamp.now("UTC").normalize().tz_localize(None) + pd.Timedelta(days=min_days_ahead)
    for offset in range(0, 70):
        day = start + pd.Timedelta(days=offset)
        if day.weekday() != weekday:
            continue
        iso = day.strftime("%Y-%m-%d")
        counts = [len(active_services(con, folder, iso)) for folder in folders.values()]
        for name, count in zip(folders, counts, strict=True):
            seen[name] = max(seen[name], count)
        if min(counts) == 0:
            continue
        score = min(counts)
        if best is None or score > best[0]:
            best = (score, iso)
        if best and offset > 35:
            break
    if best is None:
        # A bare "no date is served" hides which feed died, so name each one's own calendar span
        # and its best count: that is the difference between "refresh idfm" and a blind search.
        detail = "; ".join(
            f"{name} serves {_span_text(calendar_span(con, folder))}, best {seen[name]} active "
            f"services in the window" for name, folder in folders.items()
        )
        raise RuntimeError(
            f"no {WEEKDAY_COLUMNS[weekday]} between {start:%Y-%m-%d} and "
            f"{start + pd.Timedelta(days=69):%Y-%m-%d} is served by every feed: {detail}; "
            "re-download the feed whose calendar ends first"
        )
    log.info("service date chosen: %s (min %d active services across feeds)", best[1], best[0])
    return best[1]


def load_all(
    feeds: list[Feed], paths: Paths, service_date: str, window_start_s: int, window_end_s: int
) -> tuple[pd.DataFrame, pd.DataFrame]:
    con = duckdb.connect()
    all_stops, all_conns = [], []
    for feed in feeds:
        folder = fetch_feed(feed, paths, service_date)
        stops, conns = load_feed(con, feed, folder, service_date, window_start_s, window_end_s)
        if not stops.empty:
            all_stops.append(stops)
        if not conns.empty:
            all_conns.append(conns)
    if not all_stops:
        raise RuntimeError("no GTFS feed produced any stop")
    return (
        pd.concat(all_stops, ignore_index=True).drop_duplicates(subset=["stop_uid"]),
        pd.concat(all_conns, ignore_index=True) if all_conns else pd.DataFrame(),
    )
