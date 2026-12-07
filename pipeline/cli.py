"""Pipeline orchestrator.

Usage (from the repo root, inside the uv environment):

    python -m pipeline.cli all                      # demo build with config defaults (dept 78)
    python -m pipeline.cli all --departments 78 75  # multi-department build
    python -m pipeline.cli all --full               # full France (CI)
    python -m pipeline.cli release-check            # monthly DVF release checker (finding B5)

Steps can run individually: ingest, geocode, spatial, dbt, backtest, export.
Every dbt rebuild targets a _next warehouse then swaps atomically after tests pass (finding B4).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

from ingestion import dvf, geo, geocode, insee_indices, loyers
from ingestion.common import REPO_ROOT, Config, Paths, load_config, log


def _apply_overrides(cfg: Config, args: argparse.Namespace) -> Config:
    if getattr(args, "full", False):
        cfg.run.departments = []
    elif getattr(args, "departments", None):
        cfg.run.departments = list(args.departments)
    if getattr(args, "years", None):
        cfg.run.years = sorted(int(y) for y in args.years)
    return cfg


def step_ingest(cfg: Config, paths: Paths, force: bool = False) -> None:
    geo.fetch_communes(cfg, paths)
    geo.fetch_contours(cfg, paths)
    geo.build_cog_passage(cfg, paths)
    geo.fetch_iris(cfg, paths)
    dvf.download_release(cfg, paths, force=force)
    dvf.to_parquet(cfg, paths)


def step_geocode(cfg: Config, paths: Paths, max_rows: int | None = None) -> None:
    geocode.geocode_residuals(cfg, paths, max_rows=max_rows)


def step_spatial(cfg: Config, paths: Paths) -> None:
    from spatial.iris_join import build_fact_sale

    build_fact_sale(cfg, paths)


def _dbt_cmd() -> list[str]:
    exe = shutil.which("dbt")
    if exe:
        return [exe]
    return [sys.executable, "-m", "dbt.cli.main"]


def step_dbt(cfg: Config, paths: Paths, select: str | None = None) -> None:
    """dbt build into a _next warehouse, atomic swap on success (finding B4)."""
    final_db = paths.db_path
    next_db = final_db.with_name(final_db.stem + "_next.duckdb")
    if next_db.exists():
        next_db.unlink()
    if select and final_db.exists():
        # A selection rebuilds part of the DAG only: seed _next from the live warehouse so the
        # swap adds the rebuilt models instead of publishing an almost empty database (finding B4).
        shutil.copy2(final_db, next_db)

    dbt_vars = {
        "loyers_enabled": (paths.stage / "loyers").exists(),
        "history_enabled": (paths.stage / "insee_index").exists(),
        "asking_enabled": (paths.stage / "asking").exists(),
    }
    env = os.environ.copy()
    env["FRRE_DB_PATH"] = str(next_db)
    env["FRRE_DATA_DIR"] = paths.data.as_posix()
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "0"

    cmd = _dbt_cmd() + [
        "build",
        "--project-dir", str(REPO_ROOT / "dbt"),
        "--profiles-dir", str(REPO_ROOT / "dbt"),
        "--vars", json.dumps(dbt_vars),
    ]
    if select:
        cmd += ["--select", select]
    log.info("running: %s", " ".join(cmd))
    result = subprocess.run(cmd, env=env, cwd=REPO_ROOT)
    if result.returncode != 0:
        raise SystemExit(f"dbt build failed ({result.returncode}); warehouse NOT swapped")

    next_db.replace(final_db)
    log.info("warehouse swapped atomically -> %s", final_db)


def step_backtest(
    cfg: Config,
    paths: Paths,
    with_p1: bool = False,
    accept_volume: bool = False,
    allow_scope_change: bool = False,
) -> None:
    """P0 and P2 always run; P1 on request; P3 whenever the indices needed by it are staged."""
    from backtest import p0_volume, p2_anchors

    rc = p0_volume.run(cfg, paths, accept=accept_volume, allow_scope_change=allow_scope_change)
    rc |= p2_anchors.run(cfg, paths)
    if with_p1:
        from backtest import p1_internal_consistency

        rc |= p1_internal_consistency.run(cfg, paths)
    if (paths.stage / "insee_index" / "insee_index.parquet").exists():
        from backtest import p3_backcast

        rc |= p3_backcast.run(cfg, paths)
    if rc != 0:
        raise SystemExit("backtest gate FAILED, publication blocked (plan section 6)")


def step_export(cfg: Config, paths: Paths) -> None:
    from export.export_marts import export_all

    export_all(cfg, paths)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--departments", nargs="*", help="restrict to these departments (demo)")
        p.add_argument("--years", nargs="*", help="restrict years")
        p.add_argument("--full", action="store_true", help="full France")

    # Only ingest (dvf/geo downloads) and backtest (P0 baseline scope) read cfg.run.departments
    # and cfg.run.years; on the other steps the flags parsed fine and restricted nothing.
    for name in ("all", "ingest", "geocode", "spatial", "dbt", "backtest", "export"):
        p = sub.add_parser(name)
        if name in ("all", "ingest", "backtest"):
            add_common(p)
        if name in ("all", "ingest"):
            p.add_argument("--force", action="store_true", help="redownload raw snapshots")
        if name in ("all", "backtest"):
            p.add_argument("--with-p1", action="store_true", help="also run P1 vs Statistiques DVF")
            p.add_argument(
                "--accept-volume",
                action="store_true",
                help="record this build's counts as the new P0 baseline (scope changes, first run)",
            )
            p.add_argument(
                "--allow-scope-change",
                action="store_true",
                help="this build is deliberately NARROWER than the P0 baseline: waive its drop checks",
            )
        if name in ("all", "geocode"):
            p.add_argument("--geocode-max", type=int, default=None)
        if name == "all":
            p.add_argument("--skip-geocode", action="store_true", default=None)
        if name == "dbt":
            p.add_argument("--select", default=None)

    sub.add_parser("release-check")
    sub.add_parser("indices")
    sub.add_parser("loyers")
    sub.add_parser("qol")
    sub.add_parser("email-template")
    p_commute = sub.add_parser("commute")
    p_commute.add_argument("--destinations", nargs="*", help="destination keys from config/commute.json")
    p_commute.add_argument("--service-date", default=None, help="reference weekday, YYYY-MM-DD")

    args = parser.parse_args(argv)
    cfg = _apply_overrides(load_config(), args)
    paths = Paths().ensure()

    if args.cmd == "release-check":
        changed = dvf.check_release(cfg, paths)
        print(f"::notice::dvf release {'CHANGED' if changed else 'unchanged'}")
        sys.exit(0)
    if args.cmd == "indices":
        insee_indices.fetch_indices(cfg, paths)
        return
    if args.cmd == "loyers":
        loyers.fetch_loyers(cfg, paths)
        return
    if args.cmd == "qol":
        from ingestion.quality_of_life import build_quality_of_life

        build_quality_of_life(cfg, paths)
        return
    if args.cmd == "email-template":
        from ingestion.villeideale import email_template

        print(email_template())
        return
    if args.cmd == "commute":
        from transit import commute

        feeds = commute.load_feeds()
        if not feeds:
            raise SystemExit(
                "no GTFS feed configured: fill the 'feeds' list in config/commute.json "
                "(name + url, from transport.data.gouv.fr)"
            )
        from transit import gtfs

        date = args.service_date or commute.service_date()
        if not date or date == "auto":
            date = gtfs.pick_service_date(feeds, paths)
        for dest in commute.load_destinations(args.destinations):
            commute.compute(cfg, paths, feeds, dest, date)
        return

    if args.cmd in ("all", "ingest"):
        step_ingest(cfg, paths, force=getattr(args, "force", False))
    if args.cmd == "geocode" or (args.cmd == "all" and cfg.run.geocode_residuals and not args.skip_geocode):
        step_geocode(cfg, paths, max_rows=getattr(args, "geocode_max", None))
    if args.cmd in ("all", "spatial"):
        step_spatial(cfg, paths)
    if args.cmd in ("all", "dbt"):
        step_dbt(cfg, paths, select=getattr(args, "select", None))
    if args.cmd in ("all", "backtest"):
        step_backtest(
            cfg, paths,
            with_p1=getattr(args, "with_p1", False),
            accept_volume=getattr(args, "accept_volume", False),
            allow_scope_change=getattr(args, "allow_scope_change", False),
        )
    if args.cmd in ("all", "export"):
        step_export(cfg, paths)
    log.info("pipeline %s: done", args.cmd)


if __name__ == "__main__":
    main()
