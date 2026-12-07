"""DVF geolocated (Etalab) adapter.

Audit finding O1: id_mutation is NOT stable across releases, so refresh is a FULL RELOAD
of every year partition (DGFiP also back-adds late sales to older years). No upserts, ever.
Audit finding B5: release dates drift; check_release() compares the remote HEAD signature.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

from ingestion.common import (
    REPO_ROOT,
    Config,
    Paths,
    assert_columns,
    download,
    log,
    remote_signature,
    thread_map,
    update_source_state,
)

# Contract: columns we depend on downstream (geo-dvf CSV schema, Etalab).
REQUIRED_COLUMNS = [
    "id_mutation",
    "date_mutation",
    "nature_mutation",
    "valeur_fonciere",
    "code_commune",
    "code_departement",
    "type_local",
    "surface_reelle_bati",
    "nombre_pieces_principales",
    # A2 identifies a dwelling, not a row: DVF's grain is
    # (mutation, parcelle, local, nature de culture), so these two are what tell one
    # dwelling emitted several times from several genuine dwellings.
    "id_parcelle",
    "lot1_numero",
    "longitude",
    "latitude",
]

# Address parts kept for the residual geocoder (finding O2).
ADDRESS_COLUMNS = ["adresse_numero", "adresse_nom_voie", "code_postal", "nom_commune"]

VARCHAR_COLUMNS = [
    "id_mutation",
    "nature_mutation",
    "code_commune",
    "code_departement",
    "type_local",
    "adresse_numero",
    "adresse_nom_voie",
    "code_postal",
    "nom_commune",
    "ancien_code_commune",
    "id_parcelle",
    "lot1_numero",
]


def _year_url(cfg: Config, year: int, dep: str | None) -> str:
    base = cfg.dvf.base_url.rstrip("/")
    if dep:
        return f"{base}/{year}/departements/{dep}.csv.gz"
    return f"{base}/{year}/full.csv.gz"


def _raw_path(paths: Paths, year: int, dep: str | None):
    name = f"{dep}.csv.gz" if dep else "full.csv.gz"
    return paths.raw / "dvf" / str(year) / name


def download_release(cfg: Config, paths: Paths, force: bool = False) -> list[str]:
    """Snapshot the release files, in parallel (per department when run.departments is set).

    Live note (checked 2026-08): the geo-dvf publication is a ROLLING 5-YEAR window
    (currently 2021-2025). Older years 404. That is why finding B4 snapshots every
    release to R2: the archive keeps growing past the window from now on.
    """
    deps = cfg.run.departments or [None]
    tasks = [(year, dep) for year in cfg.run.years for dep in deps]

    def _one(task: tuple[int, str | None]) -> str | None:
        year, dep = task
        url = _year_url(cfg, year, dep)
        try:
            return str(download(url, _raw_path(paths, year, dep), force=force))
        except RuntimeError as exc:
            # A year outside the rolling window degrades gracefully.
            log.warning("skipping %s: %s", url, exc)
            return None

    saved = [p for p in thread_map(_one, tasks, label="dvf-dl") if p]
    update_source_state(
        paths,
        "dvf",
        license=cfg.dvf.license,
        citation=cfg.dvf.citation,
        files=len(saved),
        status="downloaded" if saved else "error",
    )
    return saved


def _convert_one(task: tuple[int, str | None, Path, Path]) -> tuple[int, int] | None:
    """One (year, dep) CSV -> typed parquet, on its own DuckDB connection (thread-safe)."""
    year, dep, src, out = task
    con = duckdb.connect()
    try:
        src_sql = src.as_posix().replace("'", "''")
        cols = [
            r[0]
            for r in con.execute(
                f"describe select * from read_csv('{src_sql}', header=true, sample_size=20000)"
            ).fetchall()
        ]
        assert_columns(cols, REQUIRED_COLUMNS, f"dvf {year} {dep or 'full'}")
        keep = REQUIRED_COLUMNS + [c for c in ADDRESS_COLUMNS if c in cols]
        types = {c: "VARCHAR" for c in VARCHAR_COLUMNS if c in cols}
        types.update(
            {
                "valeur_fonciere": "DOUBLE",
                "surface_reelle_bati": "DOUBLE",
                "nombre_pieces_principales": "DOUBLE",
                "longitude": "DOUBLE",
                "latitude": "DOUBLE",
                "date_mutation": "DATE",
            }
        )
        types_literal = "{" + ", ".join(f"'{c}': '{t}'" for c, t in types.items()) + "}"
        con.execute(
            f"""
            copy (
                select {", ".join(keep)}
                from read_csv('{src_sql}', header=true, types={types_literal}, sample_size=20000)
            ) to '{out.as_posix()}' (format parquet, compression zstd)
            """
        )
        n = con.execute(f"select count(*) from read_parquet('{out.as_posix()}')").fetchone()[0]
        log.info("staged dvf %s %s: %s rows", year, dep or "full", f"{n:,}")
        return year, int(n)
    finally:
        con.close()


def to_parquet(cfg: Config, paths: Paths) -> int:
    """Typed CSV -> parquet conversion with a schema contract check. Full rebuild (finding O1),
    parallel over (year, department) files."""
    stage_dir = paths.stage / "dvf"
    stage_dir.mkdir(parents=True, exist_ok=True)
    for old in stage_dir.glob("*.parquet"):
        old.unlink()

    deps = cfg.run.departments or [None]
    tasks = []
    for year in cfg.run.years:
        for dep in deps:
            src = _raw_path(paths, year, dep)
            if not src.exists():
                continue
            out = stage_dir / (f"{year}_{dep}.parquet" if dep else f"{year}_full.parquet")
            tasks.append((year, dep, src, out))

    results = [r for r in thread_map(_convert_one, tasks, label="dvf-parquet") if r]
    total = sum(n for _, n in results)
    years_seen = sorted({y for y, _ in results})

    update_source_state(
        paths,
        "dvf",
        rows=total,
        period_start=f"{min(years_seen)}-01" if years_seen else None,
        period_end=f"{max(years_seen)}-12" if years_seen else None,
        status="loaded" if total else "error",
    )
    if total == 0:
        raise RuntimeError("dvf: no rows staged, aborting")
    return total


def release_state_path() -> Path:
    """Committed location: data/ is gitignored, so the signature must live in the repo tree,
    otherwise every monthly run starts from an empty state and reports CHANGED forever."""
    return REPO_ROOT / "meta" / "dvf_release_state.json"


def check_release(cfg: Config, paths: Paths) -> bool:
    """Monthly checker (finding B5): compare the remote signature of the latest year file.

    Returns True when the remote changed since the committed state (a new release landed).
    """
    year = max(cfg.run.years)
    url = _year_url(cfg, year, None)
    sig = remote_signature(url)
    state_file = release_state_path()
    previous = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    changed = previous.get("signature") != sig
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        json.dumps({"url": url, "signature": sig, "changed": changed}, indent=2),
        encoding="utf-8",
    )
    update_source_state(paths, "dvf_release_check", url=url, changed=changed)
    log.info("dvf release check on %s: %s", url, "CHANGED" if changed else "unchanged")
    return changed
