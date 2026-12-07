"""Gate P0: volume regression (audit finding B5, "any row count dropping versus the previous load").

Every other gate in this repo is a "no rows returned means pass" query, so a build that
silently produces NOTHING sails through all of them. P0 is the guard against that class of
failure: it fails when the warehouse is empty, and when any headline count drops by more
than the allowed share versus the previous accepted build.

The baseline lives in the committed meta/ tree (data/ is gitignored), so it survives CI
runners and makes the comparison meaningful across releases. A legitimate large drop is
accepted by committing the new baseline with --accept; a deliberately NARROWER build is
accepted with --allow-scope-change, because a shrinking scope and an empty build produce
the same falling counts and only the operator knows which one this is.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import duckdb

from ingestion.common import REPO_ROOT, Config, Paths, log

BASELINE = REPO_ROOT / "meta" / "volume_baseline.json"
MAX_DROP_SHARE = 0.10  # a >10% fall in any headline count blocks publication

COUNT_QUERIES = {
    "sales_clean": "select count(*) from int_sales_clean",
    "mutations_single_dwelling": "select count(*) from int_mutations_single_dwelling",
    "cells_total": "select count(*) from mart_prices",
    "cells_commune": "select count(*) from mart_prices where level = 'commune'",
    "communes_covered": "select count(distinct code) from mart_prices where level = 'commune'",
}


def _baseline_read_path(paths: Paths) -> Path:
    """An isolated run's own baseline wins; otherwise the committed one, so a fresh CI
    runner (whose data/ tree is empty) still has something to compare against."""
    own = paths.meta / "volume_baseline.json"
    return own if own.exists() else BASELINE


def _baseline_write_path(paths: Paths) -> Path:
    """--accept from an isolated run (FRRE_DATA_DIR, or Paths(root=...)) used to rewrite the
    repo's committed baseline whatever data it had just measured; keep it in the run's own
    meta/ tree instead (finding B5)."""
    if paths.data == (REPO_ROOT / "data").resolve():
        return BASELINE
    return paths.meta / "volume_baseline.json"


def _widened(previous: list[str], scope: list[str]) -> bool:
    """True only when this build strictly CONTAINS the baseline's scope.

    Extra departments can only ADD rows, so a count that falls anyway is the most diagnostic
    signal P0 has and its checks are KEPT there. Skipping them on a wider scope is what left
    the gate inert on both workflows that run it (finding B5): web-deploy.yml publishes
    ["75","78"] and rebuild.yml FULL, each a superset of the committed ["78"] baseline, so
    every drop was stripped. A narrower or merely different scope is the opposite case: its
    counts legitimately fall, that is indistinguishable from the empty build P0 exists to
    catch, and only the operator can tell them apart with --allow-scope-change.
    """
    if scope == ["FULL"]:
        return previous != ["FULL"]  # full France contains any department list
    if previous == ["FULL"]:
        return False  # a handful of departments measured against all of France is a narrowing
    return set(previous) < set(scope)


def collect(paths: Paths) -> dict[str, int]:
    con = duckdb.connect(str(paths.db_path), read_only=True)
    counts = {}
    for name, sql in COUNT_QUERIES.items():
        try:
            counts[name] = int(con.execute(sql).fetchone()[0])
        except Exception:  # noqa: BLE001 - a missing table is itself a failure signal
            counts[name] = 0
    return counts


def run(cfg: Config, paths: Paths, accept: bool = False, allow_scope_change: bool = False) -> int:
    # FRRE_ALLOW_SCOPE_CHANGE mirrors FRRE_STRICT_GATES in P1/P3, for a caller that cannot
    # pass the flag through (a workflow step, a scheduled rebuild).
    allow_scope_change = allow_scope_change or os.environ.get("FRRE_ALLOW_SCOPE_CHANGE") == "1"
    counts = collect(paths)
    baseline = _baseline_read_path(paths)
    previous = json.loads(baseline.read_text(encoding="utf-8")) if baseline.exists() else {}
    prev_counts = previous.get("counts", {})

    failures = []
    if counts["cells_total"] == 0 or counts["sales_clean"] == 0:
        failures.append("warehouse is empty: no sales and/or no published cells")

    drops = {}
    for name, value in counts.items():
        before = prev_counts.get(name)
        if not before:
            continue
        share = (before - value) / before
        drops[name] = round(share, 4)
        if share > MAX_DROP_SHARE:
            failures.append(
                f"{name} fell {share:.1%} ({before:,} -> {value:,}), above the {MAX_DROP_SHARE:.0%} limit"
            )

    # Scope is the CLI flag list, never a measurement, so it can only say whether the two
    # builds are comparable. A WIDER build stays fully checked, because it can only add rows;
    # every other mismatch is a failure the operator waives on purpose (finding B5).
    scope = sorted(cfg.run.departments) or ["FULL"]
    prev_scope = previous.get("scope")
    if prev_scope and prev_scope != scope and not _widened(prev_scope, scope):
        if allow_scope_change:
            log.warning("P0: scope narrowed %s -> %s, drop checks waived", prev_scope, scope)
            failures = [f for f in failures if "fell" not in f]
        else:
            failures.append(
                f"scope changed {prev_scope} -> {scope} without --allow-scope-change: counts "
                "are not comparable, re-accept the baseline at this scope"
            )

    passed = not failures
    payload = {
        "gate": "P0",
        "passed": passed,
        "scope": scope,
        "previous_scope": prev_scope,
        "counts": counts,
        "previous_counts": prev_counts,
        "drop_share": drops,
        "max_drop_share": MAX_DROP_SHARE,
        "failures": failures,
    }
    out_dir = REPO_ROOT / "backtest" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "p0.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (paths.meta / "backtest_p0.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if passed and accept:
        target = _baseline_write_path(paths)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"scope": scope, "counts": counts}, indent=2), encoding="utf-8")
        log.info("P0 baseline updated (%s): %s", target, counts)

    for f in failures:
        log.error("P0 FAIL: %s", f)
    log.info("P0 %s: %s", "PASS" if passed else "FAIL", counts)
    return 0 if passed else 1
