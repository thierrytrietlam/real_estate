# Methodology

The statistical contract of the platform. The interactive version (with live gate results)
is on the site's `/methodologie` page. Findings referenced (A1..A8, O1..O3, B1..B7) come
from the audited plan v2.0.

## Scope (A1)

"Ancien" by default: `nature_mutation = 'Vente'` only. VEFA and new builds are excluded
(20% VAT distorts medians). An optional "neuf" mart can be added later as a separate mart.

## Source window

Live finding (2026-08): the geolocated DVF publication moved to a **rolling 5-year window**
(currently 2021-2025); the plan's 2014+ window no longer exists upstream. Consequences:

* every release is snapshotted to R2 with checksums (finding B4), so from now on the
  archive outgrows the window at each release;
* the backcast base year is computed as the earliest measured year, never hardcoded;
* deeper history (2000+) arrives via Phase 2 index chaining, flagged estimated (A6).

## One dwelling per mutation (A2)

Group rows by `id_mutation` (grouping only: the id is not stable across releases, O1;
refresh is always a full reload). Keep mutations with exactly one Maison or Appartement.
Dependances allowed, never in the surface divisor. Drop multi-dwelling mutations (block
sales), multi-commune mutations, and mutations carrying a commercial local. Maison prices
include attached land rows, inherent to DVF.

## Outliers, three layers (A3)

1. Sanity bounds: price >= 10,000; surface 9-600 m2; price/m2 in [100, 100,000] (the cap
   matches official Statistiques DVF practice).
2. P1-P99 trim within (departement, annee, type_local), applied only to groups with at
   least 50 sales so interpolation cannot eat small groups.
3. Median + P25 + P75 published, never the mean.

## Typologies (A4) and confidence (A5)

1 piece = studio, 2 = t2, 3 = t3, 4 = t4, 5+ = t5_plus; 0/null = inconnue, kept in
`ensemble` and `appartement` only. `maison` is its own category. Cells under 5 sales are
suppressed (hard dbt test); 5-10 flagged "faible"; 11+ "standard". n is always displayed.

## Geography spine (O3, B7)

4 conformed keys: `code_insee`, `code_iris`, `periode`, `typologie`.

* **COG**: the INSEE table de passage annuelle 2026 maps 36,759 historical commune codes onto
  the pinned millésime. Sheet `COM`, header on row 6, columns `CODGEO_2003`..`CODGEO_2026`.
  When the file is unavailable the mapper degrades to identity and says so in `source_state`,
  so a fallback can never be mistaken for a real harmonization.
* **IRIS**: CONTOURS-IRIS 3-0 (2025-01-01), 48,512 polygons, EPSG:2154, layer `contours_iris`,
  code column `code_iris`. IGN ships it as a 7-Zip archive, unpacked at ingestion. In the
  Île-de-France build **99.97% of clean sales received an IRIS** (222 of 665,887 still carry
  no coordinates after the residual geocoding below), producing 223,170 quartier cells.
* **Residual geocoding**: about 2% of DVF rows arrive without cadastre coordinates (46,690 of
  2,433,220 in the Île-de-France build, 8,405 distinct addresses). They go through the
  Géoplateforme batch geocoder, accepted at score >= 0.65 and housenumber/street precision;
  7,547 addresses were accepted and 6,530 rows still lack coordinates afterwards. Results are
  cached by address hash, so reruns cost the API nothing. The address key is built by one
  shared helper on both sides of that cache: if the two sides ever disagreed the cache would
  silently never match.

Paris/Lyon/Marseille are handled at arrondissement level (DVF codes 751xx, 693xx, 132xx),
and the map replaces the city polygon by arrondissement polygons.

Departments 57, 67, 68 and Mayotte (Livre foncier) are absent from DVF. Those of them the
build actually has contours for render as explained gray zones rather than zeros (A8); the
exporter drops the rest from the legend, so it never promises geometry it did not ship. On
the reference build that leaves 67 alone.
Verified live: every 2021-2025 DVF file for department 67 returns 404, which is the gap
itself, and the pipeline degrades gracefully rather than publishing zeros.

## Backcast (A6, Phase 2)

Commune medians chain backward on the finest available Notaires-INSEE index
(departement > region/agglo > province > national), storing `index_used`, `is_estimated`,
and a confidence rank. Estimates render dashed and are never presented as observed sales.
31 idbanks from the BDM series family 105071770 (dataflow `IPLA-IPLNA-2015`) are pinned,
série brute, base 100 = 2015, quarterly, reaching back to 1992-Q1 for Paris and the inner
ring and 1996-Q1 elsewhere.

