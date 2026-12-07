"""Geography adapter: communes/departements/regions (geo.api.gouv.fr), contours, COG passage.

Audit finding O3: commune codes move every year (110 communes fused into 46 in 2024 alone).
Every historical code is harmonized to the pinned COG millesime through the INSEE table de
passage. When the table is not available locally, the mapper degrades to identity with a
loud warning and a source_state flag, so a demo build still runs.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import zipfile
from pathlib import Path

import duckdb
import pandas as pd

from ingestion.common import (
    REPO_ROOT,
    Config,
    Paths,
    download,
    http_client,
    log,
    thread_map,
    update_source_state,
)

# Paris, Lyon, Marseille: DVF codes sales at arrondissement level (751xx, 693xx, 132xx),
# so arrondissements are first-class "communes" in the spine and the city polygon is
# replaced by arrondissement polygons on the map.
PLM_CITY_CODES = {"75056": "75", "69123": "69", "13055": "13"}
ARR_PREFIX_TO_DEP = {"751": "75", "693": "69", "132": "13"}


def _arr_dep(code: str) -> str | None:
    return ARR_PREFIX_TO_DEP.get(code[:3])


def fetch_communes(cfg: Config, paths: Paths) -> int:
    """dim_commune reference: code, name, department, region, population (arrondissements included)."""
    url = (
        f"{cfg.geo.api_base}/communes"
        "?fields=nom,code,codeDepartement,codeRegion,population,centre&format=json"
    )
    with http_client() as client:
        resp = client.get(url)
        resp.raise_for_status()
        communes = resp.json()
        arr = client.get(
            f"{cfg.geo.api_base}/communes",
            params={
                "type": "arrondissement-municipal",
                "fields": "nom,code,codeDepartement,codeRegion,population,centre",
                "format": "json",
            },
        )
        arrondissements = arr.json() if arr.status_code == 200 and isinstance(arr.json(), list) else []
    rows = []
    for c in list(communes) + list(arrondissements):
        code = c.get("code")
        centre = (c.get("centre") or {}).get("coordinates") or [None, None]
        rows.append(
            {
                "code_insee": code,
                "nom": c.get("nom"),
                "code_departement": c.get("codeDepartement") or _arr_dep(str(code)) or "",
                "code_region": str(c.get("codeRegion") or ""),
                "population": c.get("population"),
                "lon": centre[0],
                "lat": centre[1],
            }
        )
    df = pd.DataFrame(rows).drop_duplicates(subset=["code_insee"])

    with http_client() as client:
        deps = client.get(f"{cfg.geo.api_base}/departements?fields=nom,code,codeRegion").json()
        regs = client.get(f"{cfg.geo.api_base}/regions?fields=nom,code").json()
    dep_df = pd.DataFrame(deps).rename(columns={"code": "code_departement", "nom": "nom_departement"})
    reg_df = pd.DataFrame(regs).rename(columns={"code": "code_region", "nom": "nom_region"})
    reg_df["code_region"] = reg_df["code_region"].astype(str)
    dep_df["codeRegion"] = dep_df["codeRegion"].astype(str)

    df = df.merge(
        dep_df[["code_departement", "nom_departement", "codeRegion"]], on="code_departement", how="left"
    )
    # arrondissements sometimes come without codeRegion: fill from their department
    df["code_region"] = df["code_region"].where(df["code_region"] != "", df["codeRegion"])
    df = df.drop(columns=["codeRegion"]).merge(reg_df, on="code_region", how="left")

    out_dir = paths.stage / "dim_commune"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "dim_commune.parquet"
    con = duckdb.connect()
    con.register("df", df)
    con.execute(f"copy (select * from df) to '{out.as_posix()}' (format parquet)")
    update_source_state(
        paths, "geo_communes", license=cfg.geo.license, citation=cfg.geo.citation,
        rows=len(df), status="loaded",
    )
    log.info("dim_commune: %s communes", f"{len(df):,}")
    return len(df)


def fetch_contours(cfg: Config, paths: Paths) -> list[Path]:
    """Commune contours per built department (GeoJSON, demo map path).

    The full-France PMTiles path uses the same files, merged, in export/build_tiles.py.
    """
    out_dir = paths.raw / "geo" / "contours"
    out_dir.mkdir(parents=True, exist_ok=True)
    deps = cfg.run.departments
    if not deps:
        # Full France: fetch all departments' contours (used by tippecanoe in CI).
        with http_client() as client:
            deps = [d["code"] for d in client.get(f"{cfg.geo.api_base}/departements?fields=code").json()]
    plm_deps = set(PLM_CITY_CODES.values())

    def _one(dep: str) -> Path:
        dest = out_dir / f"communes_{dep}.geojson"
        if dest.exists():
            return dest
        url = f"{cfg.geo.api_base}/departements/{dep}/communes?format=geojson&geometry=contour"
        with http_client(timeout=180.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            fc = resp.json()
            if dep in plm_deps:
                # replace the single city polygon by its arrondissement polygons
                arr = client.get(
                    f"{cfg.geo.api_base}/communes",
                    params={
                        "codeDepartement": dep,
                        "type": "arrondissement-municipal",
                        "format": "geojson",
                        "geometry": "contour",
                    },
                )
                if arr.status_code == 200:
                    arr_fc = arr.json()
                    if arr_fc.get("features"):
                        fc["features"] = [
                            f for f in fc["features"]
                            if f.get("properties", {}).get("code") not in PLM_CITY_CODES
                        ] + arr_fc["features"]
        dest.write_text(json.dumps(fc, ensure_ascii=False), encoding="utf-8")
        log.info("contours %s saved", dep)
        return dest

    return thread_map(_one, deps, label="contours")


def _iris_dest(cfg: Config, paths: Paths) -> Path:
    """Where the 167 MB GPKG lives, mirroring the reader in spatial/iris_join.py.

    A relative local_path resolves under paths.data so FRRE_DATA_DIR redirects the extract
    like the .7z next to it; an existing checkout copy still counts as a cache hit.
    """
    local = Path(cfg.iris.local_path)
    if local.is_absolute():
        return local
    repo_copy = REPO_ROOT / local
    return repo_copy if repo_copy.exists() else paths.raw / "iris" / local.name


def fetch_iris(cfg: Config, paths: Paths) -> Path | None:
    """Download and unpack CONTOURS-IRIS so spatial/iris_join.py can use it.

    IGN ships a 7-Zip archive whose inner path embeds a per-edition delivery id, so the
    member is matched on its `iris.gpkg` suffix rather than a hardcoded path.
    """
    dest = _iris_dest(cfg, paths)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        log.info("iris: %s already present (%.0f MB)", dest.name, dest.stat().st_size / 1e6)
        update_source_state(paths, "iris", status="present", citation=cfg.iris.citation)
        return dest
    if not cfg.iris.archive_url:
        log.warning("iris: no archive_url pinned, code_iris will stay null")
        update_source_state(paths, "iris", status="not_configured")
        return None

    import py7zr

    archive = download(cfg.iris.archive_url, paths.raw / "iris" / Path(cfg.iris.archive_url).name)
    work = paths.raw / "iris" / "_extract"
    work.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(archive) as arc:
        member = next((f.filename for f in arc.list() if f.filename.lower().endswith("iris.gpkg")), None)
        if member is None:
            update_source_state(paths, "iris", status="archive_without_gpkg")
            raise RuntimeError(f"no iris.gpkg inside {archive.name}")
        arc.extract(path=work, targets=[member])
    shutil.move(str(work / member), dest)
    shutil.rmtree(work, ignore_errors=True)
    update_source_state(
        paths, "iris",
        status="loaded", size_mb=round(dest.stat().st_size / 1e6),
        millesime=str(cfg.millesimes.get("iris")),
        license=cfg.iris.license, citation=cfg.iris.citation,
    )
    log.info("iris: extracted %s (%.0f MB)", dest.name, dest.stat().st_size / 1e6)
    return dest


# ---------------------------------------------------------------- COG table de passage


def _passage_frames(path: Path) -> pd.DataFrame | None:
    """Read the INSEE table de passage from zip/xlsx/csv into a raw dataframe."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith((".xlsx", ".csv"))]
            if not names:
                return None
            data = zf.read(names[0])
            inner = Path(names[0])
            if inner.suffix.lower() == ".xlsx":
                return pd.read_excel(io.BytesIO(data), sheet_name=0, header=None, dtype=str)
            return pd.read_csv(io.BytesIO(data), sep=None, engine="python", header=None, dtype=str)
    if path.suffix.lower() == ".xlsx":
        return pd.read_excel(path, sheet_name=0, header=None, dtype=str)
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, sep=None, engine="python", header=None, dtype=str)
    return None


