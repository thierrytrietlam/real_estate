# French Real Estate Data Platform

Tracks French housing prices from real notarized sales (DVF), compares them with market
asking prices (Phase 3, licensed feed only), reconstructs history to 2000 with flagged
estimates, and serves an interactive map. Built from the audited plan in
`real_estate/knowledge/french-realestate-platform-final-plan.md` (v2.0, 2026-08-06).

Study project. Aggregates only. Phase 1 runs at 0 euro/month.

## Quickstart (default build: all of Île-de-France, rolling DVF window 2021-2025)

```bash
cd c:/Users/lammi/endeavor/real_estate/french-realestate

# One virtualenv serves every Python project in the workspace:
# c:/Users/lammi/endeavor/.venv, CPython 3.13.14 (merged 2026-08-31).
# PYTHONPATH=. because that venv deliberately carries no project source on
# sys.path -- see ../../.venv/_migration_20260831/MIGRATION.md.
PY=../../.venv/Scripts/python.exe

PYTHONPATH=. $PY -m pipeline.cli all --with-p1   # ingest -> spatial -> dbt -> gates -> export
PYTHONPATH=. $PY -m pipeline.cli commute         # door-to-door times to each configured workplace
cd web && npm install && npm run dev             # map on http://localhost:3000
```

This project used to run on its own uv-managed Python 3.12 environment. It was
moved to 3.13 and folded into the shared venv on 2026-08-31: 76 of its 97
distributions were already installed there, and the remaining 20 (geopandas,
pyogrio, pyproj, shapely, py7zr and their dependencies) all ship cp313 wheels.
`requires-python` was raised from `">=3.12,<3.13"` to `">=3.12"` and
`.python-version` from `3.12` to `3.13`. The test suite passes on 3.13, and
dbt-core 1.12.0 with dbt-duckdb runs there.

`uv.lock` is kept as the historical 3.12 resolution. It is **not** in use: `uv`
is not installed on this machine, and `uv sync` would build a second local
`.venv` and undo the consolidation. Install into the shared venv instead:

```bash
../../.venv/Scripts/python.exe -m pip install -c <(../../.venv/Scripts/python.exe -m pip freeze) <package>
```

The default scope is the eight Île-de-France departments (`config/sources.yml`), the area the
transit lines cover; `--departments 78 75` narrows it and `--full` is the CI France mode.
P1 currently fails on this scope by 0.13 point (new-build VEFA sales, see METHODOLOGY.md), so
`all --with-p1` stops before the export: `pipeline.cli export` publishes locally once you have
read why.
Everything rebuilds from scratch on each release: DVF ids are not stable across releases,
so there are no upserts anywhere (audit finding O1).

## Architecture

```
ingestion/   one adapter per source: extract -> validate (pydantic) -> load parquet
spatial/     COG 2026 harmonization + IRIS 2025 point-in-polygon -> fact_sale
transit/     GTFS -> connections -> backward Connection Scan -> commute minutes per commune;
             lines.py: IDFM shapes -> one line layer per mode for the map
dbt/         staging -> intermediate (A2 single-dwelling rule, A3 outlier layers,
             A4 typology) -> marts (median/P25/P75/n, A5 suppression) + data tests
backtest/    CI gates: P0 volume regression, P1 vs Statistiques DVF, P2 published anchors,
             P3 backcast holdout
export/      marts -> parquet + JSON tree + GeoJSON/PMTiles for the static site
web/         Next.js static export + MapLibre GL (+ PMTiles in full builds) + ECharts
pipeline/    orchestrator (atomic _next -> swap, finding B4)
meta/        source_state, release + volume baselines, permissions
```

## Commute layer

Answers "how far out can I live if I go to the office N days a week" from real timetables,
not distances: one backward Connection Scan from the workplace yields the door-to-door time
for every commune at once. Workplaces are configured in `config/commute.json`. The map can
colour by commute instead of price and filter out everything beyond a time budget.
See METHODOLOGY.md for the access modes and the honest limits.

The conformed spine joins every source on 4 keys only: `code_insee` (COG 2026),
`code_iris` (Contours IRIS 2025), `periode`, `typologie` (plan section 2.1).

## Private deployment: https://thierrylam.fr/real_estate

One Cloudflare Worker, `real-estate` (`web/wrangler.toml`): HTTP Basic auth
(`web/deploy/worker.mjs`, `auth.mjs`) in front of the static export, built with
`BASE_PATH=/real_estate`, on the route `thierrylam.fr/real_estate*`. No workers.dev address,
no preview URLs, `noindex` on every response, and every request (data files included) goes
through the login first (`run_worker_first`).

