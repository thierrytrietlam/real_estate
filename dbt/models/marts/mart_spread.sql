-- Phase 3 (finding A7): asking vs sold spread, time-aligned.
-- Definitive spread compares listings of period P with SALES OF PERIOD P once DVF publishes it.
-- Until then the latest sales quarter is used and the row is flagged provisional (DVF lags
-- 6-12 months). Backtest P4 alerts when a commune leaves the 0-25% band.

{{ config(enabled=var('asking_enabled', false)) }}

with sold as (
    select code, periode, typologie, median_prix_m2, n_ventes
    from {{ ref('mart_prices') }}
    where level = 'commune' and period_type = 'quarter'
),

latest_sold as (
    select code, typologie, max(periode) as latest_periode
    from sold group by 1, 2
),

asking as (
    select * from {{ ref('mart_asking') }}
)

select
    a.code_insee,
    a.periode                                   as periode_annonces,
    coalesce(s_exact.periode, s_late.periode)   as periode_ventes,
    a.typologie,
    a.asking_median_m2,
    coalesce(s_exact.median_prix_m2, s_late.median_prix_m2) as sold_median_m2,
    round(
        100.0 * (a.asking_median_m2 - coalesce(s_exact.median_prix_m2, s_late.median_prix_m2))
        / coalesce(s_exact.median_prix_m2, s_late.median_prix_m2), 1
    )                                           as spread_pct,
    a.n_listings,
    coalesce(s_exact.n_ventes, s_late.n_ventes) as n_ventes,
    (s_exact.periode is null)                   as provisoire
from asking a
left join sold s_exact
    on s_exact.code = a.code_insee and s_exact.typologie = a.typologie and s_exact.periode = a.periode
left join latest_sold ls
    on ls.code = a.code_insee and ls.typologie = a.typologie
left join sold s_late
    on s_late.code = ls.code and s_late.typologie = ls.typologie and s_late.periode = ls.latest_periode
where coalesce(s_exact.median_prix_m2, s_late.median_prix_m2) is not null
