-- Sanity: published medians stay inside the layer-1 bounds of finding A3.
select *
from {{ ref('mart_prices') }}
where median_prix_m2 < 100 or median_prix_m2 > 100000
