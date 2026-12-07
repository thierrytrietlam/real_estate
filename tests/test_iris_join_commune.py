"""IRIS join integrity: the match must stay inside the sale's own commune, and the GPKG
must be extracted where FRRE_DATA_DIR points.

An IRIS is a strict partition of ONE commune: 0 of the 48,512 pinned polygons have
substr(code_iris,1,5) <> code_insee. A geometry-only sjoin ignored that and put 52 of the
300,295 joined sales in a neighbour's quartier; IRIS 785510101, a Saint-Germain-en-Laye
quartier, was 55% Poissy and all 14 of its published cells were contaminated.

Nothing covered this join at all, so the fixture is also the reprojection guard: the points
go in as WGS84 degrees and the polygons are Lambert 93, so dropping or reversing the
to_crs() step makes every assertion here go null.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from ingestion import geo
from ingestion.common import REPO_ROOT, Paths, load_config
from spatial.iris_join import _join_iris

REAL_GPKG = REPO_ROOT / "data" / "raw" / "iris" / "CONTOURS-IRIS.gpkg"

# Lambert 93 boxes laid out around the real Poissy sale that leaked into Saint-Germain.
# (commune, iris, xmin, ymin, xmax, ymax)
FIXTURE_IRIS = [
    ("78551", "785510101", 630730, 6869930, 630760, 6869960),  # the leaking SGL quartier
    # Poissy is deliberately NOT listed nearest-first: with 784980106 first, picking the
    # commune's first polygon and picking its nearest give the same answer and the assertion
    # below stops discriminating between a correct fix and an arbitrary one.
    ("78498", "784980199", 630600, 6869930, 630690, 6869960),  # Poissy, 48 m away
    ("78498", "784980106", 630700, 6869930, 630729, 6869960),  # Poissy, 9 m from the sale
    ("78498", "784980198", 630700, 6870000, 630800, 6870100),  # Poissy, 64 m away
    ("78888", "788880000", 630400, 6869930, 630500, 6869960),  # single-IRIS neighbour
    ("78999", "789990000", 640000, 6870000, 640100, 6870100),  # untouched control commune
]

# (label, commune of the sale, Lambert 93 x, y, expected code_iris)
FIXTURE_SALES = [
    ("poissy_leak", "78498", 630738.0, 6869936.1, "784980106"),
    ("sgl_correct", "78551", 630750.0, 6869950.0, "785510101"),
    ("lone_iris_leak", "78888", 630745.0, 6869940.0, "788880000"),
    ("control", "78999", 640050.0, 6870050.0, "789990000"),
]


def _fixture_gpkg(tmp_path: Path) -> Path:
    import geopandas as gpd
    from shapely.geometry import box

    polys = gpd.GeoDataFrame(
        {
            "code_insee": [r[0] for r in FIXTURE_IRIS],
            "code_iris": [r[1] for r in FIXTURE_IRIS],
            "nom_commune": [f"C{r[0]}" for r in FIXTURE_IRIS],
        },
        geometry=[box(r[2], r[3], r[4], r[5]) for r in FIXTURE_IRIS],
        crs="EPSG:2154",
    )
    out = tmp_path / "fixture_iris.gpkg"
    polys.to_file(out, layer="contours_iris", driver="GPKG")
    return out


def _sales_frame() -> pd.DataFrame:
    """The fixture sales as the pipeline hands them over: WGS84 degrees, one code_insee."""
    import geopandas as gpd

    wgs = gpd.GeoSeries(
        gpd.points_from_xy([s[2] for s in FIXTURE_SALES], [s[3] for s in FIXTURE_SALES]),
        crs="EPSG:2154",
    ).to_crs("EPSG:4326")
    return pd.DataFrame(
        {
            "label": [s[0] for s in FIXTURE_SALES],
            "code_insee": [s[1] for s in FIXTURE_SALES],
            "longitude": wgs.x.to_numpy(),
            "latitude": wgs.y.to_numpy(),
        }
    )


def test_cross_commune_match_is_reassigned_to_the_sale_own_commune(tmp_path):
    df = _sales_frame()
    got = _join_iris(df, _fixture_gpkg(tmp_path), "contours_iris")

    by_label = dict(zip(df["label"], got, strict=True))
    # the Poissy sale sits geometrically inside the SGL polygon: the nearest Poissy IRIS wins
    assert by_label["poissy_leak"] == "784980106"
    # 94.7% of communes hold one IRIS: that branch is a lookup, no spatial search
    assert by_label["lone_iris_leak"] == "788880000"
    # matches that were already inside their own commune are not disturbed
    assert by_label["sgl_correct"] == "785510101"
    assert by_label["control"] == "789990000"


def test_every_result_stays_inside_its_own_commune_and_nothing_is_dropped(tmp_path):
    df = _sales_frame()
    got = _join_iris(df, _fixture_gpkg(tmp_path), "contours_iris")

    # reassign, never null: a dropped sale is lost from the right IRIS as well as the wrong one
    assert got.notna().all()
    assert (got.astype(str).str[:5] == df["code_insee"]).all()


def test_points_are_reprojected_before_the_join(tmp_path):
    """The sales carry degrees and the GPKG is Lambert 93, so to_crs() is load-bearing."""
    import geopandas as gpd
    from shapely.geometry import box

    df = _sales_frame()
    assert _join_iris(df, _fixture_gpkg(tmp_path), "contours_iris").notna().all()

    # the raw degrees fall nowhere near the polygons, so a dropped or reversed to_crs()
    # cannot accidentally reproduce the assertion above
    boxes = gpd.GeoSeries([box(r[2], r[3], r[4], r[5]) for r in FIXTURE_IRIS], crs="EPSG:2154")
    extent = box(*boxes.total_bounds).buffer(5000)
    raw = list(gpd.points_from_xy(df["longitude"], df["latitude"]))
    swapped = list(gpd.points_from_xy(df["latitude"], df["longitude"]))
    assert not any(extent.contains(p) for p in raw + swapped)


@pytest.mark.skipif(not REAL_GPKG.exists(), reason="CONTOURS-IRIS.gpkg (167 MB) not fetched")
def test_real_gpkg_poissy_sale_leaves_the_saint_germain_quartier():
    """The measured regression: 26 Poissy sales published as a Saint-Germain-en-Laye quartier."""
    df = pd.DataFrame(
        {
            "code_insee": ["78498", "78498", "78498", "78498"],
            "longitude": [2.054762, 2.017542, 2.060603, 2.051880],
            "latitude": [48.925677, 48.921108, 48.935268, 48.928179],
        }
    )
    got = _join_iris(df, REAL_GPKG, "contours_iris")

    assert got.iloc[0] != "785510101"
    assert got.notna().all()
    assert (got.astype(str).str[:5] == "78498").all()
    # the three controls already matched correctly and must be untouched
    assert got.iloc[1:].to_list() == ["784980116", "784980104", "784980108"]


def test_fetch_iris_extracts_under_the_data_dir(tmp_path, monkeypatch):
    """The .7z already honoured FRRE_DATA_DIR; the 167 MB extract landed in the checkout."""
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(geo, "REPO_ROOT", repo)
    paths = Paths(root=tmp_path / "data").ensure()

    def _fake_download(url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"7z\xbc\xaf\x27\x1c")
        return dest

    member = "CONTOURS-IRIS_3-0_GPKG_LAMB93_FXX-ED2025-01-01/DONNEES/iris.gpkg"

    class _Archive:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def list(self):
            return [SimpleNamespace(filename=member)]

        def extract(self, path, targets):
            out = Path(path) / member
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"GPKG fixture")

    monkeypatch.setattr(geo, "download", _fake_download)
    monkeypatch.setitem(sys.modules, "py7zr", SimpleNamespace(SevenZipFile=lambda _: _Archive()))

    dest = geo.fetch_iris(load_config(), paths)

    assert dest == paths.raw / "iris" / "CONTOURS-IRIS.gpkg"
    assert dest.read_bytes() == b"GPKG fixture"
    assert (paths.raw / "iris" / "CONTOURS-IRIS_3-0__GPKG_LAMB93_FXX_2025-01-01.7z").exists()
    assert not (repo / "data").exists()  # nothing written into the checkout


def test_an_existing_checkout_copy_is_still_a_cache_hit(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    cached = repo / "data" / "raw" / "iris" / "CONTOURS-IRIS.gpkg"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"already here")
    monkeypatch.setattr(geo, "REPO_ROOT", repo)
    paths = Paths(root=tmp_path / "data").ensure()

    # re-extracting 167 MB into a second tree because FRRE_DATA_DIR moved is not the fix
    assert geo.fetch_iris(load_config(), paths) == cached
    assert not (paths.raw / "iris").exists()
