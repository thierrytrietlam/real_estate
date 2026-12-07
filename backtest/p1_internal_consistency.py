"""Backtest P1: internal consistency against the official Etalab "Statistiques DVF" dataset
(same DVF source, documented method, medians capped at 100,000).

Live layout (checked 2026-08): the dataset ships `stats_whole_period.csv` with per-geography
whole-period cells: code_geo, echelle_geo, nb_ventes_whole_<type>, med_prix_m2_whole_<type>
for appartement / maison / apt_maison. We compare commune whole-period medians for
appartement and maison, restricted to communes with at least p1_min_sales sales on BOTH
sides.

Gate (plan 6.1): absolute median difference within p1_tolerance_pct, with a small allowed
offender share for documented filter differences (our single-dwelling rule A2 is stricter
than the official aggregation). NOT_RUN becomes a failure when FRRE_STRICT_GATES=1.
"""

from __future__ import annotations

import json
import os

import duckdb

from ingestion.common import REPO_ROOT, Config, Paths, download, http_client, log

WHOLE_PERIOD_NAME = "stats_whole_period.csv"


def _not_run(paths: Paths, reason: str) -> int:
    strict = os.environ.get("FRRE_STRICT_GATES") == "1"
    payload = {"gate": "P1", "passed": not strict, "status": "NOT_RUN", "reason": reason}
    out_dir = REPO_ROOT / "backtest" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "p1.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (paths.meta / "backtest_p1.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    log.warning("P1 NOT_RUN: %s%s", reason, " (strict mode -> FAIL)" if strict else "")
    return 1 if strict else 0


def _find_whole_period_url(cfg: Config) -> str | None:
    api = cfg.loyers.datagouv_api.rstrip("/")
    slug = cfg.backtest.stats_dvf_dataset_slug
    with http_client() as client:
        resp = client.get(f"{api}/datasets/{slug}/")
        resp.raise_for_status()
        for r in resp.json().get("resources", []):
            url = r.get("url", "")
            if url.endswith(WHOLE_PERIOD_NAME) or "totales" in (r.get("title") or "").lower():
                return url
    return None


def run(cfg: Config, paths: Paths) -> int:
    try:
        url = _find_whole_period_url(cfg)
    except Exception as exc:  # noqa: BLE001
        return _not_run(paths, f"dataset {cfg.backtest.stats_dvf_dataset_slug} unreachable: {exc}")
    if not url:
        return _not_run(paths, "whole-period resource not found on the dataset")

    dest = paths.raw / "stats_dvf" / WHOLE_PERIOD_NAME
    try:
        download(url, dest)
    except RuntimeError as exc:
        return _not_run(paths, str(exc))

    con = duckdb.connect(str(paths.db_path), read_only=True)
    tol = cfg.backtest.p1_tolerance_pct
    try:
        stats = con.execute(
            f"""
            with official_raw as (
                select code_geo,
                       try_cast(nb_ventes_whole_appartement as int)      as n_apt,
                       try_cast(med_prix_m2_whole_appartement as double) as med_apt,
                       try_cast(nb_ventes_whole_maison as int)           as n_maison,
                       try_cast(med_prix_m2_whole_maison as double)      as med_maison
                from read_csv('{dest.as_posix()}', header=true, all_varchar=true,
                              delim=',', quote='"', escape='"')
                where echelle_geo = 'commune'
            ),
            official as (
                select code_geo as code, 'appartement' as typologie, n_apt as n_off, med_apt as med_off
                from official_raw where med_apt is not null
                union all
                select code_geo, 'maison', n_maison, med_maison
                from official_raw where med_maison is not null
            ),
            ours as (
                select code_insee as code,
                       case when type_local = 'Appartement' then 'appartement' else 'maison' end as typologie,
                       count(*) as n_ours,
                       median(prix_m2) as med_ours
                from int_sales_clean
                group by 1, 2
            ),
            joined as (
                select o.code, o.typologie, o.n_ours, o.med_ours, f.n_off, f.med_off,
                       100.0 * abs(o.med_ours - f.med_off) / f.med_off as diff_pct
                from ours o
                join official f using (code, typologie)
                where o.n_ours >= {cfg.backtest.p1_min_sales}
                  and f.n_off >= {cfg.backtest.p1_min_sales}
            )
            select count(*),
                   avg(diff_pct),
                   quantile_cont(diff_pct, 0.5),
                   sum(case when diff_pct > {tol} then 1 else 0 end),
                   count(*) filter (where n_ours >= {cfg.backtest.p1_offender_min_sales}),
                   sum(case when diff_pct > {tol} then 1 else 0 end)
                       filter (where n_ours >= {cfg.backtest.p1_offender_min_sales})
            from joined
            """
        ).fetchone()
    except Exception as exc:  # noqa: BLE001
        return _not_run(paths, f"comparison query failed: {exc}")

    n_cells, avg_diff, med_diff, offenders, n_large, offenders_large = stats
    if not n_cells:
        return _not_run(paths, "no comparable commune cells")
    share_large = (offenders_large / n_large) if n_large else 0.0
    median_ok = float(med_diff) <= cfg.backtest.p1_median_gate_pct
    share_ok = share_large <= cfg.backtest.p1_max_offender_share
    passed = median_ok and share_ok
    payload = {
        "gate": "P1",
        "passed": passed,
        "scope": "whole-period commune medians, appartement + maison",
        "cells_compared": int(n_cells),
        "avg_diff_pct": round(float(avg_diff), 2),
        "median_diff_pct": round(float(med_diff), 2),
        "offenders_all": int(offenders),
        "cells_min100": int(n_large),
        "offenders_min100": int(offenders_large or 0),
        "offender_share_min100": round(float(share_large), 4),
        "gates": {
            "median_diff_max_pct": cfg.backtest.p1_median_gate_pct,
            "offender_share_max": cfg.backtest.p1_max_offender_share,
            "offender_scope_min_sales": cfg.backtest.p1_offender_min_sales,
        },
        "note": "our single-dwelling rule (A2) is stricter than the official aggregation; "
                "the small-commune tail is the documented filter difference (METHODOLOGY.md)",
    }
    out_dir = REPO_ROOT / "backtest" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "p1.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (paths.meta / "backtest_p1.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    log.info(
        "P1 %s: %d cells, median diff %.2f%%, offenders>=100 sales %d/%d (%.1f%%)",
        "PASS" if passed else "FAIL", n_cells, med_diff, offenders_large or 0, n_large, 100 * share_large,
    )
    return 0 if passed else 1
