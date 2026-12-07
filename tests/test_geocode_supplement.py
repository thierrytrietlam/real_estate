"""Residual-geocoding join safety (finding O2).

The supplement is matched back by address hash, never by position. A positional join
silently writes coordinates onto unrelated sales, which then land in the wrong IRIS.
"""

from __future__ import annotations

import pandas as pd

from ingestion.addresses import address_hash, build_address
from ingestion.common import Paths
from spatial.iris_join import _apply_geocode_supplement


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "adresse_numero": ["1", "2", "3", "4", None],
            "adresse_nom_voie": ["RUE A", "RUE B", "RUE C", "RUE D", "RUE E"],
            "code_postal": ["78000"] * 5,
            "nom_commune": ["VERSAILLES"] * 5,
            "latitude": [48.80, 48.81, None, None, None],
            "longitude": [2.13, 2.14, None, None, None],
        }
    )


def test_supplement_fills_the_matching_rows_only(tmp_path):
    paths = Paths(root=tmp_path).ensure()
    df = _frame()

    # only the row at index 3 is known to the geocoder
    target = df.loc[[3]]
    sup = pd.DataFrame(
        {
            "addr_hash": address_hash(build_address(target)).to_list(),
            "longitude": [2.1300],
            "latitude": [48.8014],
        }
    )
    sup.to_parquet(paths.stage / "geocode_supplement.parquet", index=False)

    out = _apply_geocode_supplement(df.copy(), paths)

    assert out.loc[3, "latitude"] == 48.8014
    assert out.loc[3, "longitude"] == 2.1300
    # rows that already had coordinates are untouched (a positional join would clobber row 0)
    assert out.loc[0, "latitude"] == 48.80
    assert out.loc[1, "latitude"] == 48.81
    # unmatched residuals stay null
    assert pd.isna(out.loc[2, "latitude"])
    assert pd.isna(out.loc[4, "latitude"])


def test_address_key_is_identical_across_both_call_sites():
    """geocode.py hashes a distinct-parts frame, iris_join.py hashes full sale rows."""
    sale_rows = _frame()
    distinct_parts = sale_rows[["adresse_numero", "adresse_nom_voie", "code_postal", "nom_commune"]]
    assert address_hash(build_address(sale_rows)).to_list() == \
        address_hash(build_address(distinct_parts)).to_list()


def test_missing_number_does_not_produce_none_or_double_spaces():
    df = _frame()
    addresses = build_address(df)
    assert addresses.iloc[4] == "RUE E 78000 VERSAILLES"
    assert "None" not in " ".join(addresses)
    assert not any("  " in a for a in addresses)


def test_no_supplement_file_is_a_noop(tmp_path):
    paths = Paths(root=tmp_path).ensure()
    df = _frame()
    out = _apply_geocode_supplement(df.copy(), paths)
    pd.testing.assert_frame_equal(out, df)
