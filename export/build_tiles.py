"""PMTiles build (plan step 8): communes + IRIS polygons compiled once per millesime.

Runs where tippecanoe exists (Linux CI; not available on Windows). The demo map uses the
GeoJSON path instead, so this script is optional locally. The latest ensemble-year median is
joined as a tile attribute so the map colors polygons without extra fetches at low zooms.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import duckdb

from export.export_marts import web_tiles_dir
from ingestion.common import Config, Paths, log
from ingestion.geo import merge_contours


def build(cfg: Config, paths: Paths) -> Path | None:
    tippecanoe = shutil.which("tippecanoe")
    if not tippecanoe:
        log.warning("tippecanoe not found: skipping PMTiles (GeoJSON path stays active). "
                    "CI installs it on ubuntu (see rebuild workflow).")
        return None

    con = duckdb.connect(str(paths.db_path), read_only=True)
    latest_year = con.execute(
        "select max(periode) from mart_prices where level='commune' and period_type='year'"
    ).fetchone()[0]
    values = dict(
        con.execute(
            """select code, median_prix_m2 from mart_prices
               where level='commune' and period_type='year' and periode=? and typologie='ensemble'""",
            [latest_year],
        ).fetchall()
    )

    fc = merge_contours(paths)
    out_dir = web_tiles_dir()  # same resolution export_marts uses to set manifest.mode
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "communes.pmtiles"

    with tempfile.NamedTemporaryFile("w", suffix=".geojsonl", delete=False, encoding="utf-8") as fh:
        tmp = Path(fh.name)
        for f in fc["features"]:
            code = f.get("properties", {}).get("code", "")
            f["properties"]["median"] = values.get(code)
            fh.write(json.dumps(f, ensure_ascii=False) + "\n")

    cmd = [
        tippecanoe, "-o", str(out), "--force",
        "-l", "communes", "-zg", "--coalesce-densest-as-needed", "--extend-zooms-if-still-dropping",
        str(tmp),
    ]
    subprocess.run(cmd, check=True)
    tmp.unlink(missing_ok=True)
    log.info("PMTiles written: %s", out)
    return out


if __name__ == "__main__":
    from ingestion.common import load_config

    build(load_config(), Paths().ensure())
