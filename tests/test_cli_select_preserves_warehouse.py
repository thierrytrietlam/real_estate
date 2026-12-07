"""The _next warehouse swap and the scope flags (finding B4).

step_dbt always ends with next_db.replace(final_db). That is only safe when _next holds a
whole warehouse, and `--select` makes dbt build one node, so _next has to be seeded from the
live database first: without the seed the swap published a 1-object file over the 7-object
one, at exit code 0, under a log line saying "warehouse swapped atomically".
The scope flags were parsed on eight subcommands and read by three, so `spatial --departments
99` silently built something else; they now exist only where cfg.run.departments is consumed.
"""

from __future__ import annotations

import subprocess

import duckdb
import pytest

from ingestion import quality_of_life
from ingestion.common import Paths, load_config
from pipeline import cli

# Subcommands that read cfg.run.departments / cfg.run.years, and the ones that never did.
SCOPED = ("all", "ingest", "backtest")
UNSCOPED = ("geocode", "spatial", "dbt", "export", "qol")


def _fake_dbt(monkeypatch, returncode: int = 0):
    """Stand-in for the dbt subprocess: builds ONLY the selected model, into FRRE_DB_PATH."""

    def run(cmd, env=None, cwd=None, **kwargs):
        if returncode == 0:
            con = duckdb.connect(env["FRRE_DB_PATH"])
            con.execute("create or replace table stg_selected as select 42 as rebuilt")
            con.close()
        return subprocess.CompletedProcess(cmd, returncode)

    monkeypatch.setattr(cli.subprocess, "run", run)


@pytest.fixture
def warehouse(tmp_path, monkeypatch):
    """A live 2-object warehouse under an isolated FRRE_DATA_DIR."""
    data = tmp_path / "data"
    (data / "warehouse").mkdir(parents=True)
    (data / "stage").mkdir(parents=True)
    db = data / "warehouse" / "french_re.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create table mart_prices as select * from (values (1), (2), (3)) t(n)")
    con.execute("create table stg_selected as select 0 as rebuilt")
    con.close()
    monkeypatch.setenv("FRRE_DATA_DIR", data.as_posix())
    monkeypatch.setenv("FRRE_DB_PATH", str(db))
    return db


def _objects(db):
    con = duckdb.connect(str(db), read_only=True)
    names = {r[0] for r in con.execute("select table_name from information_schema.tables").fetchall()}
    con.close()
    return names


def test_select_keeps_the_models_it_did_not_rebuild(warehouse, monkeypatch):
    _fake_dbt(monkeypatch)
    cli.step_dbt(load_config(), Paths(), select="stg_selected")

    # the swapped-in file is the whole warehouse, not just the selected node
    assert _objects(warehouse) == {"mart_prices", "stg_selected"}
    con = duckdb.connect(str(warehouse), read_only=True)
    assert con.execute("select count(*) from mart_prices").fetchone()[0] == 3
    con.close()


def test_select_publishes_the_rebuilt_model(warehouse, monkeypatch):
    _fake_dbt(monkeypatch)
    cli.step_dbt(load_config(), Paths(), select="stg_selected")

    # the seed must not shadow the rebuild: 0 was seeded, 42 is what dbt built
    con = duckdb.connect(str(warehouse), read_only=True)
    assert con.execute("select rebuilt from stg_selected").fetchone()[0] == 42
    con.close()
    assert not warehouse.with_name("french_re_next.duckdb").exists()


def test_full_rebuild_is_not_seeded(warehouse, monkeypatch):
    _fake_dbt(monkeypatch)
    cli.step_dbt(load_config(), Paths(), select=None)

    # no selection means dbt builds the whole DAG, so seeding would only keep stale orphans
    assert _objects(warehouse) == {"stg_selected"}


def test_failed_dbt_leaves_the_live_warehouse_alone(warehouse, monkeypatch):
    _fake_dbt(monkeypatch, returncode=1)
    with pytest.raises(SystemExit, match="warehouse NOT swapped"):
        cli.step_dbt(load_config(), Paths(), select="stg_selected")

    assert _objects(warehouse) == {"mart_prices", "stg_selected"}


def _stub_steps(monkeypatch):
    """Neutralise every step main() can dispatch to: an accepted flag must never let the real
    exporter loose on the served tree just because this test expected argparse to refuse it."""
    for step in ("step_ingest", "step_geocode", "step_spatial", "step_dbt", "step_backtest", "step_export"):
        monkeypatch.setattr(cli, step, lambda *a, **k: None)
    monkeypatch.setattr(quality_of_life, "build_quality_of_life", lambda *a, **k: None)


@pytest.mark.parametrize("cmd", UNSCOPED)
@pytest.mark.parametrize("flag", (["--departments", "99"], ["--years", "2024"], ["--full"]))
def test_scope_flags_rejected_where_nothing_reads_them(cmd, flag, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FRRE_DATA_DIR", tmp_path.as_posix())
    _stub_steps(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        cli.main([cmd, *flag])

    # argparse exits before any step runs, so the flag is refused, never silently ignored
    assert exc.value.code == 2
    assert f"unrecognized arguments: {flag[0]}" in capsys.readouterr().err


@pytest.mark.parametrize("cmd", SCOPED)
def test_scope_flags_still_reach_the_config(cmd, tmp_path, monkeypatch):
    monkeypatch.setenv("FRRE_DATA_DIR", tmp_path.as_posix())
    seen = {}
    overrides = cli._apply_overrides

    def spy(cfg, args):
        out = overrides(cfg, args)
        seen["departments"] = list(out.run.departments)
        return out

    monkeypatch.setattr(cli, "_apply_overrides", spy)
    _stub_steps(monkeypatch)

    cli.main([cmd, "--departments", "99"])
    assert seen["departments"] == ["99"]


@pytest.mark.parametrize("cmd", ("all", "backtest"))
def test_allow_scope_change_reaches_the_gate(cmd, tmp_path, monkeypatch):
    """The waiver was env-only (FRRE_ALLOW_SCOPE_CHANGE), so --accept-volume's help promised a
    scope change no flag could authorise. A flag that parses but is never read is the same
    defect --departments had on five subcommands.
    """
    monkeypatch.setenv("FRRE_DATA_DIR", tmp_path.as_posix())
    seen = {}
    monkeypatch.setattr(cli, "step_backtest", lambda *a, **k: seen.update(k))
    for step in ("step_ingest", "step_geocode", "step_spatial", "step_dbt", "step_export"):
        monkeypatch.setattr(cli, step, lambda *a, **k: None)

    cli.main([cmd, "--allow-scope-change"])
    assert seen["allow_scope_change"] is True

    seen.clear()
    cli.main([cmd])
    assert seen["allow_scope_change"] is False