**Coverage limit, verified against the API**: department-level indices exist for
Île-de-France only (75, 77, 78, 91, 92, 93, 94, 95). Everywhere else the finest available
level is a region, one of three agglomerations, or the province aggregate, so a commune in
say Ain is backcast on a province-wide curve. Paris publishes appartements only, with no
maisons and no ensemble series. Estimates carry the series actually used so this is visible
rather than implied.

Known limits: hedonic quality-constant indices versus our raw medians (composition bias);
the newest quarter is provisional (`OBS_STATUS=P`) and is revised at each publication;
2020-Q2 points are flagged low-reliability at the source. The plan mentioned a series break
at Q3 2022 — the API carries no break annotation or status flag there, and 2022-Q3 is simply
the cycle peak, so that claim is not repeated here.

## Asking prices and spread (A7, Phase 3)

Only true listing feeds from a licensed aggregator. Spread compares listings of period P
with sales of period P once DVF publishes it; until then the latest sales quarter is used
and the row is flagged `provisoire`. Portal estimate pages are excluded from the metric.

## Backtest gates (achieved values, build of 2026-12-07, the eight Île-de-France departments, 2021-2025)

The manifest records `departments_built` 75, 77, 78, 91, 92, 93, 94, 95. Department 67 (Livre
foncier, no DVF file) still ships as a grey zone from an earlier download, 514 of the 1,799
commune outlines, outside the fitted view.

| Gate | Definition | Result |
|---|---|---|
| P0 | Volume regression: warehouse non-empty, and no headline count down more than 10% versus the accepted baseline at equal scope | PASS (scope widened from 78 to Île-de-France, baseline re-accepted at that scope) |
| P1 | vs official Statistiques DVF whole-period commune medians (appartement + maison, n >= 30 both sides). Gate: median abs diff <= 3% AND offender share <= 15% among communes >= 100 sales | **FAIL**: 1,463 cells, median diff 0.48%, avg 1.48%, offenders >= 100 sales 133/879 (15.1%). Cause measured below: VEFA scope |
| P2 | Published anchors | PASS: Versailles appartements 2025 median 6,329 vs 6,138 (3.1%, tolerance 4% documented below); Paris dept appartements 2025 median 9,712 vs Notaires ~9,575 standardized (1.4%, directional); Versailles volume 818 in [500, 1400] |
| P3 | Backcast holdout: chain the latest measured year back to the earliest, MdAPE by band | PASS: communes >= 50 sales/yr **3.29%** (gate 8%), smaller communes **7.48%** (gate 15%), departments **2.25%** (gate 5%) |

### P1 on the Île-de-France scope: new-build sales (VEFA)

The official apartment medians include VEFA sales; ours exclude them by design (A1, the 20% VAT
distortion). On 75 + 78 that costs little, because Paris sells almost no VEFA. In the outer
departments it is roughly 9 to 18% of one-apartment sales, priced 5 to 45% above resale
(Seine-Saint-Denis 16% at +18%, Seine-et-Marne 18% at +30%), so our apartment medians sit
below the official ones: 128 of the 133 offenders are below, houses are not affected.
Measured by replaying P1 outside dbt with the same A2 and A3 rules: the replay on our scope
reproduces the gate exactly (1,463 cells, 0.48%, 133 of 879); the same replay with VEFA
included gives **21 of 896 (2.3%)** offenders and a 0.31% median difference. The cleaning
layer passes; the comparison is not like for like. Changing the gate (compare a VEFA-inclusive
population, or exclude VEFA-heavy communes) is the owner's decision and is not made here.

P0 exists because every other gate is a "no rows returned means pass" query: without it a build
that produces nothing at all sails through the whole suite and publishes an empty site.

### Documented filter differences (P1/P2)

Our single-dwelling rule is stricter than the official Statistiques DVF aggregation (which
keeps multi-apartment mutations, dividing by summed surfaces). Decomposition on Versailles
2025 apartments, December 2025 millesime: row-level naive 6,573; Etalab-style mutation
aggregation 6,369 (884 mutations); our rule 6,393 sanity-only and 6,328 after trim (n=816).
The 6,138 anchor was captured on the older April 2026 release (~1,164 counted mutations).
The >3% P1 tail concentrates in small communes where the method difference dominates.

## Map layers

