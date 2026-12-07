"""Backtest P2: published external anchors (plan section 6.2). A blocking anchor that fails
while its geography is built blocks the release. Anchors outside the built geography are
reported SKIPPED (demo builds cover a subset of France).
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import yaml

from ingestion.common import REPO_ROOT, Config, Paths, log


def _load_anchors() -> list[dict]:
    with open(REPO_ROOT / "config" / "anchors.yml", encoding="utf-8") as fh:
        return yaml.safe_load(fh)["anchors"]


def _fail(paths: Paths, reason: str) -> int:
    """Blocking exit that still publishes. Returning early left the PREVIOUS run's
    {"passed": true} on disk, which export copies verbatim onto the methodology page.
    """
    payload = {"gate": "P2", "passed": False, "status": "FAIL", "reason": reason}
    out_dir = REPO_ROOT / "backtest" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "p2.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    # this path is reachable with no data tree at all, and the meta copy is the published one
    paths.meta.mkdir(parents=True, exist_ok=True)
    (paths.meta / "backtest_p2.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    log.error("P2 FAIL: %s", reason)
    return 1


def run(cfg: Config, paths: Paths) -> int:
    db = paths.db_path
    if not Path(db).exists():
        return _fail(paths, f"warehouse missing ({db}), run dbt first")
    con = duckdb.connect(str(db), read_only=True)
    total_cells = con.execute("select count(*) from mart_prices").fetchone()[0]
    if total_cells == 0:
        # Otherwise every anchor reports SKIPPED_NOT_BUILT and an empty site publishes green.
        return _fail(paths, "mart_prices is empty, refusing to pass")
    results = []
    rc = 0
    for a in _load_anchors():
        row = con.execute(
            """
            select median_prix_m2, n_ventes from mart_prices
            where level = ? and code = ? and period_type = ? and periode = ? and typologie = ?
            """,
            [a["level"], a["code"], a["period_type"], str(a["periode"]), a["typologie"]],
        ).fetchone()
        geography_built = con.execute(
            "select count(*) from mart_prices where level = ? and code = ?", [a["level"], a["code"]]
        ).fetchone()[0] > 0

        entry = {"name": a["name"], "blocking": a.get("blocking", False), "source": a.get("source", "")}
        if row is None:
            entry["status"] = "FAIL_MISSING_CELL" if geography_built else "SKIPPED_NOT_BUILT"
            if geography_built and a.get("blocking"):
                rc = 1
        else:
            median, n = float(row[0]), int(row[1])
            entry.update(observed_median=median, n_ventes=n)
            ok = True
            if "expected_median_eur_m2" in a:
                expected = float(a["expected_median_eur_m2"])
                diff_pct = 100.0 * abs(median - expected) / expected
                entry.update(expected_median=expected, diff_pct=round(diff_pct, 2), tolerance_pct=a["tolerance_pct"])
                ok = diff_pct <= float(a["tolerance_pct"])
            if "expected_n_min" in a:
                entry.update(expected_n_min=a["expected_n_min"], expected_n_max=a.get("expected_n_max"))
                ok = ok and a["expected_n_min"] <= n <= a.get("expected_n_max", 10**9)
            entry["status"] = "PASS" if ok else "FAIL"
            if not ok and a.get("blocking"):
                rc = 1
        results.append(entry)
        log.info("P2 %-45s %s %s", a["name"], entry["status"],
                 f"(obs {entry.get('observed_median')}, diff {entry.get('diff_pct')}%)" if row else "")

    out_dir = REPO_ROOT / "backtest" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {"gate": "P2", "passed": rc == 0, "anchors": results}
    (out_dir / "p2.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (paths.meta / "backtest_p2.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return rc
