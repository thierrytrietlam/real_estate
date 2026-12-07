"""Static-first serving (finding B3): marts exported to parquet + a JSON tree + GeoJSON that
the Next.js site reads directly. No database server, no API server in Phase 1.

Layout written under web/public/data, overridable with FRRE_WEB_DATA_DIR (and mirrored in
data/export for the R2 sync):
  manifest.json                                   available levels/periods/typologies, mode
  choropleth/{level}/{period_type}/{periode}/{typ}.json   {code: [median, n, lowConfidence]}
  series/{level}/{code}.json                      full time series for the side panel
  geo/communes.geojson                            contours of built departments (demo mode)
  geo/{iris,departements,regions}.geojson         the other levels, from CONTOURS-IRIS
  transit/{mode}.geojson, transit/index.json      public transport lines (IDFM GTFS shapes)
  meta/source_state.json, meta/backtest_*.json    freshness badge + methodology page
"""

from __future__ import annotations

import json
import os
import shutil
from collections import defaultdict
from pathlib import Path

import duckdb

from ingestion.common import REPO_ROOT, Config, Paths, log, read_source_state

WEB_DATA = REPO_ROOT / "web" / "public" / "data"


def web_data_dir() -> Path:
    """Published tree root, overridable like Paths (finding B4): a build must be able to target
    somewhere other than the live served directory."""
    return Path(os.environ.get("FRRE_WEB_DATA_DIR", WEB_DATA)).resolve()


def web_tiles_dir() -> Path:
    """Sibling of the published tree, so FRRE_WEB_DATA_DIR moves the tiles with the data
    instead of leaving manifest.mode probing the live checkout during an isolated run."""
    return web_data_dir().parent / "tiles"


