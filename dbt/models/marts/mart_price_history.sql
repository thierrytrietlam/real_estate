-- Phase 2 (finding A6): measured medians unioned with backcast estimates from 2000 up to
-- the first measured year (the geo-dvf publication is a rolling 5-year window, so the
-- measured floor moves; the base year is computed, never hardcoded).
-- Each commune chains to the FINEST available Notaires-INSEE index:
--   departement > region/agglo > province > national.
-- Backcast rows carry is_estimated = true, index_used, and a confidence score; the frontend
-- renders them dashed. Estimates are NEVER presented as observed sales. The indices are
-- hedonic quality-constant while our medians are raw: the composition bias and the Q3 2022
-- series break are documented on the methodology page.

{{ config(enabled=var('history_enabled', false)) }}

{% set level_priority = {'departement': 1, 'region': 2, 'agglo': 2, 'province': 3, 'national': 4} %}

with measured as (
    select
        level, code, periode, typologie,
        median_prix_m2, p25_prix_m2, p75_prix_m2, n_ventes, confidence,
        false        as is_estimated,
        null         as index_used,
        cast(null as integer) as index_level_rank
    from {{ ref('mart_prices') }}
    where level = 'commune' and period_type = 'year'
),

idx_annual as (
    select idbank, level, code, type_bien, annee, avg(valeur) as index_value
    from {{ stage_parquet('insee_index') }}
    group by 1, 2, 3, 4, 5
),

commune_ref as (
    select code_insee, code_departement, code_region from {{ ref('stg_dim_commune') }}
),

-- resolve, per commune and type_bien, the finest series available
candidates as (
    select
        c.code_insee,
        i.idbank,
        i.type_bien,
        case
            when i.level = 'departement' and i.code = c.code_departement then 1
            when i.level in ('region', 'agglo') and i.code = c.code_region then 2
            when i.level = 'province' then 3
            when i.level = 'national' then 4
        end as level_rank
    from commune_ref c
    cross join (select distinct idbank, level, code, type_bien from idx_annual) i
    where case
            when i.level = 'departement' and i.code = c.code_departement then 1
            when i.level in ('region', 'agglo') and i.code = c.code_region then 2
            when i.level = 'province' then 3
            when i.level = 'national' then 4
          end is not null
),

best as (
    select code_insee, type_bien, min(level_rank) as level_rank
    from candidates group by 1, 2
),

chosen as (
    -- one series per (commune, type_bien): min(idbank) breaks ties deterministically when two
    -- series share the finest rank, otherwise a commune would be backcast twice.
    select code_insee, type_bien, level_rank, min(idbank) as idbank
    from (
        select distinct c.code_insee, c.type_bien, c.level_rank, c.idbank
        from candidates c
        join best b
          on c.code_insee = b.code_insee and c.type_bien = b.type_bien and c.level_rank = b.level_rank
    )
    group by code_insee, type_bien, level_rank
),

base as (
    -- first measured year = chaining base, computed PER SERIES: the A5 suppression removes the
    -- oldest cell of some (code, typologie) pairs, and one global min(periode) would leave every
    -- such series with no base row and therefore no history at all.
    select code, typologie, median_prix_m2 as base_median, base_y
    from (
        select
            code,
            typologie,
            median_prix_m2,
            cast(periode as integer) as base_y,
            row_number() over (
                partition by code, typologie order by cast(periode as integer)
            ) as rn
        from measured
    )
    where rn = 1
),

backcast as (
    select
        'commune'                       as level,
        b.code,
        cast(i.annee as varchar)        as periode,
        b.typologie,
        round(b.base_median * i.index_value / ibase.index_value) as median_prix_m2,
        cast(null as double)            as p25_prix_m2,
        cast(null as double)            as p75_prix_m2,
        cast(null as bigint)            as n_ventes,
        'estimation'                    as confidence,
        true                            as is_estimated,
        c.idbank                        as index_used,
        c.level_rank                    as index_level_rank
    from base b
    join chosen c
      on c.code_insee = b.code
     and c.type_bien = case
            -- the room typologies are apartments by construction (int_sales_clean tests Maison
            -- first, finding A4), so everything that is not maison and not the all-dwellings
            -- ensemble chains on the Appartement index, never on Ensemble.
            when b.typologie = 'maison' then 'maison'
            when b.typologie = 'ensemble' then 'ensemble'
            else 'appartement'
         end
    join idx_annual i     on i.idbank = c.idbank and i.annee >= 2000 and i.annee < b.base_y
    join idx_annual ibase on ibase.idbank = c.idbank and ibase.annee = b.base_y
)

select * from measured
union all
select * from backcast
