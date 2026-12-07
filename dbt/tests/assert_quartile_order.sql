-- P25 <= median <= P75, always.
select *
from {{ ref('mart_prices') }}
where p25_prix_m2 > median_prix_m2 or median_prix_m2 > p75_prix_m2
