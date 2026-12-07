"""Regression: a blocking P2 exit must publish its OWN failure payload.

Both blocking exits used to `return 1` before writing anything, so the previous run's
{"passed": true} stayed in meta/ and export_marts.py copied it verbatim into
web/public/data/meta/backtest_p2.json: a failed gate rendered a green badge.
"""

from __future__ import annotations

import json
import shutil

import duckdb

from backtest import p2_anchors
from ingestion.common import REPO_ROOT, Paths, load_config

STALE_PASS = {
    "gate": "P2",
    "passed": True,
    "anchors": [{"name": "Paris 75056 2025 appartement", "status": "PASS"}],
}


def _seeded(tmp_path, monkeypatch) -> Paths:
    """A data root whose published P2 payload is a leftover green from a previous run."""
    # run() drops its results copy under REPO_ROOT; keep the committed one out of the test
    monkeypatch.setattr(p2_anchors, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.delenv("FRRE_DB_PATH", raising=False)  # else db_path escapes tmp_path
    paths = Paths(root=tmp_path / "data").ensure()
    (paths.meta / "backtest_p2.json").write_text(json.dumps(STALE_PASS), encoding="utf-8")
    return paths


def _published(paths: Paths) -> dict:
    return json.loads((paths.meta / "backtest_p2.json").read_text(encoding="utf-8"))


def _empty_warehouse(paths: Paths) -> None:
    con = duckdb.connect(str(paths.db_path))
    con.execute(
        "create table mart_prices (level varchar, code varchar, period_type varchar, "
        "periode varchar, typologie varchar, median_prix_m2 double, n_ventes integer)"
    )
    con.close()


def _warehouse_matching(paths: Paths, anchors: list[dict]) -> None:
    """A warehouse every anchor passes against, seeded from anchors.yml itself.

    Merged by cell, not one row per anchor: two anchors read the same Versailles cell and a
    duplicate row makes run()'s fetchone() pick arbitrarily.
    """
    cells: dict[tuple, list] = {}
    for a in anchors:
        key = (a["level"], a["code"], a["period_type"], str(a["periode"]), a["typologie"])
        cell = cells.setdefault(key, [5000.0, 100])
        if "expected_median_eur_m2" in a:
            cell[0] = float(a["expected_median_eur_m2"])
        if "expected_n_min" in a:
            cell[1] = int(a["expected_n_min"])
    _empty_warehouse(paths)
    con = duckdb.connect(str(paths.db_path))
    for key, cell in cells.items():
        con.execute("insert into mart_prices values (?, ?, ?, ?, ?, ?, ?)", [*key, *cell])
    con.close()


def test_missing_warehouse_overwrites_the_stale_green(tmp_path, monkeypatch):
    paths = _seeded(tmp_path, monkeypatch)
    assert p2_anchors.run(load_config(), paths) == 1
    payload = _published(paths)
    assert payload["gate"] == "P2"
    assert payload["passed"] is False
    assert "warehouse missing" in payload["reason"]


def test_empty_mart_overwrites_the_stale_green(tmp_path, monkeypatch):
    paths = _seeded(tmp_path, monkeypatch)
    _empty_warehouse(paths)
    assert p2_anchors.run(load_config(), paths) == 1
    payload = _published(paths)
    assert payload["passed"] is False
    assert "mart_prices is empty" in payload["reason"]


def test_failure_payload_reads_as_fail_on_the_methodology_page(tmp_path, monkeypatch):
    # fmtGate() in web/app/methodologie/page.tsx prints "non exécutée" for status NOT_RUN.
    # A blocking P2 exit is a failure, not a skip, so it must not borrow P1/P3's skip status.
    paths = _seeded(tmp_path, monkeypatch)
    p2_anchors.run(load_config(), paths)
    payload = _published(paths)
    assert payload["status"] == "FAIL"
    # P1/P3 use exactly these four keys for their NOT_RUN exits; only the value differs here
    assert set(payload) == {"gate", "passed", "status", "reason"}


def test_results_copy_matches_the_published_one(tmp_path, monkeypatch):
    paths = _seeded(tmp_path, monkeypatch)
    _empty_warehouse(paths)
    p2_anchors.run(load_config(), paths)
    results = tmp_path / "repo" / "backtest" / "results" / "p2.json"
    assert json.loads(results.read_text(encoding="utf-8")) == _published(paths)


def test_a_passing_run_still_publishes_its_anchor_detail(tmp_path, monkeypatch):
    """The counterpart guard: publishing on failure must not narrow the success path.

    Nothing else in the suite would notice run() shipping the four-key _fail payload on a
    green build, and the methodology page lists these per-anchor rows under the gate table.
    """
    paths = _seeded(tmp_path, monkeypatch)
    config = tmp_path / "repo" / "config"
    config.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "config" / "anchors.yml", config / "anchors.yml")
    anchors = p2_anchors._load_anchors()
    _warehouse_matching(paths, anchors)

    assert p2_anchors.run(load_config(), paths) == 0
    payload = _published(paths)
    assert payload["passed"] is True
    assert "reason" not in payload
    assert [a["name"] for a in payload["anchors"]] == [a["name"] for a in anchors]
    assert {a["status"] for a in payload["anchors"]} == {"PASS"}