* **The login is never in the repo.** It lives in the GitHub repository secrets `AUTH_USER`
  and `AUTH_PASSWORD`; `.github/workflows/deploy-site.yml` copies them into the Worker's
  secrets on each deploy, masked in the logs. Without them the Worker answers 503 to everything.
* **Deploy** = push to `main` touching `web/`: the workflow tests the login gate, builds, and
  runs `wrangler deploy` with the repository secret `CLOUDFLARE_API_TOKEN` (Cloudflare token
  template "Edit Cloudflare Workers", this account, zone thierrylam.fr).
* **Data**: `web/public/data` is committed, because the workflow builds from it. Refresh =
  `pipeline.cli export` locally, commit, push.
* **Local test of the gate**: a throwaway login in `web/.dev.vars` (git-ignored), then
  `npm run build` with `BASE_PATH=/real_estate` and `npx wrangler@4 dev`. Never the real login.

## What is deliberately NOT here

* No portal scraping (SeLoger, Leboncoin...): protected databases (Cass. 2022-10-05,
  n 21-16.307) and DataDome. Asking prices arrive only through a licensed aggregator API
  (Phase 3, `ingestion/asking.py`).
* No ville-ideale scraper: the site forbids crawling (robots.txt). The module is permission
  gated (`ingestion/villeideale.py`), and the default quality-of-life layer is rebuilt from
  open data instead (`ingestion/quality_of_life.py`, plan section 10 Option B).
* No individual transaction pages: the site publishes aggregates only, with cells under
  5 sales suppressed (finding A5). See COMPLIANCE.md.

## Data notes

* Live upstream change (2026-08): geo-dvf publishes a ROLLING 5-YEAR window (2021-2025).
  Each release is snapshotted to R2 so the archive outgrows the window over time; deeper
  history arrives via the Phase 2 index backcast, flagged estimated.
* Scope: "ancien" (nature_mutation = 'Vente', VEFA excluded, finding A1).
* Departments 57, 67, 68 and Mayotte are absent from DVF (Livre foncier). Whichever of them
  the build ships contours for render as explained gray zones, never as zeros (finding A8);
  the others are dropped from the legend. On the reference build only 67 is drawn.
* Backcast 2000-2013 (Phase 2) is estimated by chaining the finest Notaires-INSEE index
  and always rendered dashed with `is_estimated = true` (finding A6).
* Medians only, never means; P25/P75 published; n displayed next to every figure.

## Phases

| Phase | Content | Status |
|---|---|---|
| 1 | DVF, geography, IRIS quartiers, dbt marts, gates P0/P1/P2, static map | built; P1 fails by 0.13 pt on the Île-de-France scope (VEFA, METHODOLOGY.md) |
| 2 | Indices back to 1992, backcast to 2000, ANIL rents, gate P3 | built and green (31 idbanks pinned) |
| 2b | Quality of life from open data (BPE, SSMSI) | URLs verified and pinned, loader still to write |
| 3 | Licensed asking feed, spread, screener, FastAPI + Postgres | adapter interface ready, needs subscription |
| + | Commute times to a workplace (GTFS Connection Scan) | built, 3 workplaces computed |
| + | Map levels région, département, commune, quartier (IRIS); transit lines by mode, each line switchable | built |
| + | Light vector basemap (OpenFreeMap): rivers, lakes, parks over the prices, city and street names on top; 996 rail, metro and tram stations with their lines | built |

Measured on the reference build (2026-12-07, the eight Île-de-France departments, 2021-2025):
2,433,220 DVF rows, 665,887 clean sales, 296,636 published cells (223,170 IRIS quartier,
71,666 commune, 1,600 département, 200 région). The map draws 5,265 IRIS, 1,285 communes and
arrondissements, 8 départements and the région, plus 7 transit modes (métro 16 lines, RER 5,
Transilien 9, TER 5 regional groups, tramway 15, bus 1,953, VAL/câble/funiculaire 4).
Gates: P0 and P2 pass, P3 backcast error 3.29% (large communes) / 7.48% (small) / 2.25%
(departments); P1 FAILS: median difference 0.48% vs the official statistics, but 15.1% of
large-commune cells differ by more than 3% (gate 15%), a scope difference measured in
METHODOLOGY.md.

See METHODOLOGY.md for the statistical rules and achieved backtest errors, COMPLIANCE.md
for the legal posture, and .github/workflows/ for the standing automation.
