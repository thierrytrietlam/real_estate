"""Integration test: run the REAL dbt project against a crafted fixture and check every
statistical rule of the plan (findings A1, A2, A3, A4, A5) on the produced marts.
A dbt exit code of 0 also proves all dbt data tests pass (suppression, quartile order,
uniqueness of the spine, accepted values).
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess

import duckdb
import pandas as pd
import pytest

from ingestion.common import REPO_ROOT
from pipeline.cli import _dbt_cmd

# Imported, never re-typed: this file used to keep its own copy and it silently drifted from
# production, so a new staged column made stg_sales unresolvable against the fixture only.
from spatial.iris_join import FACT_COLUMNS


def _row(idm, valeur, tlocal, surface, pieces, commune="78646", nature="Vente",
         date=dt.date(2025, 6, 10), annee=2025, trimestre=2, dep="78",
         parcelle=None, lot=None):
    return dict(
        id_parcelle=parcelle or f"{commune}000AA{idm}", lot1_numero=lot,
        id_mutation=idm, date_mutation=date, annee=annee, trimestre=trimestre,
        nature_mutation=nature, valeur_fonciere=float(valeur), type_local=tlocal,
        surface_reelle_bati=float(surface) if surface is not None else None,
        nombre_pieces_principales=float(pieces) if pieces is not None else None,
        code_insee=commune, code_iris=None, code_departement=dep,
        longitude=None, latitude=None,
    )


def _fixture_rows() -> list[dict]:
    rows = []
    # 6 clean T2 apartments, Versailles 2025 (publishable cell, median 6000)
    for i, valeur in enumerate([290000, 295000, 300000, 300000, 305000, 310000]):
        rows.append(_row(f"K{i}", valeur, "Appartement", 50, 2))
    # A2: dwelling + dependance -> kept, dependance surface NEVER in the divisor
    rows.append(_row("DEP", 300000, "Appartement", 50, 2))
    rows.append(_row("DEP", 300000, "Dépendance", 10, 0))
    # A2: two dwellings in one mutation (block sale) -> dropped
    rows.append(_row("TWO", 500000, "Appartement", 50, 2))
    rows.append(_row("TWO", 500000, "Appartement", 60, 3))
    # A2: dwelling + commercial local -> dropped (price not attributable)
    rows.append(_row("LOC", 400000, "Appartement", 50, 2))
    rows.append(_row("LOC", 400000, "Local industriel. commercial ou assimilé", 80, 0))
    # A2: mutation spanning two communes -> dropped
    rows.append(_row("2CO", 600000, "Appartement", 50, 2))
    rows.append(_row("2CO", 600000, None, None, None, commune="78322"))
    # maison, kept but its commune cell is suppressed (n=1 < 5); counts in ensemble
    rows.append(_row("MAI", 480000, "Maison", 120, 5))
    # A4: 0 rooms -> typologie inconnue, kept in ensemble + appartement only
    rows.append(_row("P0", 240000, "Appartement", 40, 0))
    # A1: VEFA excluded at staging
    rows.append(_row("VEF", 350000, "Appartement", 50, 2, nature="Vente en l'état futur d'achèvement"))
    # A3 sanity: tiny surface and tiny price -> dropped
    rows.append(_row("SML", 200000, "Appartement", 5, 1))
    rows.append(_row("CHP", 5000, "Appartement", 50, 2))
    # A3 trim: 60-sale group in Le Chesnay 2024, one absurd low, one absurd high
    for i in range(58):
        prix_m2 = 5000 + i
        rows.append(_row(f"T{i}", prix_m2 * 50, "Appartement", 50, 3, commune="78158",
                         date=dt.date(2024, 5, 15), annee=2024, trimestre=2))
    rows.append(_row("TLO", 300 * 50, "Appartement", 50, 3, commune="78158",
                     date=dt.date(2024, 5, 15), annee=2024, trimestre=2))
    rows.append(_row("THI", 90000 * 50, "Appartement", 50, 3, commune="78158",
                     date=dt.date(2024, 5, 15), annee=2024, trimestre=2))
    # A2 counts DWELLINGS, not rows. One maison whose garden is registered under two natures
    # de culture is emitted twice with identical dwelling attributes on one parcelle and must
    # be KEPT: counting rows called it a block sale and discarded 6,110 real sales.
    for _ in range(2):
        rows.append(_row("LAND", 480000, "Maison", 120, 5, commune="78158"))
    # The mirror case, which is why the key has to be lot-aware: two genuinely distinct lots,
    # same parcelle and same shape, must still be DROPPED. Merging on (surface, rooms) alone
    # would fabricate sales here.
    rows.append(_row("LOTS", 400000, "Appartement", 50, 2, commune="78158", lot="A"))
    rows.append(_row("LOTS", 400000, "Appartement", 50, 2, commune="78158", lot="B"))
    return rows


@pytest.fixture(scope="module")
def warehouse(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("frre_data")
    (data_dir / "stage" / "fact_sale").mkdir(parents=True)
    (data_dir / "stage" / "dim_commune").mkdir(parents=True)
    (data_dir / "warehouse").mkdir(parents=True)

    fact = pd.DataFrame(_fixture_rows(), columns=FACT_COLUMNS)
    fact.to_parquet(data_dir / "stage" / "fact_sale" / "fixture.parquet", index=False)

    dim = pd.DataFrame(
        [
            {"code_insee": "78646", "nom": "Versailles", "code_departement": "78",
             "code_region": "11", "nom_departement": "Yvelines", "nom_region": "Île-de-France",
             "population": 84000, "lon": 2.1266, "lat": 48.8035},
            {"code_insee": "78158", "nom": "Le Chesnay-Rocquencourt", "code_departement": "78",
             "code_region": "11", "nom_departement": "Yvelines", "nom_region": "Île-de-France",
             "population": 31000, "lon": 2.1236, "lat": 48.8231},
        ]
    )
    dim.to_parquet(data_dir / "stage" / "dim_commune" / "dim_commune.parquet", index=False)

    db = data_dir / "warehouse" / "test.duckdb"
    env = os.environ.copy()
    env["FRRE_DATA_DIR"] = data_dir.as_posix()
    env["FRRE_DB_PATH"] = str(db)
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "0"
    cmd = _dbt_cmd() + [
        "build",
        "--project-dir", str(REPO_ROOT / "dbt"),
        "--profiles-dir", str(REPO_ROOT / "dbt"),
    ]
    result = subprocess.run(cmd, env=env, cwd=REPO_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, f"dbt build failed:\n{result.stdout}\n{result.stderr}"
    return db


def _cell(con, level, code, ptype, periode, typ):
    return con.execute(
        """select n_ventes, median_prix_m2, confidence from mart_prices
           where level=? and code=? and period_type=? and periode=? and typologie=?""",
        [level, code, ptype, periode, typ],
    ).fetchone()


def test_t2_cell_median_and_count(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    n, median, conf = _cell(con, "commune", "78646", "year", "2025", "t2")
    # 6 keeps + the dependance mutation; dependance surface excluded from the divisor
    assert n == 7
    assert median == 6000
    assert conf == "faible"  # 5-10 sales


def test_ensemble_and_appartement_counts(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    assert _cell(con, "commune", "78646", "year", "2025", "ensemble")[0] == 9
    assert _cell(con, "commune", "78646", "year", "2025", "appartement")[0] == 8
    # quarter grain too
    assert _cell(con, "commune", "78646", "quarter", "2025-Q2", "ensemble")[0] == 9


def test_suppression_and_typology_rules(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    published = {
        r[0] for r in con.execute(
            "select distinct typologie from mart_prices where level='commune' and code='78646'"
        ).fetchall()
    }
    # maison exists (1 sale) but is suppressed; inconnue is never published
    assert published == {"ensemble", "appartement", "t2"}
    assert con.execute("select count(*) from mart_prices where n_ventes < 5").fetchone()[0] == 0
    assert con.execute(
        "select count(*) from mart_prices where typologie = 'inconnue'"
    ).fetchone()[0] == 0


def test_trim_drops_extremes_in_large_group(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    n, median, conf = _cell(con, "commune", "78158", "year", "2024", "t3")
    assert n == 58  # 60 minus the P1/P99 extremes
    assert 5020 <= median <= 5040
    assert conf == "standard"


def test_department_rollup(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    n, median, _ = _cell(con, "departement", "78", "year", "2025", "ensemble")
    assert n == 10  # 9 Versailles + the recovered land-subdivision maison
    n24, _, _ = _cell(con, "departement", "78", "year", "2024", "t3")
    assert n24 == 58


def test_land_subdivision_is_one_dwelling_but_two_lots_are_two(warehouse):
    """A2 is a rule about dwellings. DVF's grain is (mutation, parcelle, local, nature de
    culture), so counting rows discarded a house whose garden spans two cultures as a block
    sale, and the lot-aware key must still refuse two real lots on one parcelle.
    """
    con = duckdb.connect(str(warehouse), read_only=True)
    kept = {r[0] for r in con.execute(
        "select id_mutation from int_mutations_single_dwelling").fetchall()}
    assert "LAND" in kept       # two rows, one dwelling, kept
    assert "LOTS" not in kept   # two lots, two dwellings, dropped
    assert "TWO" not in kept    # the original block sale, still dropped
    assert con.execute(
        "select count(*) from int_mutations_single_dwelling where id_mutation = 'LAND'"
    ).fetchone()[0] == 1        # kept exactly once, not duplicated by the join


def test_no_iris_rows_when_join_skipped(warehouse):
    con = duckdb.connect(str(warehouse), read_only=True)
    assert con.execute("select count(*) from mart_prices where level='iris'").fetchone()[0] == 0
