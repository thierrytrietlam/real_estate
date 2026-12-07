-- Finding A2: one price per mutation, only when the price is attributable to ONE dwelling.
-- Group by id_mutation (grouping only: the id is not stable across releases, finding O1).
-- Keep mutations with exactly one Maison or Appartement local.
-- Attached Dependance rows are allowed but never add to the surface divisor.
-- Drop mutations spanning several communes and block sales (several dwellings).
-- A2 counts DWELLINGS, not rows. DVF's grain is (mutation, parcelle, local, nature de
-- culture), so one house whose garden is registered under 'sols' and 'terrains d'agrement'
-- is emitted twice with identical local attributes. Counting rows called that a block sale
-- and discarded it: 6,110 Vente mutations, 5,951 of them differing only by nature de culture
-- and 5,988 of them Yvelines houses, which is why the rule bit harder on houses (-18.6% vs
-- DGFiP) than on flats (-12.0%) in 78 alone -- an inversion no block-sale rule can produce.
-- Drop mutations that also carry a commercial local (price not attributable to housing).
-- Terrain-only sibling rows (gardens of a maison) are allowed: the land is part of the price,
-- which is inherent to DVF maison pricing and documented on the methodology page.

with rows_in as (
    select * from {{ ref('stg_sales') }}
),

grouped as (
    select
        id_mutation,
        max(annee)                                    as annee,
        max(trimestre)                                as trimestre,
        max(date_mutation)                            as date_mutation,
        count(distinct (
            id_parcelle, type_local, surface_reelle_bati, nombre_pieces_principales, lot1_numero
        )) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as n_dwellings,
        count(distinct code_insee)                    as n_communes,
        count(*) filter (
            where type_local is not null
              and type_local not in ('Maison', 'Appartement', 'Dépendance')
        )                                             as n_other_locals,
        max(valeur_fonciere)                          as valeur_fonciere,
        -- attributes of the single dwelling row
        max(type_local) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as type_local,
        max(surface_reelle_bati) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as surface_reelle_bati,
        max(nombre_pieces_principales) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as nombre_pieces_principales,
        max(code_insee) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as code_insee,
        max(code_iris) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as code_iris,
        max(code_departement) filter (
            where type_local in ('Maison', 'Appartement')
        )                                             as code_departement
    from rows_in
    group by id_mutation
)

select
    id_mutation,
    annee,
    trimestre,
    date_mutation,
    valeur_fonciere,
    type_local,
    surface_reelle_bati,
    nombre_pieces_principales,
    code_insee,
    code_iris,
    code_departement,
    valeur_fonciere / surface_reelle_bati as prix_m2
from grouped
where n_dwellings = 1
  and n_communes = 1
  and n_other_locals = 0
  and valeur_fonciere is not null and valeur_fonciere > 0
  and surface_reelle_bati is not null and surface_reelle_bati > 0
