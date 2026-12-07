-- Finding A3, three layers:
--   1. sanity bounds only: price >= 10,000 euro, surface 9-600 m2, prix/m2 100-100,000
--      (the 100,000 cap matches the official Statistiques DVF practice);
--   2. statistical trim P1-P99 within (departement, annee, type_local), applied only to
--      groups of at least trim_min_group sales so tiny groups are not eaten by interpolation;
--   3. medians only downstream, never means (mart layer).
-- Finding A4: typology map; 0 or null rooms -> 'inconnue' (kept in ensemble, excluded from T splits).

with sane as (
    select *
    from {{ ref('int_mutations_single_dwelling') }}
    where valeur_fonciere >= 10000
      and surface_reelle_bati between 9 and 600
      and prix_m2 between 100 and 100000
),

bounds as (
    select
        code_departement,
        annee,
        type_local,
        count(*)                        as n_group,
        quantile_cont(prix_m2, 0.01)    as p01,
        quantile_cont(prix_m2, 0.99)    as p99
    from sane
    group by 1, 2, 3
),

trimmed as (
    select s.*
    from sane s
    join bounds b
      on s.code_departement = b.code_departement
     and s.annee = b.annee
     and s.type_local = b.type_local
    where b.n_group < {{ var('trim_min_group') }}
       or (s.prix_m2 >= b.p01 and s.prix_m2 <= b.p99)
)

select
    *,
    case
        when type_local = 'Maison' then 'maison'
        when nombre_pieces_principales = 1 then 'studio'
        when nombre_pieces_principales = 2 then 't2'
        when nombre_pieces_principales = 3 then 't3'
        when nombre_pieces_principales = 4 then 't4'
        when nombre_pieces_principales >= 5 then 't5_plus'
        else 'inconnue'
    end as typologie
from trimmed
