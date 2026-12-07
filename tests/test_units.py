"""Unit tests: config contract, asking adapter contract, COG fallback, ville-ideale gate."""

from __future__ import annotations

import pytest

from ingestion.asking import ASKING_SCHEMA, NullSource
from ingestion.common import Paths, load_config
from ingestion.geo import load_cog_mapping
from ingestion.villeideale import PermissionMissing, ingest


def test_config_loads_and_pins():
    cfg = load_config()
    assert cfg.millesimes["cog"] == 2026
    assert cfg.millesimes["iris"] == "2025-01-01"
    assert 2021 in cfg.run.years and 2025 in cfg.run.years  # rolling geo-dvf window
    assert cfg.asking.enabled is False
    assert cfg.ville_ideale.enabled is False
    assert set(cfg.non_covered.departments) == {"57", "67", "68", "976"}


def test_null_source_contract():
    df = NullSource().fetch("2026-Q1")
    assert list(df.columns) == ASKING_SCHEMA
    assert df.empty


def test_cog_identity_fallback(tmp_path):
    paths = Paths(root=tmp_path)
    assert load_cog_mapping(paths) == {}


def test_villeideale_refuses_without_permission(tmp_path):
    cfg = load_config()
    paths = Paths(root=tmp_path).ensure()
    with pytest.raises(PermissionMissing):
        ingest(cfg, paths, csv_path="whatever.csv")
