-- Published price cells (finding A5): median + P25 + P75 + n, never the mean (A3 layer 3).
-- Cells under min_cell_n sales are SUPPRESSED here (a dbt test asserts none leak).
-- 5-10 sales -> confidence 'faible', 11+ -> 'standard'. n is always displayed next to figures.
-- Typology dimension: ensemble (all dwellings incl. rooms unknown), appartement (all flats),
-- maison, studio, t2, t3, t4, t5_plus. 'inconnue' rows only feed ensemble and appartement.

{% set levels = [
    ('commune', 'code_insee'),
    ('iris', 'code_iris'),
    ('departement', 'code_departement'),
    ('region', 'code_region'),
] %}
{% set periods = [
    ('year', 'cast(annee as varchar)'),
    ('quarter', "cast(annee as varchar) || '-Q' || cast(trimestre as varchar)"),
] %}

with sales as (
    select s.*, d.code_region
    from {{ ref('int_sales_clean') }} s
    left join {{ ref('stg_dim_commune') }} d using (code_insee)
),

expanded as (
    select s.*, t.typologie_pub
    from sales s,
    unnest(list_filter([
        'ensemble',
        case when s.type_local = 'Appartement' then 'appartement' end,
        case when s.typologie <> 'inconnue' then s.typologie end
    ], x -> x is not null)) as t(typologie_pub)
),

unioned as (
    {% for level, code_col in levels %}
    {% for period_type, period_expr in periods %}
    select
        '{{ level }}'                        as level,
        {{ code_col }}                       as code,
        '{{ period_type }}'                  as period_type,
        {{ period_expr }}                    as periode,
        typologie_pub                        as typologie,
        count(*)                             as n_ventes,
        round(median(prix_m2))               as median_prix_m2,
        round(quantile_cont(prix_m2, 0.25))  as p25_prix_m2,
        round(quantile_cont(prix_m2, 0.75))  as p75_prix_m2,
        round(median(valeur_fonciere))       as median_prix,
        round(median(surface_reelle_bati))   as median_surface
    from expanded
    where {{ code_col }} is not null
    group by 1, 2, 3, 4, 5
    {% if not loop.last %}union all{% endif %}
    {% endfor %}
    {% if not loop.last %}union all{% endif %}
    {% endfor %}
)

select
    *,
    case
        when n_ventes <= {{ var('low_confidence_max') }} then 'faible'
        else 'standard'
    end as confidence
from unioned
where n_ventes >= {{ var('min_cell_n') }}
