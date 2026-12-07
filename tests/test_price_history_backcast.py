"""Regression test for the mart_price_history backcast (findings A4, A5, A6).

Guards the two rules the model must never lose again:
  * the room typologies (studio..t5_plus) are apartments BY CONSTRUCTION -- int_sales_clean
    tests type_local = 'Maison' first -- so they chain on the Appartement index, never on
    the all-dwellings Ensemble one (measured on the shipped warehouse: 8421 estimated rows
    rode an Ensemble series, Paris 11e t2 2000 came out 30.7% above appartement 2000);
  * the chaining base year is per (code, typologie). A single global min(periode) drops
    every series whose oldest cell was suppressed by the A5 n<5 rule (measured: 94 of 1053
    commune series had no history at all).

dbt is not invoked: the REAL model file is rendered with a minimal Jinja environment and
run on a fixture warehouse, so a change to the .sql is exercised in about a second.
"""

from __future__ import annotations

import duckdb
import jinja2
import pytest

from ingestion.common import REPO_ROOT

MODEL = REPO_ROOT / "dbt" / "models" / "marts" / "mart_price_history.sql"

# Real Yvelines (78) idbanks, so a wrong-index row names the same series the audit queried.
IDX_APPARTEMENT = "010567020"
IDX_ENSEMBLE = "010567022"
IDX_MAISON = "010567024"

# valeur per year, 2000-2023; the three series diverge so the chosen index is identifiable
# from the backcast value alone.
SERIES = {
    IDX_APPARTEMENT: ("appartement", lambda y: 50 + 2 * (y - 2000)),
    IDX_ENSEMBLE: ("ensemble", lambda y: 50 + 5 * (y - 2000)),
    IDX_MAISON: ("maison", lambda y: 40 + 4 * (y - 2000)),
}

# (level, code, period_type, periode, typologie, median_prix_m2, n_ventes, confidence)
PRICE_CELLS = [
    ("commune", "78646", "year", "2021", "appartement", 4600.0, 12, "standard"),
    ("commune", "78646", "year", "2021", "ensemble", 3100.0, 20, "standard"),
    ("commune", "78646", "year", "2021", "maison", 3100.0, 8, "faible"),
    ("commune", "78646", "year", "2021", "t3", 4600.0, 6, "faible"),
    # A5: the 2021 and 2022 t2 cells were suppressed under n<5, so this series starts in 2023
    ("commune", "78646", "year", "2023", "t2", 4800.0, 7, "faible"),
    # neither of these two may reach the history mart
    ("commune", "78646", "quarter", "2021-Q1", "appartement", 4600.0, 5, "faible"),
    ("departement", "78", "year", "2021", "ensemble", 3200.0, 40, "standard"),
]


def _render(data_dir: str) -> str:
    """Render the real model file. StrictUndefined so a new dbt construct fails loudly
    instead of silently rendering to an empty string."""
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    template = env.from_string(MODEL.read_text(encoding="utf-8"))
    return template.render(
        config=lambda **kwargs: "",
        var=lambda name, default=None: default,
        ref=lambda name: name,
        stage_parquet=lambda name: (
            f"read_parquet('{data_dir}/stage/{name}/*.parquet', union_by_name=true)"
        ),
    )


@pytest.fixture(scope="module")
def history(tmp_path_factory) -> duckdb.DuckDBPyConnection:
    data_dir = tmp_path_factory.mktemp("frre_hist")
    idx_dir = data_dir / "stage" / "insee_index"
    idx_dir.mkdir(parents=True)

    con = duckdb.connect(str(data_dir / "test.duckdb"))
    con.execute(
        """create table idx (idbank varchar, level varchar, code varchar,
                             type_bien varchar, annee integer, valeur double)"""
    )
    # two observations per year, as the quarterly source has: the model averages them
    for idbank, (type_bien, value_of) in SERIES.items():
        for annee in range(2000, 2024):
            for delta in (-1.0, 1.0):
                con.execute(
                    "insert into idx values (?, 'departement', '78', ?, ?, ?)",
                    [idbank, type_bien, annee, value_of(annee) + delta],
                )
    con.execute(f"copy (select * from idx) to '{(idx_dir / 'idx.parquet').as_posix()}' (format parquet)")

    con.execute(
        """create table mart_prices (level varchar, code varchar, period_type varchar,
                                     periode varchar, typologie varchar, median_prix_m2 double,
                                     p25_prix_m2 double, p75_prix_m2 double, n_ventes bigint,
                                     confidence varchar)"""
    )
    for level, code, ptype, periode, typ, median, n, conf in PRICE_CELLS:
        con.execute(
            "insert into mart_prices values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [level, code, ptype, periode, typ, median, median * 0.9, median * 1.1, n, conf],
        )
    con.execute(
        """create table stg_dim_commune as
           select '78646' as code_insee, '78' as code_departement, '11' as code_region"""
    )

    con.execute(f"create table mart_price_history as ({_render(data_dir.as_posix())})")
    return con


