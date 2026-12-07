"""Regression: the published tree survives a failed export, and describes only what it ships.

export_all used to rmtree the published directory and then write for 160 lines with no rollback,
so one corrupt input left the site with 2,526 orphan files, no manifest.json and no meta/, which
web/app/page.tsx renders as the "data not found" placeholder. The target directory was also a
module constant, so no test could run an export without overwriting the live one, and the GeoJSON
was merged from whatever contours a past download left in data/raw/geo instead of from the build
scope, with the legend promising grey zones for departments that ship no polygon (finding A8).
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from export import export_marts
from ingestion import geo
from ingestion.common import Paths, load_config

# 75 is built, 67 is non-covered and has contours, 13 is neither: a leftover from a past download
CONTOURS = {"75": ["75101", "75102"], "67": ["67001"], "13": ["13001", "13002"]}


def _square(i: int) -> dict:
    x, y = 2.0 + i, 48.0 + i
    return {"type": "Polygon", "coordinates": [[[x, y], [x + 0.01, y], [x + 0.01, y + 0.01], [x, y]]]}


def _fixture(tmp_path, monkeypatch) -> tuple:
    """A minimal warehouse plus cached contours, published into tmp_path (never web/public/data)."""
    monkeypatch.delenv("FRRE_DB_PATH", raising=False)  # else db_path escapes tmp_path
    monkeypatch.setenv("FRRE_WEB_DATA_DIR", str(tmp_path / "web"))
    paths = Paths(root=tmp_path / "data").ensure()

    con = duckdb.connect(str(paths.db_path))
    con.execute(
        "create table mart_prices (level varchar, code varchar, period_type varchar, "
        "periode varchar, typologie varchar, median_prix_m2 double, n_ventes integer, "
        "confidence varchar, p25_prix_m2 double, p75_prix_m2 double)"
    )
    for level, code in (("departement", "75"), ("commune", "75101"), ("commune", "75102")):
        con.execute(
            "insert into mart_prices values (?, ?, 'year', '2024', 'appartement', 9000, 40, "
            "'bonne', 8000, 10000)",
            [level, code],
        )
    con.close()

    contours = paths.raw / "geo" / "contours"
    contours.mkdir(parents=True)
    for dep, codes in CONTOURS.items():
        fc = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"code": c, "nom": f"C{c}"}, "geometry": _square(i)}
                for i, c in enumerate(codes)
            ],
        }
        (contours / f"communes_{dep}.geojson").write_text(json.dumps(fc), encoding="utf-8")

    cfg = load_config()
    cfg.non_covered.departments = ["57", "67"]  # 67 has contours here, 57 has none anywhere
    return cfg, paths


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_web_data_dir_honours_the_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("FRRE_WEB_DATA_DIR", str(tmp_path / "elsewhere"))
    assert export_marts.web_data_dir() == (tmp_path / "elsewhere").resolve()

    monkeypatch.delenv("FRRE_WEB_DATA_DIR")
    assert export_marts.web_data_dir() == export_marts.WEB_DATA.resolve()


def test_export_publishes_under_the_override(tmp_path, monkeypatch):
    cfg, paths = _fixture(tmp_path, monkeypatch)
    export_marts.export_all(cfg, paths)

    published = tmp_path / "web"
    assert (published / "manifest.json").exists()
    assert (published / "geo" / "communes.geojson").exists()
    assert (published / "series" / "commune" / "75101.json").exists()
    # the swap leaves no _next/_prev residue beside the served tree
    assert [p.name for p in sorted(tmp_path.iterdir())] == ["data", "web"]


def test_failed_export_keeps_the_previous_tree(tmp_path, monkeypatch):
    cfg, paths = _fixture(tmp_path, monkeypatch)
    export_marts.export_all(cfg, paths)
    published = tmp_path / "web"
    before = _tree(published)
    assert "manifest.json" in before

    # one corrupt input, the failure that took the site down: it must not reach the served tree
    commute = paths.stage / "commute"
    commute.mkdir(parents=True)
    (commute / "commute_broken.parquet").write_bytes(b"not a parquet file")
    with pytest.raises(duckdb.Error):
        export_marts.export_all(cfg, paths)

    assert _tree(published) == before
    assert [p.name for p in sorted(tmp_path.iterdir())] == ["data", "web"]


def test_a_successful_export_replaces_rather_than_merges(tmp_path, monkeypatch):
    """The swap must keep the rmtree semantics: a file dropped by a previous build cannot survive."""
    cfg, paths = _fixture(tmp_path, monkeypatch)
    export_marts.export_all(cfg, paths)
    stale = tmp_path / "web" / "choropleth" / "commune" / "year" / "2024" / "maison.json"
    stale.write_text("{}", encoding="utf-8")

    export_marts.export_all(cfg, paths)
    assert not stale.exists()


def test_geojson_and_legend_follow_the_build_scope(tmp_path, monkeypatch):
    cfg, paths = _fixture(tmp_path, monkeypatch)
    seen = {}
    real = geo.merge_contours

    def spy(paths_, departments=None):
        seen["departments"] = departments
        return real(paths_, departments=departments)

    monkeypatch.setattr(geo, "merge_contours", spy)
    export_marts.export_all(cfg, paths)

    # the merge is scoped to this build, not to whatever sits in data/raw/geo
    assert seen["departments"] == ["57", "67", "75"]
    fc = json.loads((tmp_path / "web" / "geo" / "communes.geojson").read_text(encoding="utf-8"))
    assert sorted({f["properties"]["code"][:2] for f in fc["features"]}) == ["67", "75"]

    manifest = json.loads((tmp_path / "web" / "manifest.json").read_text(encoding="utf-8"))
    # 57 is declared non-covered but ships no polygon: the legend must not promise it
    assert manifest["non_covered"]["departments"] == ["67"]
    assert {f["properties"]["nc"] for f in fc["features"] if f["properties"]["code"] == "67001"} == {1}
