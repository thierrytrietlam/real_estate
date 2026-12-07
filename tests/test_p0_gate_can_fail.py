"""Regression: P0 is the only gate that can notice an empty build, and it could not fail.

The committed baseline recorded scope ["67","75","78"] while config/sources.yml has always
built ["78"], and any scope difference stripped every "fell" failure. Measured on a copy of
the reference warehouse with 50% of int_sales_clean and mart_prices deleted: "P0 PASS",
rc=0, drop_share 0.5. Only a WIDER build may now skip the drop checks.
"""

from __future__ import annotations

import json

import duckdb

from backtest import p0_volume
from ingestion.common import Paths, load_config

BASELINE_78 = {
    "scope": ["78"],
    "counts": {
        "sales_clean": 74193,
        "mutations_single_dwelling": 75898,
        "cells_total": 36335,
        "cells_commune": 11585,
        "communes_covered": 223,
    },
}
# measured on a copy of the reference warehouse: what --departments 78 builds, and the same
# warehouse with 50% of int_sales_clean and mart_prices deleted (sales, cells, commune cells)
BUILT_78 = (74193, 36335, 11585)
HALVED_78 = (37097, 18167, 5792)


def _isolated(tmp_path, monkeypatch, baseline: dict) -> Paths:
    """A data root with its own baseline; run() drops a results copy under REPO_ROOT and
    reads/writes the committed baseline, so keep both out of the repo."""
    monkeypatch.setattr(p0_volume, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.setattr(p0_volume, "BASELINE", tmp_path / "committed" / "volume_baseline.json")
    monkeypatch.delenv("FRRE_DB_PATH", raising=False)  # else db_path escapes tmp_path
    monkeypatch.delenv("FRRE_ALLOW_SCOPE_CHANGE", raising=False)
    p0_volume.BASELINE.parent.mkdir(parents=True, exist_ok=True)
    p0_volume.BASELINE.write_text(json.dumps(baseline), encoding="utf-8")
    return Paths(root=tmp_path / "data").ensure()


def _warehouse(paths: Paths, sales: int, cells_total: int, cells_commune: int) -> None:
    """Shaped like the real mart: commune cells first, then iris, spread over 223 communes."""
    con = duckdb.connect(str(paths.db_path))
    con.execute(f"create table int_sales_clean as select i from range({sales}) t(i)")
    con.execute(f"create table int_mutations_single_dwelling as select i from range({sales}) t(i)")
    con.execute(
        "create table mart_prices as select "
        f"case when i < {cells_commune} then 'commune' else 'iris' end as level, "
        f"cast(i % 223 as varchar) as code from range({cells_total}) t(i)"
    )
    con.close()


def _scoped(departments: list[str]):
    cfg = load_config()
    cfg.run.departments = departments
    return cfg


def _halved(tmp_path, monkeypatch, baseline: dict = BASELINE_78) -> Paths:
    paths = _isolated(tmp_path, monkeypatch, baseline)
    _warehouse(paths, *HALVED_78)
    return paths


def _published(paths: Paths) -> dict:
    return json.loads((paths.meta / "backtest_p0.json").read_text(encoding="utf-8"))


def test_a_halved_warehouse_at_the_baseline_scope_fails(tmp_path, monkeypatch):
    paths = _halved(tmp_path, monkeypatch)
    assert p0_volume.run(_scoped(["78"]), paths) == 1
    failures = _published(paths)["failures"]
    assert any("sales_clean fell 50.0%" in f for f in failures), failures


def test_a_narrowed_scope_no_longer_strips_the_drop_failures(tmp_path, monkeypatch):
    # the shipped situation: baseline ["67","75","78"], every real build ["78"]
    wide = {"scope": ["67", "75", "78"], "counts": BASELINE_78["counts"]}
    paths = _halved(tmp_path, monkeypatch, wide)
    assert p0_volume.run(_scoped(["78"]), paths) == 1
    failures = _published(paths)["failures"]
    assert any("fell 50.0%" in f for f in failures), failures
    assert any("--allow-scope-change" in f for f in failures), failures


def test_a_widened_scope_still_enforces_the_drop_checks(tmp_path, monkeypatch):
    """web-deploy.yml publishes ["75","78"] off the committed ["78"] baseline.

    Skipping the drop checks there left the gate inert on the only workflows that run it:
    a warehouse with half of int_sales_clean and mart_prices deleted published at rc=0.
    Extra departments can only ADD rows, so a fall on a wider scope is the most diagnostic
    signal P0 has, not a reason to look away.
    """
    paths = _halved(tmp_path, monkeypatch)
    assert p0_volume.run(_scoped(["75", "78"]), paths) == 1
    assert any("fell" in f for f in _published(paths)["failures"])


def test_full_france_still_enforces_the_drop_checks(tmp_path, monkeypatch):
    paths = _halved(tmp_path, monkeypatch)
    assert p0_volume.run(_scoped([]), paths) == 1  # [] -> "FULL", the rebuild.yml scope
    assert any("fell" in f for f in _published(paths)["failures"])


def test_a_healthy_widened_build_passes_without_a_waiver(tmp_path, monkeypatch):
    # the inversion must not make every CI build fail: a superset that kept its rows is fine,
    # and no scope-change failure is raised for it either
    paths = _isolated(tmp_path, monkeypatch, BASELINE_78)
    _warehouse(paths, *BUILT_78)
    assert p0_volume.run(_scoped(["75", "78"]), paths) == 0
    assert _published(paths)["failures"] == []


def test_narrowing_away_from_full_france_fails(tmp_path, monkeypatch):
    full = {"scope": ["FULL"], "counts": BASELINE_78["counts"]}
    paths = _halved(tmp_path, monkeypatch, full)
    assert p0_volume.run(_scoped(["78"]), paths) == 1


def test_allow_scope_change_waives_a_narrowing(tmp_path, monkeypatch):
    wide = {"scope": ["67", "75", "78"], "counts": BASELINE_78["counts"]}
    paths = _halved(tmp_path, monkeypatch, wide)
    assert p0_volume.run(_scoped(["78"]), paths, allow_scope_change=True) == 0


def test_an_empty_warehouse_fails_even_when_the_scope_change_is_waived(tmp_path, monkeypatch):
    wide = {"scope": ["67", "75", "78"], "counts": BASELINE_78["counts"]}
    paths = _isolated(tmp_path, monkeypatch, wide)
    _warehouse(paths, 0, 0, 0)
    assert p0_volume.run(_scoped(["78"]), paths, allow_scope_change=True) == 1


def test_accept_from_an_isolated_run_leaves_the_committed_baseline_alone(tmp_path, monkeypatch):
    # the writer used to ignore FRRE_DATA_DIR and rewrite the repo from whatever it measured
    paths = _isolated(tmp_path, monkeypatch, BASELINE_78)
    _warehouse(paths, *BUILT_78)
    committed = p0_volume.BASELINE.read_text(encoding="utf-8")
    assert p0_volume.run(_scoped(["78"]), paths, accept=True) == 0
    assert p0_volume.BASELINE.read_text(encoding="utf-8") == committed
    own = json.loads((paths.meta / "volume_baseline.json").read_text(encoding="utf-8"))
    assert own["counts"]["cells_commune"] == 11585


def test_accept_from_a_normal_run_still_writes_the_committed_baseline(tmp_path, monkeypatch):
    _isolated(tmp_path, monkeypatch, BASELINE_78)
    paths = Paths(root=tmp_path / "repo" / "data").ensure()  # REPO_ROOT/data: not isolated
    _warehouse(paths, *BUILT_78)
    assert p0_volume.run(_scoped(["78"]), paths, accept=True) == 0
    assert json.loads(p0_volume.BASELINE.read_text(encoding="utf-8"))["counts"]["cells_commune"] == 11585


def test_the_committed_baseline_matches_the_scope_the_default_config_builds():
    # what made the gate inert was a baseline nobody could ever match; keep them in step
    committed = json.loads(p0_volume.BASELINE.read_text(encoding="utf-8"))
    default_scope = sorted(load_config().run.departments) or ["FULL"]
    assert committed["scope"] == default_scope
    assert set(committed["counts"]) == set(p0_volume.COUNT_QUERIES)
    assert all(v > 0 for v in committed["counts"].values())
