-- Commune reference on the pinned COG millesime (geo.api.gouv.fr).

select
    code_insee,
    nom,
    code_departement,
    code_region,
    nom_departement,
    nom_region,
    cast(population as integer) as population,
    cast(lon as double) as lon,
    cast(lat as double) as lat
from {{ stage_parquet('dim_commune') }}