def _table_exists(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    return bool(
        con.execute(
            "select 1 from information_schema.tables where table_name = ? limit 1", [name]
        ).fetchone()
    )


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


GEO_FILES = {
    "region": "regions.geojson",
    "departement": "departements.geojson",
    "commune": "communes.geojson",
    "iris": "iris.geojson",
}


def _dep_of(code: str) -> str:
    return code[:3] if code.startswith("97") else code[:2]


def _rounded(coords, nd: int = 5):
    """GeoJSON coordinates to ~1 m: full doubles triple the file for no visible gain."""
    if isinstance(coords[0], (int, float)):
        return [round(coords[0], nd), round(coords[1], nd)]
    return [_rounded(c, nd) for c in coords]


def _features(gdf, props: dict[str, str]) -> list[dict]:
    from shapely.geometry import mapping

    out = []
    for rec, geom in zip(gdf[list(props.values())].to_dict("records"), gdf.geometry, strict=True):
        g = mapping(geom)
        out.append(
            {
                "type": "Feature",
                "properties": {k: rec[c] for k, c in props.items()},
                "geometry": {"type": g["type"], "coordinates": _rounded(g["coordinates"])},
            }
        )
    return out


def _area_layers(
    cfg: Config, paths: Paths, departments: list[str], dep_info: dict[str, tuple]
) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """IRIS polygons of the built departments, and the department and region outlines
    dissolved from them, so every level the marts publish has a shape to colour.

    Returns (features per level, panel names per level); both empty without the IRIS GPKG.
    The GPKG is France metropolitaine only: DOM levels stay commune-only until their IRIS
    archives are pinned.
    """
    from ingestion.geo import _iris_dest

    gpkg = _iris_dest(cfg, paths)
    if not departments or not gpkg.exists():
        return {}, {}
    import geopandas as gpd

    where = " OR ".join(f"code_insee LIKE '{d}%'" for d in departments)
    gdf = gpd.read_file(gpkg, layer=cfg.iris.layer, where=where, engine="pyogrio")
    gdf["dep"] = gdf["code_insee"].map(_dep_of)
    gdf = gdf[gdf["dep"].isin(departments)].copy()
    gdf["reg"] = gdf["dep"].map(lambda d: dep_info.get(d, (None, "", None))[1])
    reg_names = {r: nr for _, r, nr in dep_info.values()}

    # dissolve drops null keys, so names are mapped after it, never grouped on
    deps = gdf[["dep", "geometry"]].dissolve(by="dep").reset_index()
    deps["nom"] = deps["dep"].map(lambda d: dep_info.get(d, (d,))[0])
    regs = gdf[["reg", "geometry"]].dissolve(by="reg").reset_index()
    regs["nom"] = regs["reg"].map(reg_names)
    # Lambert 93 metres: IRIS blocks in Paris are ~200 m, so 4 m keeps their shape
    gdf["geometry"] = gdf.geometry.simplify(4.0)
    deps["geometry"] = deps.geometry.simplify(25.0)
    regs["geometry"] = regs.geometry.simplify(60.0)

    layers = {
        "iris": _features(
            gdf.to_crs(4326),
            {"code": "code_iris", "nom": "nom_iris", "commune": "code_insee", "nom_commune": "nom_commune"},
        ),
        "departement": _features(deps.to_crs(4326), {"code": "dep", "nom": "nom"}),
        "region": _features(regs.to_crs(4326), {"code": "reg", "nom": "nom"}),
    }
    names = {
        "iris": {
            r["code_iris"]: {"nom": r["nom_iris"], "commune": r["code_insee"], "nom_commune": r["nom_commune"]}
            for r in gdf[["code_iris", "nom_iris", "code_insee", "nom_commune"]].to_dict("records")
        },
        "departement": {d: {"nom": nd, "region": r, "nom_region": nr} for d, (nd, r, nr) in dep_info.items()},
        "region": {r: {"nom": nr} for r, nr in reg_names.items()},
    }
    log.info("areas: %d IRIS, %d departements, %d regions", len(gdf), len(deps), len(regs))
    return layers, names


def _swap_dir(staged: Path, final: Path) -> None:
    """Publish a finished tree in one rename, the _next-then-swap idiom of the warehouse
    (finding B4). os.replace refuses a non-empty destination directory on Windows, so the live
    tree is renamed aside first and put back if the swap fails."""
    prev = final.with_name(final.name + "_prev")
    if prev.exists():
        shutil.rmtree(prev)
    if final.exists():
        os.replace(final, prev)
    try:
        os.replace(staged, final)
    except OSError:
        if prev.exists():
            os.replace(prev, final)
        raise
    shutil.rmtree(prev, ignore_errors=True)


def _build_tree(cfg: Config, paths: Paths, con: duckdb.DuckDBPyConnection, out: Path) -> None:
    """Write the complete published tree under `out`; the caller swaps it into place."""
    # ---- parquet dumps for R2 / reuse
    marts_dir = paths.export / "marts"
    marts_dir.mkdir(parents=True, exist_ok=True)
    for mart in ("mart_prices", "mart_price_history", "mart_loyers", "mart_asking", "mart_spread"):
        if _table_exists(con, mart):
            con.execute(
                f"copy (select * from {mart}) to '{(marts_dir / (mart + '.parquet')).as_posix()}' (format parquet)"
            )

    # ---- choropleth cells
    rows = con.execute(
        """
        select level, code, period_type, periode, typologie,
               median_prix_m2, n_ventes, confidence, p25_prix_m2, p75_prix_m2
        from mart_prices
        """
    ).fetchall()
    cells: dict[tuple, dict] = defaultdict(dict)
    periods: dict[str, set] = defaultdict(set)
    typologies: set[str] = set()
    levels: set[str] = set()
    for level, code, ptype, periode, typ, med, n, conf, _p25, _p75 in rows:
        cells[(level, ptype, periode, typ)][code] = [med, n, 1 if conf == "faible" else 0]
        periods[ptype].add(periode)
        typologies.add(typ)
        levels.add(level)
    for (level, ptype, periode, typ), mapping in cells.items():
        _write_json(out / "choropleth" / level / ptype / periode / f"{typ}.json", mapping)
    log.info("choropleth: %d cell files", len(cells))

    # ---- names reference
    names = {}
    dep_info: dict[str, tuple] = {}
    if _table_exists(con, "stg_dim_commune"):
        for code, nom, dep, reg, nom_dep, nom_reg in con.execute(
            "select code_insee, nom, code_departement, code_region, nom_departement, nom_region from stg_dim_commune"
        ).fetchall():
            names[code] = {"nom": nom, "dep": dep, "region": reg, "nom_dep": nom_dep, "nom_region": nom_reg}
            if dep and nom_dep:
                dep_info[dep] = (nom_dep, reg, nom_reg)

    departments_built = sorted({r[1] for r in rows if r[0] == "departement"})
    areas, level_names = _area_layers(cfg, paths, departments_built, dep_info)
    level_names["commune"] = names

    # ---- series per geography (panel + rollups)
    history = {}
    if _table_exists(con, "mart_price_history"):
        for code, periode, typ, med, _est, idx_used in con.execute(
            """select code, periode, typologie, median_prix_m2, is_estimated, index_used
               from mart_price_history where is_estimated"""
        ).fetchall():
            history.setdefault((code, typ), []).append([periode, med, idx_used])

    loyers = {}
    if _table_exists(con, "mart_loyers"):
        for code, typ, val in con.execute(
            "select code_insee, typologie, loyer_m2 from mart_loyers"
        ).fetchall():
            loyers.setdefault(code, {})[typ] = round(float(val), 2)

    series: dict[tuple, dict] = defaultdict(lambda: defaultdict(lambda: {"year": [], "quarter": []}))
    for level, code, ptype, periode, typ, med, n, conf, p25, p75 in rows:
        series[(level, code)][typ][ptype].append([periode, med, p25, p75, n, conf])
    for (level, code), typs in series.items():
        for typ in typs:
            typs[typ]["year"].sort()
            typs[typ]["quarter"].sort()
            est = history.get((code, typ))
            if est:
                typs[typ]["estimated"] = sorted(est)
        doc = {
            "level": level,
            "code": code,
            **level_names.get(level, {}).get(code, {}),
            "series": typs,
        }
        if level == "commune" and code in loyers:
            doc["loyers_m2"] = loyers[code]
        _write_json(out / "series" / level / f"{code}.json", doc)
    log.info("series: %d geography files", len(series))

    # ---- geojson (demo/static map path; PMTiles replaces it in CI full builds)
    from ingestion.geo import merge_contours

    non_covered = set(cfg.non_covered.departments)
    # Load the scope this build is about, not whatever a past download left in data/raw/geo
    # (finding A8). No departement rows means no measurable scope: keep the permissive behaviour.
    scope = sorted(set(departments_built) | non_covered) if departments_built else None
    fc = merge_contours(paths, departments=scope)
    kept = []
    shipped: set[str] = set()
    for f in fc["features"]:
        props = f.get("properties", {})
        code = props.get("code", "")
        dep = _dep_of(code)
        if departments_built and dep not in departments_built and dep not in non_covered:
            continue
        f["properties"] = {
            "code": code,
            "nom": props.get("nom", ""),
            "nc": 1 if dep in non_covered else 0,
        }
        kept.append(f)
        shipped.add(dep)
    _write_json(out / "geo" / "communes.geojson", {"type": "FeatureCollection", "features": kept})
    if non_covered - shipped:
        log.warning("no contours for non-covered %s: dropped from the legend", sorted(non_covered - shipped))
    for level, feats in areas.items():
        _write_json(out / "geo" / GEO_FILES[level], {"type": "FeatureCollection", "features": feats})
    geo_shipped = {lvl: f"geo/{GEO_FILES[lvl]}" for lvl in ("commune", *areas) if lvl in levels}

    # ---- public transport lines (one file per mode, loaded by the map on demand)
    from transit.lines import export_lines

    transit_cite = export_lines(paths, out)

    # ---- commute layer (one file per workplace)
    commute_dir = paths.stage / "commute"
    destinations = []
    if commute_dir.exists():
        from transit.commute import load_destinations

        labels = {d.key: d for d in load_destinations()}
        for f in sorted(commute_dir.glob("commute_*.parquet")):
            key = f.stem.replace("commute_", "")
            rows_c = con.execute(
                f"select code_insee, minutes, access_mode, stop_name, access_min, transit_min "
                f"from read_parquet('{f.as_posix()}')"
            ).fetchall()
            payload = {r[0]: [int(r[1]), r[2], r[3]] for r in rows_c}
            _write_json(out / "commute" / f"{key}.json", payload)
            dest = labels.get(key)
            destinations.append(
                {
                    "key": key,
                    "label": dest.label if dest else key,
                    "arrival_time": dest.arrival_time if dest else "09:00",
                    "communes": len(payload),
                    "max_minutes": max((v[0] for v in payload.values()), default=0),
                }
            )
        log.info("commute: %d destination files", len(destinations))

    # ---- meta + manifest
    state = read_source_state(paths)
    _write_json(out / "meta" / "source_state.json", state)
    for gate in ("p0", "p1", "p2", "p3"):
        src = paths.meta / f"backtest_{gate}.json"
        if src.exists():
            _write_json(out / "meta" / f"backtest_{gate}.json", json.loads(src.read_text(encoding="utf-8")))

    # Cite a source only when this build actually used it (finding B6: citations must be true).
    iris_used = bool(state.get("fact_sale", {}).get("iris_joined")) and "iris" in levels
    manifest = {
        "mode": "pmtiles" if (web_tiles_dir() / "communes.pmtiles").exists() else "geojson",
        "levels": sorted(levels),
        # level -> its contour file; a level without one is published as data only
        "geo": geo_shipped,
        "transit": "transit/index.json" if transit_cite else None,
        "typologies": sorted(typologies),
        "periods": {k: sorted(v) for k, v in periods.items()},
        "departments_built": departments_built,
        # Announce a grey zone only where a contour actually shipped (finding A8): the legend
        # must not promise geometry the map has no way to draw.
        "non_covered": {"departments": sorted(non_covered & shipped), "reason": cfg.non_covered.reason},
        "commute_destinations": destinations,
        "citations": [
            "DVF - DGFiP / Etalab (Licence Ouverte)",
            "Contours communaux: IGN / INSEE via geo.api.gouv.fr",
            "Contours IRIS: IGN / INSEE" if iris_used else None,
            "Indices Notaires-INSEE" if _table_exists(con, "mart_price_history") else None,
            "Estimations ANIL a partir des donnees du Groupe SeLoger et de leboncoin"
            if loyers else None,
            "Horaires GTFS via transport.data.gouv.fr" if destinations else None,
            transit_cite,
        ],
    }
    manifest["citations"] = [c for c in manifest["citations"] if c]
    _write_json(out / "manifest.json", manifest)


def export_all(cfg: Config, paths: Paths) -> None:
    con = duckdb.connect(str(paths.db_path), read_only=True)
    if not _table_exists(con, "mart_prices"):
        raise RuntimeError("mart_prices missing: run dbt first")

    # Build into a sibling _next tree and swap (finding B4): the old rmtree-then-write left the
    # site with no manifest.json and no meta/ whenever one input failed mid-export.
    out_data = web_data_dir()
    staged = out_data.with_name(out_data.name + "_next")
    if staged.exists():
        shutil.rmtree(staged)
    staged.mkdir(parents=True, exist_ok=True)
    try:
        _build_tree(cfg, paths, con, staged)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    _swap_dir(staged, out_data)

    # mirror for R2 sync, swapped the same way so a failed copy cannot half-empty it
    mirror = paths.export / "web_data"
    mirror_next = mirror.with_name(mirror.name + "_next")
    if mirror_next.exists():
        shutil.rmtree(mirror_next)
    shutil.copytree(out_data, mirror_next)
    _swap_dir(mirror_next, mirror)
    log.info("export complete -> %s (mirrored to %s)", out_data, mirror)