Four levels share one price scale per view: région, département, commune (arrondissements for
Paris) and quartier (IRIS). IRIS outlines come from CONTOURS-IRIS, simplified at 4 m; the
département and région outlines are dissolved from the same IRIS polygons, so the levels nest
exactly. Colour classes are quantiles of the level on screen.

Transit lines come from the IDFM GTFS `shapes.txt`, the only loaded feed that has shapes: métro,
RER, Transilien, the TER lines that run in the region, tramway, bus, VAL, câble, funiculaire.
A route keeps a shape only when more than 10% of it lies over 40 m from the shapes already
kept, longest first: the return direction and partial runs fall away, branches stay. Shapes
are simplified at 8 m (rail) and 15 m (bus). Outside Île-de-France no feed carries shapes, so
the map has no lines there.

Stations: one point per IDFM parent station served by anything but bus (996: métro 321,
RER 242, Transilien 236, tramway 275, TER 57, VAL/câble 15; a station counts in each mode it
serves). The point is the mean of the platforms those routes call at, not the parent's own
coordinate: a parent can also hold bus stops, which would pull it off the station. So
Châtelet (métro) and Châtelet - Les Halles (RER) stay two points 350 m apart, as on the
ground.

Basemap: OpenFreeMap's Positron style (OpenStreetMap data, OpenMapTiles schema), loaded by the
visitor's browser. Its land, roads and buildings sit under the prices; its water and the
green spaces (OpenMapTiles landcover: woods, parks, gardens) are drawn over them, so rivers,
lakes and parks show where they are; city, district and street names stay on top, and station
names yield to city names. If the basemap host does not answer, the map falls back to prices,
lines and stations without text.

## Commute layer (door-to-door time to a workplace)

The question is "how far out can I live if I go to the office N days a week", so the metric is
door-to-door duration for a weekday arrival before 09:00, not distance and not a straight line.

Method. Timetables come from GTFS feeds published on transport.data.gouv.fr (SNCF national
rail for the long-distance legs, Île-de-France Mobilités for the last mile). The separate
SNCF Transilien feed is deliberately not loaded: all 48,441 of its trips already exist inside
the IDFM feed under identical ids, so loading it would double every Transilien connection.
Every feed reduces to elementary connections `(from_stop, to_stop, departure, arrival, trip)`.
A single **backward Connection Scan** from the workplace computes, for every stop in the
country at once, the latest moment you can be standing at that stop and still arrive on time.
One pass answers all origins; a per-origin search would be ~35,000 searches.

* Arrival deadline is the office door: stops near the workplace enter the scan with the
  walking time from that stop to the door already deducted.
* Transfers need 3 minutes on foot at the same stop; staying seated on the same vehicle needs
  none. Operators are stitched together by footpaths between stops within 450 m, which is what
  links an SNCF platform to the IDFM platform of the same station. 450 m and not 350: measured
  over the two feeds loaded, a 350 m radius would sever 1,014 of the 4,491 cross-operator
  links. Even 450 m is not generous: the SNCF platform at Paris Est sits 452.8 m from the RER E
  station Magenta, so that particular interchange is outside the radius at either setting.
* Access from a commune centroid uses three modes, whichever gives the best total: walking
  (<= 1.6 km), cycling (<= 5 km, +3 min), or driving to a station (<= 30 km at 32 km/h,
  +10 min for parking). 32 km/h is a door-to-platform average at morning peak, not free-flow:
  a faster figure lets the model drive deep into the suburbs in minutes and undercut the
  train, which is not what 8 a.m. looks like. Driving matters: without it every rural commune
  reads "unreachable", which answers the wrong question for someone choosing where to buy.
* Published value = access + waiting + in-vehicle, in minutes, with the access mode and the
  station that produced it.

Honest limits. It is a scheduled-timetable answer: no real-time disruption, no crowding, no
fare. Walking transfers are single-hop, not chained. The reference day is a normal Tuesday at
least three weeks out, chosen automatically as one covered by every feed, so school holidays
and engineering works do not distort it. Coverage outside Île-de-France is only as good as the
regional feeds loaded; a commune with no feed reads "non desservi", which means "not in this
build's timetables", not "no transport".

## Reproducibility (B4)

Every job rebuilds into a `_next` warehouse, dbt tests run, then an atomic swap. Raw
snapshots carry sha256 sidecars. Pinned URLs and millesimes live in `config/sources.yml`
only. `meta.source_state` drives the freshness badges and the graceful degradation of any
single failed source.
