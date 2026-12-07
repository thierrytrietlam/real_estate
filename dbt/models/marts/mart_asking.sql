-- Phase 3 (finding A7): TRUE listing feed aggregates from a licensed aggregator only.
-- Portal "price pages" are modeled estimates (in IDF they blend the notarial base BIEN)
-- and are never ingested into this mart.

{{ config(enabled=var('asking_enabled', false)) }}

select
    code_insee,
    periode,
    typologie,
    cast(asking_median_m2 as double) as asking_median_m2,
    cast(n_listings as bigint)       as n_listings,
    source
from {{ stage_parquet('asking') }}
where asking_median_m2 is not null
  and n_listings >= {{ var('min_cell_n') }}
