-- Staging: typed DVF rows, scope "ancien" (finding A1).
-- nature_mutation = 'Vente' excludes VEFA (20% VAT distortion), adjudications, echanges.
-- ALL rows of retained mutations pass through (dwellings, dependances, locaux, terrains):
-- the single-dwelling rule (A2) needs the siblings to classify each mutation.

select
    id_mutation,
    date_mutation,
    cast(annee as integer)                    as annee,
    cast(trimestre as integer)                as trimestre,
    nature_mutation,
    cast(valeur_fonciere as double)           as valeur_fonciere,
    type_local,
    cast(surface_reelle_bati as double)       as surface_reelle_bati,
    cast(nombre_pieces_principales as double) as nombre_pieces_principales,
    cast(id_parcelle as varchar)              as id_parcelle,
    cast(lot1_numero as varchar)              as lot1_numero,
    code_insee,
    cast(code_iris as varchar)                as code_iris,
    code_departement,
    longitude,
    latitude
from {{ stage_parquet('fact_sale') }}
where nature_mutation = 'Vente'
  and annee is not null
