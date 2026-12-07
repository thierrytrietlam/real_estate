"""Map transit lines: mode split, shape pruning, and the GTFS -> GeoJSON path on a tiny feed."""

from __future__ import annotations

import json

import shapely

from ingestion.common import Paths
from transit.lines import build_lines, build_stations, export_lines, keep_paths, mode_of


def test_mode_of_splits_idfm_route_types():
    assert mode_of("1", "14") == "metro"
    assert mode_of("2", "A") == "rer"
    assert mode_of("2", "H") == "train"  # Transilien
    assert mode_of("2", "TER") == "ter"
    assert mode_of("0", "T3a") == "tram"
    assert mode_of("0", "ORLYVAL") == "autre"  # people mover typed as tram in IDFM
    assert mode_of("3", "172") == "bus"
    assert mode_of("6", "C1") == "autre"
    assert mode_of("7", "FUN") == "autre"


def test_keep_paths_drops_return_trips_and_partial_runs_but_keeps_branches():
    trunk = shapely.LineString([(0, 0), (10_000, 0)])
    back = shapely.LineString([(9_900, 5), (0, 5)])  # the return direction, 5 m aside
    short = shapely.LineString([(2_000, 0), (6_000, 0)])  # a short run inside the trunk
    branch = shapely.LineString([(5_000, 0), (5_000, 4_000)])  # a real fork
    kept = keep_paths([short, back, branch, trunk])
    assert len(kept) == 2
    assert kept[0].equals(trunk)  # longest first
    assert kept[1].equals(branch)


def _feed(tmp_path):
    d = tmp_path / "raw" / "gtfs" / "idfm"
    d.mkdir(parents=True)
    (d / "routes.txt").write_text(
        "route_id,route_short_name,route_long_name,route_type,route_color\n"
        "R1,A,A,2,EB2132\n"
        "B1,172,172,3,\n",
        encoding="utf-8",
    )
    (d / "trips.txt").write_text(
        "route_id,service_id,trip_id,shape_id\nR1,s,t1,S1\nR1,s,t2,S1\nB1,s,t3,S2\n",
        encoding="utf-8",
    )
    # points written out of order: the builder must sort on shape_pt_sequence
    (d / "shapes.txt").write_text(
        "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence\n"
        "S1,48.90,2.40,2\nS1,48.80,2.20,0\nS1,48.85,2.30,1\n"
        "S2,48.70,2.10,0\nS2,48.71,2.12,1\n",
        encoding="utf-8",
    )
    # STA1 holds a rail platform P1 and a bus stop P3 far away; P2 is a platform without parent
    (d / "stops.txt").write_text(
        "stop_id,stop_name,stop_lon,stop_lat,location_type,parent_station\n"
        "STA1,Gare A,2.0,48.0,1,\n"
        "P1,Gare A quai,2.1,48.1,0,STA1\n"
        "P2,Halte B,2.3,48.3,0,\n"
        "P3,Gare A bus,3.0,49.0,0,STA1\n"
        "P4,Arret C,3.1,49.1,0,\n",
        encoding="utf-8",
    )
    (d / "stop_times.txt").write_text(
        "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "t1,08:00:00,08:00:00,P1,1\nt1,08:10:00,08:10:00,P2,2\n"
        "t2,09:00:00,09:00:00,P1,1\nt2,09:10:00,09:10:00,P2,2\n"
        "t3,08:00:00,08:00:00,P3,1\nt3,08:05:00,08:05:00,P4,2\n",
        encoding="utf-8",
    )
    return d


def test_build_lines_orders_points_and_tags_each_route(tmp_path):
    feats = build_lines(_feed(tmp_path))
    rer = feats["rer"][0]
    assert rer["properties"] == {"id": "R1", "mode": "rer", "ligne": "A", "nom": "A", "couleur": "#EB2132"}
    pts = rer["geometry"]["coordinates"][0]
    assert pts[0] == [2.2, 48.8] and pts[-1] == [2.4, 48.9]
    assert feats["bus"][0]["properties"]["couleur"] == "#777777"  # no colour in the feed


def test_build_stations_sits_on_the_rail_platforms_and_skips_bus_stops(tmp_path):
    feats = {f["properties"]["id"]: f for f in build_stations(_feed(tmp_path))}
    assert set(feats) == {"STA1", "P2"}  # P4 is served by bus only
    sta = feats["STA1"]
    assert sta["geometry"]["coordinates"] == [2.1, 48.1]  # the bus stop at (3.0, 49.0) does not pull it
    assert sta["properties"]["nom"] == "Gare A"
    assert sta["properties"]["lignes"] == "RER A"
    assert sta["properties"]["m_rer"] == 1 and sta["properties"]["m_metro"] == 0
    assert feats["P2"]["properties"]["nom"] == "Halte B"  # no parent row: the platform names it


def test_export_lines_skips_cleanly_without_the_feed(tmp_path):
    assert export_lines(Paths(root=tmp_path), tmp_path / "out") is None
    assert not (tmp_path / "out").exists()


def test_export_lines_writes_one_file_per_mode_and_an_index(tmp_path):
    _feed(tmp_path)  # Paths(root=tmp_path).raw == tmp_path / "raw"
    out = tmp_path / "out"
    cite = export_lines(Paths(root=tmp_path), out)
    assert cite and "Île-de-France Mobilités" in cite
    index = json.loads((out / "transit" / "index.json").read_text(encoding="utf-8"))
    assert [m["key"] for m in index["modes"]] == ["rer", "bus"]
    assert index["stations"] == "transit/stations.geojson"
    assert (out / "transit" / "stations.geojson").exists()
    assert index["modes"][0]["lines"] == [{"ids": ["R1"], "ligne": "A", "nom": "A", "couleur": "#EB2132"}]
    assert (out / "transit" / "rer.geojson").exists() and (out / "transit" / "bus.geojson").exists()
