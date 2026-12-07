"""Public transport lines and stations for the map, from the IDFM GTFS shapes and stops.

IDFM is the only loaded feed that ships shapes.txt, and it covers every mode of
Ile-de-France: metro, RER, Transilien, the TER lines that run inside the region, tram, bus,
plus VAL, cable and funicular. A route keeps only the shapes that add path: the return
direction and the short runs inside a longer one stay within a few metres of it, and dropping
them is what brings ~9,700 shapes down to files a browser opens.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

import duckdb
import numpy as np
import shapely
from pyproj import Transformer

from ingestion.common import Paths, log

FEED = "idfm"
SOURCE = "Tracés des lignes : Île-de-France Mobilités (GTFS, Licence Mobilités)"

# key -> label, in the order the map lists its toggles
MODES = {
    "metro": "Métro",
    "rer": "RER",
    "train": "Train Transilien",
    "ter": "TER",
    "tram": "Tramway",
    "bus": "Bus",
    "autre": "VAL, câble, funiculaire",
}
RER = {"A", "B", "C", "D", "E"}

SIMPLIFY_M = {"bus": 15.0}  # Lambert 93 metres; rail keeps more detail
DEFAULT_SIMPLIFY_M = 8.0
SAME_PATH_M = 40.0  # a shape this close to the kept ones runs the same path
NEW_PATH_SHARE = 0.10  # keep a shape only when more than this share of it is new path


def mode_of(route_type: str, short_name: str) -> str:
    short = (short_name or "").strip()
    if route_type == "1":
        return "metro"
    if route_type == "2":
        if short.upper() == "TER":
            return "ter"
        return "rer" if short in RER else "train"
    if route_type == "0":
        # ORLYVAL and CDG VAL are type 0 in IDFM, but they are automated people movers
        return "tram" if short.upper().startswith("T") else "autre"
    if route_type == "3":
        return "bus"
    return "autre"  # 6 cable car, 7 funicular


def keep_paths(lines: list[shapely.LineString]) -> list[shapely.LineString]:
    """Longest first; a shape is kept only when it adds new path to the kept ones."""
    kept: list[shapely.LineString] = []
    cover = None
    for line in sorted(lines, key=lambda g: g.length, reverse=True):
        if cover is not None and line.difference(cover).length <= NEW_PATH_SHARE * line.length:
            continue
        kept.append(line)
        buf = line.buffer(SAME_PATH_M)
        cover = buf if cover is None else cover.union(buf)
    return kept


def _line_key(short: str) -> tuple:
    """Natural order: 1, 2, 3, 3B, ..., 14; T1, T2, T3a; A..E."""
    prefix, num, rest = re.match(r"([^\d]*)(\d*)(.*)", short).groups()
    return (prefix.upper(), int(num) if num else -1, rest)


def build_lines(gtfs_dir: Path) -> dict[str, list[dict]]:
    """mode -> GeoJSON features, one MultiLineString per route, in WGS84."""
    con = duckdb.connect()

    def src(name: str) -> str:
        return (gtfs_dir / name).as_posix().replace("'", "''")

    routes = con.execute(
        f"""select route_id, route_short_name, route_long_name, route_type, route_color
            from read_csv('{src("routes.txt")}', all_varchar=true, header=true)"""
    ).fetchall()
    shapes_of: dict[str, list[str]] = defaultdict(list)
    for route_id, shape_id in con.execute(
        f"""select distinct route_id, shape_id
            from read_csv('{src("trips.txt")}', all_varchar=true, header=true)
            where coalesce(shape_id, '') <> ''"""
    ).fetchall():
        shapes_of[route_id].append(shape_id)

    to_l93 = Transformer.from_crs(4326, 2154, always_xy=True)
    to_wgs = Transformer.from_crs(2154, 4326, always_xy=True)
    raw: dict[str, shapely.LineString] = {}
    for shape_id, lons, lats in con.execute(
        f"""select shape_id,
                   list(cast(shape_pt_lon as double) order by cast(shape_pt_sequence as integer)),
                   list(cast(shape_pt_lat as double) order by cast(shape_pt_sequence as integer))
            from read_csv('{src("shapes.txt")}', all_varchar=true, header=true)
            group by shape_id"""
    ).fetchall():
        if len(lons) >= 2:
            x, y = to_l93.transform(np.asarray(lons), np.asarray(lats))
            raw[shape_id] = shapely.LineString(np.column_stack([x, y]))

    features: dict[str, list[dict]] = defaultdict(list)
    no_shape = 0
    for route_id, short, long_name, route_type, color in routes:
        mode = mode_of(route_type, short)
        tol = SIMPLIFY_M.get(mode, DEFAULT_SIMPLIFY_M)
        lines = [raw[s].simplify(tol) for s in shapes_of.get(route_id, []) if s in raw]
        lines = [g for g in lines if g.length > 0]
        if not lines:
            no_shape += 1
            continue
        parts = []
        for line in keep_paths(lines):
            xy = shapely.get_coordinates(line)
            lon, lat = to_wgs.transform(xy[:, 0], xy[:, 1])
            parts.append([[round(a, 5), round(b, 5)] for a, b in zip(lon, lat, strict=True)])
        features[mode].append(
            {
                "type": "Feature",
                "properties": {
                    "id": route_id,
                    "mode": mode,
                    "ligne": (short or "").strip(),
                    "nom": (long_name or "").strip(),
                    "couleur": f"#{color}" if re.fullmatch(r"[0-9A-Fa-f]{6}", color or "") else "#777777",
                },
                "geometry": {"type": "MultiLineString", "coordinates": parts},
            }
        )
    if no_shape:
        log.info("transit lines: %d route(s) without any shape skipped", no_shape)
    return features


def _station_label(mode: str, labels: set[str]) -> str:
    """"Métro 1, 4, 14", "RER A, B, D", "TER Normandie"; TER and the people movers carry
    their own names, so they get no mode prefix."""
    names = ", ".join(sorted(labels, key=_line_key))
    return names if mode in ("ter", "autre") else f"{MODES[mode]} {names}"


def build_stations(gtfs_dir: Path) -> list[dict]:
    """One point per IDFM parent station served by anything but bus, at the mean of the
    platforms those routes call at. A parent can also hold bus stops, which must not pull the
    point off the station: only the platforms of rail, metro, tram and cable count."""
    con = duckdb.connect()

    def src(name: str) -> str:
        return (gtfs_dir / name).as_posix().replace("'", "''")

    routes = {
        rid: (mode_of(rtype, short), (short or "").strip(), (long_name or "").strip())
        for rid, short, long_name, rtype in con.execute(
            f"""select route_id, route_short_name, route_long_name, route_type
                from read_csv('{src("routes.txt")}', all_varchar=true, header=true)
                where route_type <> '3'"""
        ).fetchall()
    }
    pairs = con.execute(
        f"""select distinct st.stop_id, t.route_id
            from read_csv('{src("stop_times.txt")}', all_varchar=true, header=true) st
            join read_csv('{src("trips.txt")}', all_varchar=true, header=true) t using (trip_id)
            join read_csv('{src("routes.txt")}', all_varchar=true, header=true) r using (route_id)
            where r.route_type <> '3'"""
    ).fetchall()
    stops = {
        sid: (name, float(lon), float(lat), parent)
        for sid, name, lon, lat, parent in con.execute(
            f"""select stop_id, stop_name, stop_lon, stop_lat, parent_station
                from read_csv('{src("stops.txt")}', all_varchar=true, header=true)"""
        ).fetchall()
    }

    groups: dict[str, dict] = defaultdict(lambda: {"pts": set(), "routes": set()})
    for stop_id, route_id in pairs:
        s = stops.get(stop_id)
        if s is None or route_id not in routes:
            continue
        g = groups[s[3] or stop_id]
        g["pts"].add((s[1], s[2]))
        g["routes"].add(route_id)
        g.setdefault("platform_name", s[0])  # if the parent row itself is missing

    features = []
    for parent, g in groups.items():
        by_mode: dict[str, set[str]] = defaultdict(set)
        for rid in g["routes"]:
            mode, short, long_name = routes[rid]
            by_mode[mode].add(long_name if mode == "ter" else short)
        lon = sum(p[0] for p in g["pts"]) / len(g["pts"])
        lat = sum(p[1] for p in g["pts"]) / len(g["pts"])
        props = {
            "id": parent,
            "nom": stops[parent][0] if parent in stops else g["platform_name"],
            "rank": sum(len(v) for v in by_mode.values()),
            "lignes": " · ".join(_station_label(m, by_mode[m]) for m in MODES if m in by_mode),
        }
        props.update({f"m_{m}": int(m in by_mode) for m in MODES if m != "bus"})
        features.append(
            {
                "type": "Feature",
                "properties": props,
                "geometry": {"type": "Point", "coordinates": [round(lon, 5), round(lat, 5)]},
            }
        )
    return sorted(features, key=lambda f: -f["properties"]["rank"])


def export_lines(paths: Paths, out: Path) -> str | None:
    """Write transit/{mode}.geojson and transit/index.json under `out`; returns the citation,
    or None when the IDFM feed is not unpacked (run `pipeline.cli commute` once)."""
    gtfs_dir = paths.raw / "gtfs" / FEED
    if not (gtfs_dir / "shapes.txt").exists():
        log.warning("transit lines: no %s, map ships without transit lines", gtfs_dir / "shapes.txt")
        return None
    features = build_lines(gtfs_dir)
    modes = []
    for key, label in MODES.items():
        feats = features.get(key, [])
        if not feats:
            continue
        path = out / "transit" / f"{key}.geojson"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        # one toggle per line name: IDFM splits some lines into several routes (TER Normandie x3)
        # and spells one region two ways ("Val de Loire", "Val-de-Loire")
        groups: dict[tuple, dict] = {}
        for f in feats:
            p = f["properties"]
            g = groups.setdefault(
                (p["ligne"], re.sub(r"[\s-]+", " ", p["nom"]).lower()),
                {"ids": [], "ligne": p["ligne"], "nom": p["nom"], "couleur": p["couleur"]},
            )
            g["ids"].append(p["id"])
        lines = sorted(groups.values(), key=lambda g: (_line_key(g["ligne"]), g["nom"]))
        modes.append({"key": key, "label": label, "routes": len(feats), "lines": lines})
        log.info("transit lines: %s %d routes, %.1f MB", key, len(feats), path.stat().st_size / 1e6)
    stations = build_stations(gtfs_dir)
    (out / "transit" / "stations.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": stations}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    log.info("transit stations: %d", len(stations))
    index = {"source": SOURCE, "modes": modes, "stations": "transit/stations.geojson"}
    (out / "transit" / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    return SOURCE