def build_cog_passage(cfg: Config, paths: Paths) -> Path | None:
    """Build old_code -> current_code mapping parquet from the table de passage annuelle.

    The INSEE file is wide: one CODGEO_<year> column per millesime. We map every historical
    code to the newest CODGEO_<year> column present in the file.
    """
    out = paths.stage / "cog_passage" / "cog_passage.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)

    local = Path(cfg.insee.cog_passage_local) if cfg.insee.cog_passage_local else None
    if local and not local.is_absolute():
        local = paths.data.parent / local if (paths.data.parent / local).exists() else paths.data / local
    src: Path | None = None
    if local and local.exists():
        src = local
    elif cfg.insee.cog_passage_url:
        src = download(cfg.insee.cog_passage_url, paths.raw / "insee" / Path(cfg.insee.cog_passage_url).name)

    if src is None:
        log.warning("COG passage table not available: falling back to identity mapping")
        update_source_state(paths, "cog_passage", status="missing_identity_fallback")
        if out.exists():
            out.unlink()
        return None

    raw = _passage_frames(src)
    if raw is None:
        log.warning("COG passage: unreadable file %s, identity fallback", src)
        update_source_state(paths, "cog_passage", status="unreadable_identity_fallback")
        return None

    # Locate the header row: the one containing CODGEO_<year> patterns.
    header_row = None
    pattern = re.compile(r"^CODGEO_(\d{4})$")
    for i in range(min(10, len(raw))):
        cells = [str(v) for v in raw.iloc[i].tolist()]
        if sum(bool(pattern.match(c)) for c in cells) >= 2:
            header_row = i
            break
    if header_row is None:
        log.warning("COG passage: no CODGEO_<year> header found, identity fallback")
        update_source_state(paths, "cog_passage", status="format_unknown_identity_fallback")
        return None

    df = raw.iloc[header_row + 1 :].copy()
    df.columns = [str(v) for v in raw.iloc[header_row].tolist()]
    year_cols = sorted(
        (c for c in df.columns if pattern.match(str(c))),
        key=lambda c: int(pattern.match(str(c)).group(1)),
    )
    target = year_cols[-1]
    pairs = []
    for col in year_cols:
        sub = df[[col, target]].dropna()
        sub.columns = ["code_old", "code_new"]
        pairs.append(sub)
    mapping = pd.concat(pairs).drop_duplicates(subset=["code_old"], keep="last")
    mapping = mapping[mapping["code_old"].str.len() >= 4]

    con = duckdb.connect()
    con.register("m", mapping)
    con.execute(f"copy (select * from m) to '{out.as_posix()}' (format parquet)")
    update_source_state(
        paths, "cog_passage",
        status="loaded", rows=len(mapping), target_millesime=str(target),
        citation="INSEE Code officiel geographique, table de passage annuelle",
    )
    log.info("COG passage: %s codes mapped to %s", f"{len(mapping):,}", target)
    return out


def load_cog_mapping(paths: Paths) -> dict[str, str]:
    """Mapping used by the spatial step. Empty dict means identity."""
    out = paths.stage / "cog_passage" / "cog_passage.parquet"
    if not out.exists():
        return {}
    con = duckdb.connect()
    rows = con.execute(
        f"select code_old, code_new from read_parquet('{out.as_posix()}') where code_old <> code_new"
    ).fetchall()
    return dict(rows)


def contours_manifest(paths: Paths) -> list[str]:
    out_dir = paths.raw / "geo" / "contours"
    return sorted(p.stem.replace("communes_", "") for p in out_dir.glob("communes_*.geojson"))


def merge_contours(paths: Paths, departments: list[str] | None = None) -> dict:
    """Merge per-department GeoJSON into one FeatureCollection (export uses it)."""
    out_dir = paths.raw / "geo" / "contours"
    features = []
    for p in sorted(out_dir.glob("communes_*.geojson")):
        dep = p.stem.replace("communes_", "")
        if departments and dep not in departments:
            continue
        fc = json.loads(p.read_text(encoding="utf-8"))
        features.extend(fc.get("features", []))
    return {"type": "FeatureCollection", "features": features}
