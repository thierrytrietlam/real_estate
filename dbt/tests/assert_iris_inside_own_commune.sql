-- An IRIS is a strict partition of ONE commune: 0 of the 48,512 pinned polygons have
-- substr(code_iris,1,5) <> code_insee. The point-in-polygon join was geometry-only and
-- published 44 sales under a neighbouring commune's quartier, which contaminated all 14
-- published cells of IRIS 785510101 (a Saint-Germain-en-Laye quartier that was 55% Poissy,
-- medians swinging 3,065 to 8,690 while both source communes were flat).
-- spatial/iris_join.py reassigns them now; this is the guard that they stay reassigned.
-- It has to live here because the join runs before dbt and nothing downstream re-reads it.
-- A failure here means data/stage/fact_sale predates the fix: re-run `pipeline.cli spatial`.

select
    code_insee,
    code_iris,
    count(*) as n_sales
from {{ ref('int_sales_clean') }}
where code_iris is not null
  and substr(code_iris, 1, 5) <> code_insee
group by 1, 2