def _est(con, typologie: str, periode: str):
    return con.execute(
        """select median_prix_m2, index_used, index_level_rank from mart_price_history
           where code = '78646' and typologie = ? and periode = ? and is_estimated""",
        [typologie, periode],
    ).fetchone()


def test_room_typologies_chain_on_the_appartement_index(history):
    # A4: t3 is an apartment, so 2021 median 4600 chains on the dept-78 Appartement index
    # (4600 * 50/92 = 2500), never on Ensemble (4600 * 50/155 = 1484).
    assert _est(history, "t3", "2000") == (2500.0, IDX_APPARTEMENT, 1)
    assert _est(history, "appartement", "2000") == (2500.0, IDX_APPARTEMENT, 1)
    # the two series that really are their own index keep it
    assert _est(history, "ensemble", "2000") == (1000.0, IDX_ENSEMBLE, 1)
    assert _est(history, "maison", "2000") == (1000.0, IDX_MAISON, 1)
    assert history.execute(
        """select count(*) from mart_price_history where is_estimated
           and typologie in ('studio','t2','t3','t4','t5_plus') and index_used = ?""",
        [IDX_ENSEMBLE],
    ).fetchone()[0] == 0


def test_base_year_is_per_series_not_global(history):
    # A5 + A6: t2 starts in 2023 while every other series starts in 2021. A global
    # min(periode) would give it no base row and therefore no history at all.
    assert _est(history, "t2", "2022") == (4700.0, IDX_APPARTEMENT, 1)  # 4800 * 94/96
    assert _est(history, "t2", "2000") == (2500.0, IDX_APPARTEMENT, 1)  # 4800 * 50/96
    per_series = dict(
        history.execute(
            """select typologie, count(*) from mart_price_history
               where is_estimated group by 1"""
        ).fetchall()
    )
    # 2000 up to the year before the series' own base: 2021 -> 21 years, 2023 -> 23
    assert per_series == {
        "appartement": 21, "ensemble": 21, "maison": 21, "t3": 21, "t2": 23,
    }


def test_every_measured_series_gets_a_backcast(history):
    # the 94 orphan series of the shipped warehouse, in miniature
    orphans = history.execute(
        """select code, typologie from mart_price_history where not is_estimated
           except
           select code, typologie from mart_price_history where is_estimated"""
    ).fetchall()
    assert orphans == []


def test_measured_branch_is_untouched_and_filtered(history):
    # the per-series base CTE feeds the backcast only; the measured branch stays 1:1 with
    # the commune/year cells of mart_prices, quarters and department rows excluded.
    assert history.execute(
        "select count(*) from mart_price_history where not is_estimated"
    ).fetchone()[0] == 4 + 1
    assert history.execute(
        "select count(*) from mart_price_history where level <> 'commune'"
    ).fetchone()[0] == 0
    assert history.execute(
        "select count(*) from mart_price_history where periode like '%Q%'"
    ).fetchone()[0] == 0


def test_union_is_unique_and_estimates_never_overlap_measured(history):
    assert history.execute(
        """select count(*) from (select code, periode, typologie from mart_price_history
                                 group by 1, 2, 3 having count(*) > 1)"""
    ).fetchone()[0] == 0
    assert history.execute(
        """select count(*) from mart_price_history e
           join mart_price_history m
             on e.code = m.code and e.periode = m.periode and e.typologie = m.typologie
           where e.is_estimated and not m.is_estimated"""
    ).fetchone()[0] == 0


def test_base_row_choice_cannot_tie(history):
    # the per-series base is row_number() over (code, typologie order by periode) with no
    # secondary key: it is deterministic only because mart_prices groups by exactly
    # (level, code, period_type, periode, typologie). Assert that invariant here too.
    assert history.execute(
        """select count(*) from (select code, periode, typologie from mart_prices
                                 where level = 'commune' and period_type = 'year'
                                 group by 1, 2, 3 having count(*) > 1)"""
    ).fetchone()[0] == 0
