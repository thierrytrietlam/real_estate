"""Shared ingestion plumbing: config, paths, HTTP, checksums, source_state.

Every source adapter follows the same interface (plan section 2.1):
extract -> validate (pydantic contracts) -> load (parquet), then records its
state in meta.source_state so one failed source degrades gracefully.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import httpx
import yaml
from pydantic import BaseModel, Field

log = logging.getLogger("frre")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- config


class RunCfg(BaseModel):
    years: list[int]
    departments: list[str] = Field(default_factory=list)
    geocode_residuals: bool = False


class DvfCfg(BaseModel):
    base_url: str
    license: str = "Licence Ouverte 2.0"
    citation: str = "DVF - DGFiP / Etalab"


class GeoCfg(BaseModel):
    api_base: str
    license: str = ""
    citation: str = ""


class InseeSeriesCfg(BaseModel):
    idbank: str
    label: str = ""
    level: str  # departement | region | agglo | province | national
    code: str = ""
    type_bien: str = "ensemble"


class InseeCfg(BaseModel):
    cog_passage_url: str | None = None
    cog_passage_local: str | None = None
    bdm_sdmx_base: str
    series: list[InseeSeriesCfg] = Field(default_factory=list)
    license: str = ""
    citation: str = ""


class IrisCfg(BaseModel):
    archive_url: str | None = None
    local_path: str = "data/raw/iris/CONTOURS-IRIS.gpkg"
    layer: str | None = None
    license: str = ""
    citation: str = ""


class GeocoderCfg(BaseModel):
    batch_csv_url: str
    rps_limit: int = 40
    chunk_rows: int = 100000
    min_score: float = 0.65
    accepted_types: list[str] = Field(default_factory=lambda: ["housenumber", "street"])


class LoyersCfg(BaseModel):
    datagouv_api: str
    dataset_slug: str
    fallback_search: str = ""
    encoding: str = "latin-1"
    csv_sep: str = ";"
    license: str = ""
    citation: str = ""


class QolCfg(BaseModel):
    bpe_url: str | None = None
    bpe_local: str | None = None
    ssmsi_url: str | None = None
    ssmsi_local: str | None = None
    weights: dict[str, float] = Field(default_factory=dict)


class AskingCfg(BaseModel):
    enabled: bool = False
    provider: str | None = None
    base_url_env: str = "FRRE_AGGREGATOR_BASE_URL"
    api_key_env: str = "FRRE_AGGREGATOR_KEY"


class VilleIdealeCfg(BaseModel):
    enabled: bool = False
    permission_file: str = "meta/permissions/ville_ideale.yml"
    citation: str = ""


class BacktestCfg(BaseModel):
    stats_dvf_dataset_slug: str = "statistiques-dvf"
    p1_min_sales: int = 30
    p1_tolerance_pct: float = 3.0
    p1_median_gate_pct: float = 3.0
    p1_offender_min_sales: int = 100
    p1_max_offender_share: float = 0.15
    p3_gate_departement_pct: float = 5.0
    p3_gate_large_commune_pct: float = 8.0
    p3_gate_small_commune_pct: float = 15.0


class NonCoveredCfg(BaseModel):
    departments: list[str]
    reason: str


class Config(BaseModel):
    millesimes: dict[str, Any]
    run: RunCfg
    dvf: DvfCfg
    geo: GeoCfg
    insee: InseeCfg
    iris: IrisCfg
    geocoder: GeocoderCfg
    loyers: LoyersCfg
    quality_of_life: QolCfg
    asking: AskingCfg
    ville_ideale: VilleIdealeCfg
    backtest: BacktestCfg
    non_covered: NonCoveredCfg
    alerts: dict[str, Any] = Field(default_factory=dict)


def load_config(path: Path | None = None) -> Config:
    cfg_path = path or Path(os.environ.get("FRRE_CONFIG", REPO_ROOT / "config" / "sources.yml"))
    with open(cfg_path, encoding="utf-8") as fh:
        return Config.model_validate(yaml.safe_load(fh))


# ---------------------------------------------------------------- paths


class Paths:
    """All data lives under one root, overridable with FRRE_DATA_DIR (used by tests and CI)."""

    def __init__(self, root: Path | None = None):
        self.data = Path(os.environ.get("FRRE_DATA_DIR", REPO_ROOT / "data")).resolve()
        if root is not None:
            self.data = Path(root).resolve()
        self.raw = self.data / "raw"
        self.stage = self.data / "stage"
        self.warehouse = self.data / "warehouse"
        self.export = self.data / "export"
        self.meta = self.data / "meta"

    def ensure(self) -> Paths:
        for p in (self.raw, self.stage, self.warehouse, self.export, self.meta):
            p.mkdir(parents=True, exist_ok=True)
        return self

    @property
    def db_path(self) -> Path:
        return Path(os.environ.get("FRRE_DB_PATH", self.warehouse / "french_re.duckdb"))


def connect(paths: Paths, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    paths.warehouse.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(paths.db_path), read_only=read_only)


# ---------------------------------------------------------------- parallel helpers


def worker_count() -> int:
    return max(1, int(os.environ.get("FRRE_WORKERS", "6")))


def thread_map(fn, items, workers: int | None = None, label: str = "task"):
    """Run fn over items in a thread pool, keep input order, re-raise the first error.

    Network downloads and per-file DuckDB/GeoPandas conversions release the GIL, so
    threads give a real speedup without multiprocessing overhead.
    """
    from concurrent.futures import ThreadPoolExecutor

    items = list(items)
    if not items:
        return []
    n = min(workers or worker_count(), len(items))
    if n == 1:
        return [fn(it) for it in items]
    with ThreadPoolExecutor(max_workers=n, thread_name_prefix=f"frre-{label}") as pool:
        return list(pool.map(fn, items))


# ---------------------------------------------------------------- http


def http_client(timeout: float = 120.0) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": "french-realestate-study/0.1 (+contact: repo owner; non-commercial research)"},
    )


def file_sha256(path: Path) -> str:
    """Digest a snapshot in 1 MB chunks: a GTFS feed is 1.9 GB and must not land in memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path, force: bool = False, retries: int = 3) -> Path:
    """Stream a file to dest, write a .sha256 sidecar (audit finding B4: reproducible snapshots)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    sidecar = dest.with_suffix(dest.suffix + ".sha256")
    if dest.exists() and sidecar.exists() and not force:
        # B4 only holds if the sidecar is checked: an unverified cache serves a truncated
        # snapshot forever, and a truncated snapshot is exactly what a killed run leaves.
        if file_sha256(dest) == sidecar.read_text(encoding="utf-8").strip():
            log.info("cached %s", dest.name)
            return dest
        log.warning("cache digest mismatch for %s, re-downloading", dest.name)
    last_err: Exception | None = None
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        try:
            digest = hashlib.sha256()
            with http_client() as client, client.stream("GET", url) as resp:
                resp.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1 << 20):
                        fh.write(chunk)
                        digest.update(chunk)
            tmp.replace(dest)
            sidecar.write_text(digest.hexdigest(), encoding="utf-8")
            log.info("downloaded %s (%.1f MB)", dest.name, dest.stat().st_size / 1e6)
            return dest
        except Exception as exc:  # noqa: BLE001
            tmp.unlink(missing_ok=True)  # a half written .part must never survive into the next attempt
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 0
            if 400 <= status < 500 and status != 429:
                # A 404 never becomes a 200 (DVF 404s every year outside the rolling window), so give
                # up now. Still a RuntimeError: dvf and backtest catch that to degrade gracefully.
                raise RuntimeError(f"download failed, HTTP {status}: {url}") from exc
            last_err = exc
            log.warning("attempt %d/%d failed for %s: %s", attempt, retries, url, exc)
            time.sleep(2 * attempt)
    raise RuntimeError(f"download failed after {retries} attempts: {url}") from last_err


def remote_signature(url: str) -> dict[str, str]:
    """HEAD request signature (etag, length, last-modified) for the release checker (finding B5)."""
    with http_client(timeout=60.0) as client:
        resp = client.head(url)
        resp.raise_for_status()
        return {
            "etag": resp.headers.get("etag", ""),
            "content_length": resp.headers.get("content-length", ""),
            "last_modified": resp.headers.get("last-modified", ""),
        }


# ---------------------------------------------------------------- source_state


# thread_map exists to load sources concurrently and this is a read-modify-write: unguarded,
# 40 concurrent writers lost 26 to 40 of 40 entries and raised JSONDecodeError from the read.
_STATE_LOCK = threading.Lock()


def update_source_state(paths: Paths, source: str, **fields: Any) -> None:
    """Merge one source's state into data/meta/source_state.json (feeds freshness badges)."""
    paths.meta.mkdir(parents=True, exist_ok=True)
    state_file = paths.meta / "source_state.json"
    with _STATE_LOCK:
        state = read_source_state(paths)
        entry = state.get(source, {})
        entry.update(fields)
        entry["last_update_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
        state[source] = entry
        tmp = state_file.with_suffix(state_file.suffix + ".part")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, state_file)  # publish whole, so a reader never sees a half written file


def read_source_state(paths: Paths) -> dict[str, Any]:
    state_file = paths.meta / "source_state.json"
    if not state_file.exists():
        return {}
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        # export aborts on a corrupt state file; a stale freshness badge is the cheaper failure
        log.warning("source_state.json is unreadable, treating as empty")
        return {}


# ---------------------------------------------------------------- contracts


def assert_columns(present: list[str], required: list[str], source: str) -> None:
    missing = [c for c in required if c not in present]
    if missing:
        raise ValueError(f"{source}: schema contract broken, missing columns {missing}")
