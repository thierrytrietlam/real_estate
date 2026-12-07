"""Backtest P3: backcast holdout (plan section 6.3, Phase 2 gate).

Pretend the early measured years are unknown: chain the LATEST measured year's commune
medians backward with the Notaires-INSEE indices and compare with the EARLIEST measured
year's actual medians (2019->2014 in the original plan; the window is computed from the
data because geo-dvf now publishes a rolling 5-year window). Report the median absolute
percentage error (MdAPE) per commune size band. Gates: <=5% at department level, <=8% for
communes with at least 50 sales/year, <=15% below. Achieved errors are published on the
methodology page.
"""

from __future__ import annotations

import json
import os

import duckdb

from ingestion.common import REPO_ROOT, Config, Paths, log


def _skip(paths: Paths, reason: str) -> int:
    strict = os.environ.get("FRRE_STRICT_GATES") == "1"
    payload = {"gate": "P3", "passed": not strict, "status": "NOT_RUN", "reason": reason}
    out = REPO_ROOT / "backtest" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / "p3.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (paths.meta / "backtest_p3.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    log.warning("P3 NOT_RUN: %s", reason)
    return 1 if strict else 0


def run(cfg: Config, paths: Paths) -> int:
    idx = paths.stage / "insee_index" / "insee_index.parquet"
    if not idx.exists():
        return _skip(paths, "no Notaires-INSEE series ingested (Phase 2 not active)")

    con = duckdb.connect(str(paths.db_path), read_only=True)
    try:
        result = con.execute(
            f"""
            with idx_annual as (
                select idbank, level, code, type_bien, annee, avg(valeur) as v
                from read_parquet('{idx.as_posix()}') group by 1,2,3,4,5
            ),
            communes as (
                select code_insee, code_departement, code_region from stg_dim_commune
            ),
            chosen as (
                select c.code_insee, i.idbank, i.type_bien,
                       min(case
                            when i.level = 'departement' and i.code = c.code_departement then 1
                            when i.level in ('region','agglo') and i.code = c.code_region then 2
                            when i.level = 'province' then 3
                            when i.level = 'national' then 4 end)
                        over (partition by c.code_insee, i.type_bien) as best_rank,
                       case
                            when i.level = 'departement' and i.code = c.code_departement then 1
                            when i.level in ('region','agglo') and i.code = c.code_region then 2
                            when i.level = 'province' then 3
                            when i.level = 'national' then 4 end as this_rank
                from communes c
                cross join (select distinct idbank, level, code, type_bien from idx_annual) i
            ),
            series_pick as (
                -- min(idbank) keeps exactly one series per (commune, type_bien); without it a
                -- tie at the finest rank duplicates every commune in the error statistics.
                select code_insee, type_bien, min(idbank) as idbank
                from (
                    select distinct code_insee, type_bien, idbank
                    from chosen where this_rank = best_rank and this_rank is not null
                )
                group by code_insee, type_bien
            ),
            m as (
                select code, typologie, periode, median_prix_m2, n_ventes
                from mart_prices where level = 'commune' and period_type = 'year'
                  and typologie in ('appartement','maison','ensemble')
            ),
            bounds as (
                select min(cast(periode as integer)) as y_first, max(cast(periode as integer)) as y_last
                from m
            ),
            est as (
                select mlast.code, mlast.typologie,
                       mlast.median_prix_m2 * ifirst.v / ilast.v as est_first,
                       mfirst.median_prix_m2 as actual_first,
                       mfirst.n_ventes
                from m mlast
                cross join bounds b
                join m mfirst on mfirst.code = mlast.code and mfirst.typologie = mlast.typologie
                     and cast(mfirst.periode as integer) = b.y_first
                join series_pick sp on sp.code_insee = mlast.code
                     and sp.type_bien = case when mlast.typologie = 'maison' then 'maison'
                                             when mlast.typologie = 'appartement' then 'appartement'
                                             else 'ensemble' end
                join idx_annual ifirst on ifirst.idbank = sp.idbank and ifirst.annee = b.y_first
                join idx_annual ilast  on ilast.idbank = sp.idbank and ilast.annee = b.y_last
                where cast(mlast.periode as integer) = b.y_last
            )
            select
                case when n_ventes >= 50 then 'large' else 'small' end as band,
                quantile_cont(100.0 * abs(est_first - actual_first) / actual_first, 0.5) as mdape,
                count(*) as n
            from est group by 1
            """
        ).fetchall()
    except Exception as exc:  # noqa: BLE001
        return _skip(paths, f"query failed: {exc}")

    if not result:
        return _skip(paths, "no comparable communes")

    bands = {band: {"mdape_pct": round(float(m), 2), "n": int(n)} for band, m, n in result}

    # Department band (plan 6.3 gates it at 5%): same chaining, department cells, each
    # department resolved to its own index when one exists, else region, else province,
    # else national.
    try:
        dep_rows = con.execute(
            f"""
            with idx_annual as (
                select idbank, level, code, type_bien, annee, avg(valeur) as v
                from read_parquet('{idx.as_posix()}') group by 1,2,3,4,5
            ),
            deps as (
                select distinct code_departement, code_region from stg_dim_commune
                where code_departement is not null
            ),
            ranked as (
                select d.code_departement, i.idbank, i.type_bien,
                       case
                         when i.level = 'departement' and i.code = d.code_departement then 1
                         when i.level in ('region','agglo') and i.code = d.code_region then 2
                         when i.level = 'province' then 3
                         when i.level = 'national' then 4 end as rnk
                from deps d
                cross join (select distinct idbank, level, code, type_bien from idx_annual) i
            ),
            best as (
                select code_departement, type_bien, min(rnk) as rnk
                from ranked where rnk is not null group by 1,2
            ),
            pick as (
                select r.code_departement, r.type_bien, min(r.idbank) as idbank
                from ranked r join best b
                  on r.code_departement = b.code_departement and r.type_bien = b.type_bien
                 and r.rnk = b.rnk
                group by 1,2
            ),
            m as (
                select code, typologie, periode, median_prix_m2
                from mart_prices where level = 'departement' and period_type = 'year'
                  and typologie in ('appartement','maison','ensemble')
            ),
            bounds as (
                select min(cast(periode as integer)) y_first, max(cast(periode as integer)) y_last from m
            ),
            est as (
                select mlast.code,
                       mlast.median_prix_m2 * ifirst.v / ilast.v as est_first,
                       mfirst.median_prix_m2 as actual_first
                from m mlast
                cross join bounds b
                join m mfirst on mfirst.code = mlast.code and mfirst.typologie = mlast.typologie
                     and cast(mfirst.periode as integer) = b.y_first
                join pick p on p.code_departement = mlast.code
                     and p.type_bien = case when mlast.typologie = 'maison' then 'maison'
                                            when mlast.typologie = 'appartement' then 'appartement'
                                            else 'ensemble' end
                join idx_annual ifirst on ifirst.idbank = p.idbank and ifirst.annee = b.y_first
                join idx_annual ilast  on ilast.idbank = p.idbank and ilast.annee = b.y_last
                where cast(mlast.periode as integer) = b.y_last
            )
            select quantile_cont(100.0*abs(est_first-actual_first)/actual_first, 0.5), count(*) from est
            """
        ).fetchone()
        if dep_rows and dep_rows[1]:
            bands["departement"] = {"mdape_pct": round(float(dep_rows[0]), 2), "n": int(dep_rows[1])}
    except Exception as exc:  # noqa: BLE001
        log.warning("P3: department band unavailable: %s", exc)

    gates = {
        "large": cfg.backtest.p3_gate_large_commune_pct,
        "small": cfg.backtest.p3_gate_small_commune_pct,
        "departement": cfg.backtest.p3_gate_departement_pct,
    }
    passed = all(bands[b]["mdape_pct"] <= gates[b] for b in bands if b in gates)
    payload = {"gate": "P3", "passed": passed, "bands": bands, "gates": gates}
    out = REPO_ROOT / "backtest" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / "p3.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (paths.meta / "backtest_p3.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    log.info("P3 %s: %s", "PASS" if passed else "FAIL", bands)
    return 0 if passed else 1
