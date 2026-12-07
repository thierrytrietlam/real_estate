"""fact_sale builder: COG harmonization + IRIS point-in-polygon join (plan step 5, finding O3).

Processes one staged (year, department) parquet at a time so a full-France run fits a
GitHub runner. The IRIS GPKG is read with a bbox filter per chunk, in Lambert 93.
When the GPKG is absent (typical local demo), code_iris stays null and everything else works:
commune, department and region marts do not need IRIS.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from ingestion.addresses import address_hash, build_address
from ingestion.common import REPO_ROOT, Config, Paths, log, thread_map, update_source_state
from ingestion.geo import load_cog_mapping

IRIS_CODE_CANDIDATES = ["CODE_IRIS", "code_iris", "IRIS"]

FACT_COLUMNS = [
    "id_mutation",
    "date_mutation",
    "annee",
    "trimestre",
    "nature_mutation",
    "valeur_fonciere",
    "type_local",
    "surface_reelle_bati",
    "nombre_pieces_principales",
    "id_parcelle",
    "lot1_numero",
    "code_insee",
    "code_iris",
    "code_departement",
    "longitude",
    "latitude",
]


def _iris_layer(gpkg: Path, wanted: str | None) -> str:
    import pyogrio

    layers = [name for name, _ in pyogrio.list_layers(gpkg)]
    if wanted and wanted in layers:
        return wanted
    for name in layers:
        if "iris" in name.lower():
            return name
    return layers[0]


def _apply_geocode_supplement(df: pd.DataFrame, paths: Paths) -> pd.DataFrame:
    """Fill missing coordinates from the cached residual geocoding results (finding O2).

    The lookup is index-safe on purpose: pandas merge returns a fresh RangeIndex, so the
    result is mapped back through addr_hash instead of positional alignment. Getting this
    wrong writes coordinates onto unrelated sales.
    """
    supplement_path = paths.stage / "geocode_supplement.parquet"
    if not supplement_path.exists() or "adresse_nom_voie" not in df.columns:
        return df
    mask = df["latitude"].isna() & df["adresse_nom_voie"].notna()
    if not mask.any():
        return df

    sup = pd.read_parquet(supplement_path)
    if sup.empty:
        return df
    sup = sup.drop_duplicates(subset=["addr_hash"]).set_index("addr_hash")

    sub = df.loc[mask]
    hashes = address_hash(build_address(sub))
    lat = hashes.map(sup["latitude"])
    lon = hashes.map(sup["longitude"])
    filled = lat.notna()
    if filled.any():
        df.loc[filled[filled].index, "latitude"] = lat[filled]
        df.loc[filled[filled].index, "longitude"] = lon[filled]
        log.info("geocode supplement filled %s rows", f"{int(filled.sum()):,}")
    return df


def _own_commune_iris(pts, polys, code_col: str) -> pd.Series:
    """IRIS of each point's OWN commune, for the matches the sjoin placed in a neighbour.

    94.7% of communes (32,941 of 34,788) hold exactly one IRIS, so the common case is a dict
    lookup with no spatial work; only multi-IRIS communes pay a nearest-polygon search, and
    that search is restricted to their own polygons. Communes absent from the GPKG millesime
    stay unmapped, which the caller reads as "keep the geometric match".
    """
    import geopandas as gpd

    commune = polys[code_col].astype(str).str[:5]
    lone = commune.map(commune.value_counts()) == 1
    out = pts["code_insee"].map(dict(zip(commune[lone], polys.loc[lone, code_col], strict=True)))
    todo = out.isna()
    for code in pts.loc[todo, "code_insee"].dropna().unique():
        own = polys.loc[commune == code, [code_col, "geometry"]]
        if own.empty:
            continue
        near = gpd.sjoin_nearest(pts.loc[todo & (pts["code_insee"] == code), ["geometry"]], own)
        near = near[~near.index.duplicated()]
        out.loc[near.index] = near[code_col].to_numpy()
    return out


def _join_iris(df: pd.DataFrame, gpkg: Path, layer: str, stats: dict | None = None) -> pd.Series:
    """Return a code_iris series aligned on df.index (nulls when no polygon matches).

    df must carry code_insee: the match is constrained to the sale's own commune. stats, when
    given, receives the reassignment count under "cross_commune" so the build can publish it
    (finding 1.4); each caller passes its own dict, so it stays thread safe under thread_map.
    """
    import geopandas as gpd
    import pyogrio

    pts = df[df["latitude"].notna() & df["longitude"].notna()]
    result = pd.Series(pd.NA, index=df.index, dtype="object")
    if pts.empty:
        return result
    gpts = gpd.GeoDataFrame(
        {"row_idx": pts.index, "code_insee": pts["code_insee"].to_numpy()},
        geometry=gpd.points_from_xy(pts["longitude"], pts["latitude"]),
        crs="EPSG:4326",
    ).to_crs("EPSG:2154")
    minx, miny, maxx, maxy = gpts.total_bounds
    pad = 2000  # meters
    polys = pyogrio.read_dataframe(
        gpkg, layer=layer, bbox=(minx - pad, miny - pad, maxx + pad, maxy + pad)
    )
    if polys.empty:
        return result
    code_col = next((c for c in IRIS_CODE_CANDIDATES if c in polys.columns), None)
    if code_col is None:
        raise ValueError(f"IRIS layer has no code column among {IRIS_CODE_CANDIDATES}: {list(polys.columns)}")
    if polys.crs is None:
        polys = polys.set_crs("EPSG:2154")
    elif polys.crs.to_epsg() != 2154:
        polys = polys.to_crs("EPSG:2154")
    joined = gpd.sjoin(gpts, polys[[code_col, "geometry"]], how="left", predicate="within")
    joined = joined.drop_duplicates(subset=["row_idx"])
    # An IRIS is a strict partition of ONE commune (0 of 48,512 polygons break it), so a
    # geometry-only match landing outside the sale's own commune is wrong by construction:
    # it published a neighbour's quartier. Reassign it, never drop it, the offsets are metres.
    outside = joined[code_col].notna() & (joined[code_col].astype(str).str[:5] != joined["code_insee"])
    if outside.any():
        own = _own_commune_iris(joined.loc[outside], polys, code_col)
        joined.loc[outside, code_col] = own.where(own.notna(), joined.loc[outside, code_col])
        log.info(
            "iris: %s cross-commune matches reassigned, %s commune(s) absent from the millesime",
            f"{int(outside.sum()):,}", int(own.isna().sum()),
        )
    if stats is not None:
        stats["cross_commune"] = int(outside.sum())
    result.loc[joined["row_idx"].to_numpy()] = joined[code_col].to_numpy()
    return result


def build_fact_sale(cfg: Config, paths: Paths) -> int:
    stage_dvf = paths.stage / "dvf"
    out_dir = paths.stage / "fact_sale"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.parquet"):
        old.unlink()

    cog = load_cog_mapping(paths)
    gpkg = Path(cfg.iris.local_path)
    if not gpkg.is_absolute():
        candidates = [REPO_ROOT / gpkg, paths.data / "raw" / "iris" / gpkg.name]
        gpkg = next((c for c in candidates if c.exists()), candidates[0])
    iris_available = gpkg.exists()
    layer = _iris_layer(gpkg, cfg.iris.layer) if iris_available else None
    if not iris_available:
        log.warning("IRIS GPKG absent (%s): code_iris will be null, commune-level marts unaffected", gpkg)

    files = sorted(stage_dvf.glob("*.parquet"))
    if not files:
        raise RuntimeError("no staged dvf parquet found, run ingestion first")

    def _one(f) -> tuple[int, int]:
        con = duckdb.connect()
        try:
            df = con.execute(f"select * from read_parquet('{f.as_posix()}')").df()
            df = _apply_geocode_supplement(df, paths)
            df["code_insee"] = df["code_commune"].map(lambda c: cog.get(c, c))
            df["annee"] = pd.to_datetime(df["date_mutation"]).dt.year.astype("Int64")
            df["trimestre"] = pd.to_datetime(df["date_mutation"]).dt.quarter.astype("Int64")
            stats: dict[str, int] = {}
            if iris_available:
                dwelling = df["type_local"].isin(["Maison", "Appartement"])
                iris_series = pd.Series(pd.NA, index=df.index, dtype="object")
                iris_series.loc[dwelling] = _join_iris(df.loc[dwelling], gpkg, layer, stats)
                df["code_iris"] = iris_series
            else:
                df["code_iris"] = pd.NA
            out = out_dir / f.name
            keep = df[[c for c in FACT_COLUMNS if c in df.columns]]
            con.register("chunk", keep)
            con.execute(
                f"copy (select * from chunk) to '{out.as_posix()}' (format parquet, compression zstd)"
            )
            con.unregister("chunk")
            log.info(
                "fact_sale %s: %s rows%s", f.stem, f"{len(keep):,}", "" if iris_available else " (iris null)"
            )
            return len(keep), stats.get("cross_commune", 0)
        finally:
            con.close()

    counted = thread_map(_one, files, label="fact-sale")
    total = sum(rows for rows, _ in counted)

    update_source_state(
        paths, "fact_sale",
        rows=total, status="built",
        iris_joined=iris_available,
        # published so a silent return of the cross-commune leak is visible without a rebuild
        iris_cross_commune=sum(cross for _, cross in counted),
        cog_mapping="table_de_passage" if cog else "identity_fallback",
    )
    return total
