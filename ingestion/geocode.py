"""Residual geocoding via the Geoplateforme batch CSV endpoint (audit findings O2, B2).

Etalab already geolocates most DVF rows through the cadastre parcel join. Only rows with
missing coordinates go through the geocoder, in chunks under the 200,000 line cap, throttled
well below the 50 rps limit, and cached by address hash so reruns cost nothing.
Rows scoring under min_score, or resolved coarser than street level, stay at commune level
(code_iris will be null for them, which the marts tolerate).
"""

from __future__ import annotations

import io
import time

import duckdb
import pandas as pd

from ingestion.addresses import address_hash, build_address
from ingestion.common import Config, Paths, http_client, log, update_source_state

CACHE_COLUMNS = ["addr_hash", "longitude", "latitude", "result_score", "result_type"]


def _load_cache(paths: Paths) -> pd.DataFrame:
    cache = paths.stage / "geocode_cache.parquet"
    if cache.exists():
        return pd.read_parquet(cache)
    return pd.DataFrame(columns=CACHE_COLUMNS)


def _save_cache(paths: Paths, df: pd.DataFrame) -> None:
    df.drop_duplicates(subset=["addr_hash"], keep="last").to_parquet(
        paths.stage / "geocode_cache.parquet", index=False
    )


def geocode_residuals(cfg: Config, paths: Paths, max_rows: int | None = None) -> int:
    """Geocode staged DVF rows lacking coordinates; write a supplement parquet keyed by hash."""
    con = duckdb.connect()
    stage_glob = (paths.stage / "dvf").as_posix() + "/*.parquet"
    # Raw parts only: the address string and its hash are built by ingestion.addresses,
    # the same helper spatial/iris_join.py uses to look the results back up.
    residuals = con.execute(
        f"""
        select distinct adresse_numero, adresse_nom_voie, code_postal, nom_commune
        from read_parquet('{stage_glob}', union_by_name=true)
        where latitude is null and adresse_nom_voie is not null
        """
    ).df()
    if residuals.empty:
        log.info("geocode: no residual rows")
        update_source_state(paths, "geocoder", status="nothing_to_do", rows=0)
        return 0

    residuals["adresse"] = build_address(residuals)
    residuals = residuals[residuals["adresse"].str.len() > 0]
    residuals["addr_hash"] = address_hash(residuals["adresse"])
    cache = _load_cache(paths)
    todo = residuals[~residuals["addr_hash"].isin(set(cache["addr_hash"]))].copy()
    if max_rows:
        todo = todo.head(max_rows)
    log.info("geocode: %s residual addresses, %s not in cache", f"{len(residuals):,}", f"{len(todo):,}")

    new_rows: list[pd.DataFrame] = []
    chunk_size = min(cfg.geocoder.chunk_rows, 100000)
    with http_client(timeout=600.0) as client:
        for start in range(0, len(todo), chunk_size):
            chunk = todo.iloc[start : start + chunk_size]
            payload = chunk[["addr_hash", "adresse"]]
            buf = io.StringIO()
            payload.to_csv(buf, index=False)
            files = {"data": ("chunk.csv", buf.getvalue().encode("utf-8"), "text/csv")}
            # Repeated form fields must be dict-of-list here: httpx types multipart `data` as a
            # Mapping, so a list of tuples raises before the request is even sent.
            data = {
                "columns": "adresse",
                "result_columns": ["result_score", "result_type", "longitude", "latitude"],
            }
            resp = client.post(cfg.geocoder.batch_csv_url, files=files, data=data)
            resp.raise_for_status()
            got = pd.read_csv(io.StringIO(resp.text), dtype={"addr_hash": str})
            keep = got[["addr_hash", "longitude", "latitude", "result_score", "result_type"]]
            new_rows.append(keep)
            log.info("geocode: chunk %d/%d done", start // chunk_size + 1, (len(todo) - 1) // chunk_size + 1)
            time.sleep(1.0)  # one batch request at a time, far below the rps cap

    if new_rows:
        cache = pd.concat([cache, *new_rows], ignore_index=True)
        _save_cache(paths, cache)

    accepted = cache[
        (cache["result_score"] >= cfg.geocoder.min_score)
        & (cache["result_type"].isin(cfg.geocoder.accepted_types))
    ]
    supplement = residuals.merge(accepted, on="addr_hash", how="inner")[
        ["addr_hash", "adresse", "longitude", "latitude", "result_score", "result_type"]
    ]
    out = paths.stage / "geocode_supplement.parquet"
    supplement.to_parquet(out, index=False)
    update_source_state(
        paths, "geocoder",
        status="loaded", rows=int(len(supplement)),
        note=f"accepted at score >= {cfg.geocoder.min_score}, types {cfg.geocoder.accepted_types}",
    )
    log.info("geocode: %s addresses accepted", f"{len(supplement):,}")
    return len(supplement)
