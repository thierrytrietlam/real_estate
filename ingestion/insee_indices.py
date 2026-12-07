"""Notaires-INSEE quality-constant price indices via the keyless BDM SDMX endpoint (Phase 2).

The series list in config/sources.yml must contain VERIFIED idbanks taken from the insee.fr
series family 105071770 (apartments/houses, IDF departments, historic regions, agglos, zones
ABC, national). Nothing is fabricated here: with an empty list the adapter is a no-op and the
history mart stays disabled.

Finding A6 lives downstream: the backcast chains each commune median to the FINEST available
index, stores index_used and is_estimated, and the frontend renders estimates dashed.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import duckdb
import pandas as pd

from ingestion.common import Config, Paths, http_client, log, update_source_state


def _parse_sdmx(xml_text: str) -> pd.DataFrame:
    """SDMX-ML 2.1 StructureSpecificData parser.

    IDBANK is an attribute of <Series>, not a <Value id="IDBANK"> child, so it is read from
    the element attributes; that is what lets one batched response carry many series.
    OBS_STATUS is kept: "P" marks the newest quarter as provisional and "U" marks
    low-reliability points (mostly 2020-Q2, the COVID quarter).
    """
    root = ET.fromstring(xml_text)
    rows = []
    for series in root.iter():
        if not series.tag.endswith("Series"):
            continue
        idbank = series.attrib.get("IDBANK")
        title = series.attrib.get("TITLE_FR", "")
        for obs in series.iter():
            if not obs.tag.endswith("Obs"):
                continue
            period = obs.attrib.get("TIME_PERIOD")
            value = obs.attrib.get("OBS_VALUE")
            if period and value not in (None, "", "NaN"):
                rows.append(
                    {
                        "idbank_xml": idbank,
                        "titre_insee": title,
                        "periode": period,
                        "valeur": float(value),
                        "obs_status": obs.attrib.get("OBS_STATUS", ""),
                    }
                )
    return pd.DataFrame(rows)


def fetch_indices(cfg: Config, paths: Paths) -> int:
    if not cfg.insee.series:
        log.warning("insee_indices: no verified idbank configured, skipping (history mart stays off)")
        update_source_state(paths, "insee_indices", status="not_configured", rows=0)
        return 0

    # The endpoint accepts several idbanks joined by '+' in one call (',' returns 404),
    # so the whole family arrives in a handful of requests instead of one per series.
    by_idbank = {s.idbank: s for s in cfg.insee.series}
    batches = [list(by_idbank)[i : i + 25] for i in range(0, len(by_idbank), 25)]
    frames = []
    with http_client(timeout=180.0) as client:
        for batch in batches:
            url = f"{cfg.insee.bdm_sdmx_base}/{'+'.join(batch)}"
            resp = client.get(url, headers={"Accept": "application/xml"})
            resp.raise_for_status()
            df = _parse_sdmx(resp.text)
            if df.empty:
                log.warning("insee_indices: batch of %d returned no observations", len(batch))
                continue
            frames.append(df)

    if not frames:
        update_source_state(paths, "insee_indices", status="error", rows=0)
        raise RuntimeError("insee_indices: all configured series came back empty")

    out_dir = paths.stage / "insee_index"
    out_dir.mkdir(parents=True, exist_ok=True)
    all_df = pd.concat(frames, ignore_index=True)
    all_df["idbank"] = all_df["idbank_xml"]
    missing = set(all_df["idbank"].unique()) ^ set(by_idbank)
    if missing:
        log.warning("insee_indices: idbank mismatch between request and response: %s", sorted(missing))
    all_df["label"] = all_df["idbank"].map(lambda i: by_idbank[i].label if i in by_idbank else "")
    all_df["level"] = all_df["idbank"].map(lambda i: by_idbank[i].level if i in by_idbank else "")
    all_df["code"] = all_df["idbank"].map(lambda i: by_idbank[i].code if i in by_idbank else "")
    all_df["type_bien"] = all_df["idbank"].map(lambda i: by_idbank[i].type_bien if i in by_idbank else "")

    # Keep quarterly points only (format 2014-Q1); the backcast works on quarters and years.
    all_df = all_df[all_df["periode"].str.contains("Q", na=False)].copy()
    all_df["annee"] = all_df["periode"].str.slice(0, 4).astype(int)
    con = duckdb.connect()
    con.register("idx", all_df)
    out = out_dir / "insee_index.parquet"
    con.execute(f"copy (select * from idx) to '{out.as_posix()}' (format parquet)")
    provisional = int((all_df["obs_status"] == "P").sum())
    update_source_state(
        paths, "insee_indices",
        status="loaded", rows=len(all_df), series=int(all_df["idbank"].nunique()),
        period_start=str(all_df["periode"].min()), period_end=str(all_df["periode"].max()),
        provisional_points=provisional,
        citation=cfg.insee.citation, license=cfg.insee.license,
        note="quality-constant hedonic indices, base 100 = 2015, serie brute; the newest quarter "
             "is provisional (OBS_STATUS=P) and gets revised at each quarterly publication",
    )
    log.info(
        "insee_indices: %s observations across %d series (%s to %s)",
        f"{len(all_df):,}", all_df["idbank"].nunique(), all_df["periode"].min(), all_df["periode"].max(),
    )
    return len(all_df)
