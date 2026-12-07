"""Single source of truth for the residual-geocoding address key.

The geocoder (ingestion/geocode.py) and the consumer of its results
(spatial/iris_join.py) must derive byte-identical keys, otherwise the cache never
matches and every rebuild re-geocodes. Both call the helpers here; nothing else
builds an address string.
"""

from __future__ import annotations

import hashlib

import pandas as pd

ADDRESS_PARTS = ["adresse_numero", "adresse_nom_voie", "code_postal", "nom_commune"]


def _part(df: pd.DataFrame, name: str) -> pd.Series:
    """Column as a clean string series; missing column behaves like an all-null column."""
    if name not in df.columns:
        return pd.Series([""] * len(df), index=df.index, dtype="object")
    return df[name].astype("object").where(df[name].notna(), "").astype(str).str.strip()


def build_address(df: pd.DataFrame) -> pd.Series:
    """'12 RUE DE LA PAIX 78000 VERSAILLES', with single spaces and no empty gaps."""
    parts = [_part(df, name) for name in ADDRESS_PARTS]
    joined = parts[0]
    for nxt in parts[1:]:
        joined = (joined + " " + nxt).str.strip()
    return joined.str.replace(r"\s+", " ", regex=True)


def address_hash(addresses: pd.Series) -> pd.Series:
    return addresses.map(lambda x: hashlib.md5(x.encode("utf-8")).hexdigest())
