-- Finding A5 is a hard publication rule. Recomputed independently from the cleaned sales so
-- the test cannot be satisfied by the same WHERE clause the mart already applies:
-- every commune-year-typologie group must be published if and only if it has >= min_cell_n
-- sales, and the published n must equal the recomputed n.

with recomputed as (
    select
        code_insee as code,
        cast(annee as varchar) as periode,
        case when type_local = 'Appartement' then 'appartement' else 'maison' end as typologie,
        count(*) as n_expected
    from {{ ref('int_sales_clean') }}
    where code_insee is not null
    group by 1, 2, 3
),

published as (
    select code, periode, typologie, n_ventes
    from {{ ref('mart_prices') }}
    where level = 'commune' and period_type = 'year' and typologie in ('appartement', 'maison')
)

-- a group that should be published but is missing, published but should be suppressed,
-- or published with a different count
select
    coalesce(r.code, p.code)           as code,
    coalesce(r.periode, p.periode)     as periode,
    coalesce(r.typologie, p.typologie) as typologie,
    r.n_expected,
    p.n_ventes
from recomputed r
full outer join published p
  on r.code = p.code and r.periode = p.periode and r.typologie = p.typologie
where (r.n_expected >= {{ var('min_cell_n') }} and p.n_ventes is null)
   or (p.n_ventes is not null and coalesce(r.n_expected, 0) < {{ var('min_cell_n') }})
   or (p.n_ventes is not null and r.n_expected is not null and p.n_ventes <> r.n_expected)
