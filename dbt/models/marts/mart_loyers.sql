-- Phase 2 bonus: ANIL carte des loyers, ingested as-is (modeled rent indicators).
-- Mandatory citation rendered by the site footer (see meta.source_state).

{{ config(enabled=var('loyers_enabled', false)) }}

select
    l.code_insee,
    l.typologie,
    cast(l.loyer_m2 as double) as loyer_m2,
    l.millesime,
    d.nom,
    d.code_departement,
    d.code_region
from {{ stage_parquet('loyers') }} l
left join {{ ref('stg_dim_commune') }} d using (code_insee)
where l.loyer_m2 is not null
