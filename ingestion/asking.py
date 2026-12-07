"""Asking-price adapter interface (Phase 3).

Legal position (plan section 1.2, audit finding A7): no portal offers a free public API and
French case law protects portal databases (Cour de cassation, 2022-10-05, n 21-16.307).
The ONLY implemented path is a licensed aggregator feed (Stream Estate, Melo, Yanport, ...).
There is deliberately no scraping code in this repository.

The adapter contract keeps the platform source-agnostic: any provider maps into the same
conformed frame (code_insee, periode, typologie, asking_median_m2, n_listings, source).
"""

from __future__ import annotations

import os
from typing import Protocol

import duckdb
import pandas as pd

from ingestion.common import Config, Paths, log, update_source_state

ASKING_SCHEMA = ["code_insee", "periode", "typologie", "asking_median_m2", "n_listings", "source"]


class AskingSource(Protocol):
    name: str

    def fetch(self, periode: str) -> pd.DataFrame:
        """Return a frame matching ASKING_SCHEMA for one period (YYYY-Qn or YYYY-MM)."""
        ...


class NullSource:
    """Default source while no aggregator subscription exists. Always empty, never fails."""

    name = "null"

    def fetch(self, periode: str) -> pd.DataFrame:  # noqa: ARG002
        return pd.DataFrame(columns=ASKING_SCHEMA)


class AggregatorSource:
    """Licensed aggregator client skeleton.

    Endpoints and payloads differ per provider, so the concrete mapping is written at
    subscription time. The class validates credentials and enforces the output contract.
    """

    def __init__(self, cfg: Config):
        self.name = cfg.asking.provider or "aggregator"
        self.base_url = os.environ.get(cfg.asking.base_url_env, "")
        self.api_key = os.environ.get(cfg.asking.api_key_env, "")
        if not self.base_url or not self.api_key:
            raise RuntimeError(
                "AggregatorSource needs credentials: set "
                f"{cfg.asking.base_url_env} and {cfg.asking.api_key_env} (GitHub Actions secrets in CI)."
            )

    def fetch(self, periode: str) -> pd.DataFrame:
        raise NotImplementedError(
            "Map your provider's listing endpoint to ASKING_SCHEMA here after subscribing "
            "(Stream Estate Starter is the priced default, see plan section 7 Phase 3)."
        )


def get_source(cfg: Config) -> AskingSource:
    if cfg.asking.enabled:
        return AggregatorSource(cfg)
    return NullSource()


def ingest_asking(cfg: Config, paths: Paths, periode: str) -> int:
    source = get_source(cfg)
    df = source.fetch(periode)
    missing = [c for c in ASKING_SCHEMA if c not in df.columns]
    if missing:
        raise ValueError(f"asking source {source.name} broke the contract, missing {missing}")
    if df.empty:
        log.info("asking: source %s returned nothing for %s (Phase 3 not active)", source.name, periode)
        update_source_state(paths, "asking", status="inactive", rows=0)
        return 0
    out_dir = paths.stage / "asking"
    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.register("a", df)
    out = out_dir / f"asking_{periode.replace('-', '_')}.parquet"
    con.execute(f"copy (select * from a) to '{out.as_posix()}' (format parquet)")
    update_source_state(paths, "asking", status="loaded", rows=len(df), provider=source.name)
    return len(df)
