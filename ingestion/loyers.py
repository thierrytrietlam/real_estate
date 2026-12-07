"""ANIL Carte des loyers adapter (Phase 2 bonus).

Modeled rent indicators per commune, split T1-T2 / T3plus / maison. Resources move with each
millesime, so the adapter discovers the CSVs through the stable data.gouv.fr dataset API.
Mandatory citation (rendered in the site footer): Estimations ANIL a partir des donnees du
Groupe SeLoger et de leboncoin.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pandas as pd

from ingestion.common import Config, Paths, download, http_client, log, update_source_state

# Verified against the live files: the commune key is INSEE_C and the value is loypredm2.
# id_zone is the modelling "maille" id, NOT a commune code, so it must never be a candidate.
INSEE_CANDIDATES = ["INSEE_C", "insee_c", "CODGEO", "codgeo", "INSEE_COM"]
# Exact names only: a substring match on "pred" also hits TYPPRED, which holds "maille".
VALUE_CANDIDATES = ["loypredm2", "loyer_m2", "loypred"]

# ANIL ships one file per typologie. Match the FILENAME, which is stable and unambiguous
# (pred-app = all apartment sizes, pred-app12 = T1-T2, pred-app3 = T3+, pred-mai = maison).
# Never match against the full URL: its timestamp digits (20251211-145010) satisfy loose
# patterns like "appart.*1.*2" and collapse every file onto one typologie.
FILE_PATTERNS = [
    (re.compile(r"app12", re.I), "t1_t2"),
    (re.compile(r"app3", re.I), "t3_plus"),
    (re.compile(r"mai", re.I), "maison"),
    (re.compile(r"app", re.I), "appartement"),
]
# Fallback on the human title, with patterns that cannot collide.
TITLE_PATTERNS = [
    (re.compile(r"1\s*ou\s*2\s*pi", re.I), "t1_t2"),
    (re.compile(r"3\s*pi[eè]ces?\s*ou\s*plus", re.I), "t3_plus"),
    (re.compile(r"maison", re.I), "maison"),
    (re.compile(r"appartement", re.I), "appartement"),
]


def _typologie_from_name(filename: str, title: str = "") -> str:
    for pat, typ in FILE_PATTERNS:
        if pat.search(filename):
            return typ
    for pat, typ in TITLE_PATTERNS:
        if pat.search(title):
            return typ
    return "ensemble"


def fetch_loyers(cfg: Config, paths: Paths) -> int:
    api = cfg.loyers.datagouv_api.rstrip("/")
    with http_client() as client:
        resp = client.get(f"{api}/datasets/{cfg.loyers.dataset_slug}/")
        if resp.status_code == 404 and cfg.loyers.fallback_search:
            found = client.get(f"{api}/datasets/", params={"q": cfg.loyers.fallback_search, "page_size": 5})
            found.raise_for_status()
            hits = [d for d in found.json().get("data", []) if "loyer" in d.get("title", "").lower()]
            if not hits:
                update_source_state(paths, "loyers", status="not_found")
                log.warning("loyers: dataset not found on data.gouv.fr, module stays off")
                return 0
            resp = client.get(f"{api}/datasets/{hits[0]['id']}/")
        resp.raise_for_status()
        dataset = resp.json()

    resources = [
        r for r in dataset.get("resources", [])
        if (r.get("format") or "").lower() == "csv"
    ]
    if not resources:
        update_source_state(paths, "loyers", status="no_csv_resource")
        return 0

    frames = []
    for r in resources:
        url = r.get("url", "")
        title = r.get("title") or ""
        filename = Path(url).name or "loyers.csv"
        name = f"{title} [{filename}]"
        dest = paths.raw / "loyers" / filename
        try:
            download(url, dest)
            # Files are Latin-1 with ';' separators and decimal commas; reading them as UTF-8
            # raises on the first accented commune name and silently disabled this whole module.
            df = pd.read_csv(dest, sep=cfg.loyers.csv_sep, encoding=cfg.loyers.encoding, dtype=str)
        except Exception as exc:  # noqa: BLE001
            log.warning("loyers: resource %s unreadable (%s)", name, exc)
            continue
        insee_col = next((c for c in INSEE_CANDIDATES if c in df.columns), None)
        value_col = next((c for c in VALUE_CANDIDATES if c in df.columns), None)
        if not insee_col or not value_col:
            log.warning("loyers: %s has no recognizable commune/value column", dest.name)
            continue
        keep = [insee_col, value_col] + [c for c in ("nbobs_com", "R2_adj", "TYPPRED") if c in df.columns]
        sub = df[keep].copy()
        sub = sub.rename(columns={insee_col: "code_insee", value_col: "loyer_m2"})
        for numeric in ("loyer_m2", "R2_adj"):
            if numeric in sub.columns:
                sub[numeric] = pd.to_numeric(
                    sub[numeric].str.replace(",", ".", regex=False), errors="coerce"
                )
        sub = sub.dropna(subset=["loyer_m2"])
        # The publisher's own reliability caveat, carried through so the site can show it.
        if "R2_adj" in sub.columns and "nbobs_com" in sub.columns:
            sub["fiable"] = (sub["R2_adj"] >= 0.5) & (pd.to_numeric(sub["nbobs_com"], errors="coerce") >= 30)
        sub["typologie"] = _typologie_from_name(filename, title)
        sub["millesime"] = str(dataset.get("title", ""))[:80]
        frames.append(sub)

    if not frames:
        update_source_state(paths, "loyers", status="no_parsable_resource")
        return 0

    all_df = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["code_insee", "typologie"])
    out_dir = paths.stage / "loyers"
    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.register("l", all_df)
    con.execute(f"copy (select * from l) to '{(out_dir / 'loyers.parquet').as_posix()}' (format parquet)")
    update_source_state(
        paths, "loyers",
        status="loaded", rows=len(all_df),
        license=cfg.loyers.license, citation=cfg.loyers.citation,
    )
    log.info("loyers: %s commune indicators", f"{len(all_df):,}")
    return len(all_df)
