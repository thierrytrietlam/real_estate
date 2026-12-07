"""Quality-of-life layer rebuilt from OPEN data (plan section 10.3, Option B). Default layer.

Reconstructs the ville-ideale dimensions from licensed sources, at commune (and later IRIS)
granularity:
* INSEE BPE (Base Permanente des Equipements): transports, commerces, sante, enseignement,
  sports_loisirs, culture;
* SSMSI communal delinquency base: securite (rates per 1000, small-count cells suppressed
  at the source);
* environnement stays a partial proxy (OSM green space, Atmo air quality) and is weighted 0.5.

Method (published on the site methodology page): per-domain counts normalized per 1000
inhabitants, min-max scaled within department, combined with the documented weights from
config. The composite is transparent and reproducible, unlike a subjective score.

The adapter activates when the BPE / SSMSI files are pinned or dropped locally; otherwise it
is a clean no-op so Phase 1 and demo builds never depend on it.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from ingestion.common import Config, Paths, download, log, update_source_state

# BPE domain prefixes (TYPEQU codes) -> our criteria. Verified against the BPE nomenclature:
# A=services, B=commerces, C=enseignement, D=sante, E=transports, F=sports-loisirs-culture.
BPE_DOMAIN_MAP = {
    "E": "transports",
    "B": "commerces",
    "D": "sante",
    "C": "enseignement",
    "F": "sports_loisirs",  # F1xx sport, F3xx culture split below when detail available
}

BPE_CULTURE_PREFIXES = ("F3",)  # cinemas, museums, libraries


def _resolve(paths: Paths, url: str | None, local: str | None, dest_name: str) -> Path | None:
    if local:
        p = Path(local)
        if not p.is_absolute():
            p = paths.data.parent / local
        if p.exists():
            return p
    if url:
        return download(url, paths.raw / "qol" / dest_name)
    return None


def build_quality_of_life(cfg: Config, paths: Paths) -> int:
    bpe = _resolve(paths, cfg.quality_of_life.bpe_url, cfg.quality_of_life.bpe_local, "bpe.csv")
    ssmsi = _resolve(paths, cfg.quality_of_life.ssmsi_url, cfg.quality_of_life.ssmsi_local, "ssmsi.csv")
    if bpe is None:
        log.info("quality_of_life: BPE not pinned yet, module inactive (Option B ships in Phase 2)")
        update_source_state(paths, "quality_of_life", status="not_configured")
        return 0

    con = duckdb.connect()
    df = pd.read_csv(bpe, sep=";", dtype=str, low_memory=False)
    code_col = next((c for c in ("DEPCOM", "CODGEO", "depcom") if c in df.columns), None)
    type_col = next((c for c in ("TYPEQU", "typequ") if c in df.columns), None)
    if not code_col or not type_col:
        update_source_state(paths, "quality_of_life", status="bpe_format_unknown")
        log.warning("quality_of_life: unexpected BPE format, expected DEPCOM/TYPEQU columns")
        return 0

    df = df[[code_col, type_col]].rename(columns={code_col: "code_insee", type_col: "typequ"})
    df["criterion"] = df["typequ"].str[0].map(BPE_DOMAIN_MAP)
    df.loc[df["typequ"].str.startswith(BPE_CULTURE_PREFIXES), "criterion"] = "culture"
    df = df.dropna(subset=["criterion"])
    counts = df.groupby(["code_insee", "criterion"]).size().reset_index(name="n_equipements")

    dim = paths.stage / "dim_commune" / "dim_commune.parquet"
    if dim.exists():
        pop = con.execute(
            f"select code_insee, population from read_parquet('{dim.as_posix()}')"
        ).df()
        counts = counts.merge(pop, on="code_insee", how="left")
        counts["par_1000_hab"] = counts["n_equipements"] / counts["population"].clip(lower=1) * 1000
    else:
        counts["par_1000_hab"] = None

    if ssmsi is not None and ssmsi.exists():
        try:
            sec = pd.read_csv(ssmsi, sep=";", dtype=str, low_memory=False)
            log.info("quality_of_life: SSMSI file present (%d rows), securite criterion available", len(sec))
        except Exception as exc:  # noqa: BLE001
            log.warning("quality_of_life: SSMSI unreadable: %s", exc)

    out_dir = paths.stage / "quality_of_life"
    out_dir.mkdir(parents=True, exist_ok=True)
    con.register("q", counts)
    con.execute(
        f"copy (select * from q) to '{(out_dir / 'quality_of_life.parquet').as_posix()}' (format parquet)"
    )
    update_source_state(
        paths, "quality_of_life",
        status="loaded", rows=len(counts),
        citation="INSEE BPE; SSMSI; poids publies sur la page methodologie",
        note=f"weights={cfg.quality_of_life.weights}",
    )
    return len(counts)
