# Compliance posture

Study project. This file records the legal and ethical decisions baked into the code, so
they survive refactors. Nothing here is legal advice; it is the project's own discipline,
aligned with CNIL guidance and French case law as summarized in the audited plan.

## 1. Personal data and re-identification (CNIL / RGPD)

* The platform publishes **aggregates only**: median, P25, P75, n per geography, period,
  typology. There are no individual transaction pages, no address-level display, no way to
  browse single sales. This follows the Licence Ouverte re-use conditions on DVF regarding
  re-identification and search-engine indexing of individuals.
* **Suppression rule** (dbt test `assert_no_suppressed_cells`): any cell with fewer than
  5 sales is removed before publication. 5 to 10 sales renders with a "confiance faible"
  badge. This is enforced in the warehouse, not in the frontend.
* Raw DVF rows (which contain sale-level data, already open data) stay in the private data
  lake and R2 bucket, never on the site.
* No user accounts, no tracking, no analytics on the site.

## 2. Portals and asking prices

* French case law protects portal databases (Cour de cassation, 2022-10-05, n 21-16.307,
  Leboncoin vs Entreparticuliers). SeLoger and Leboncoin also run DataDome anti-bot.
* Decision: **never scrape portals**. `ingestion/asking.py` only implements a licensed
  aggregator client (Stream Estate, Melo, ...) behind an adapter interface, plus a
  NullSource. There is no scraping code in this repository, and none of the excluded
  techniques (proxy rotation, fingerprint evasion, CAPTCHA solving, UA spoofing) exists
  anywhere in it.
* MeilleursAgents / SeLoger price pages are modeled estimates and are not ingested at all.

## 3. ville-ideale.fr

* **Step zero of the plan, done (2026-08-10).** We read the actual policy file rather than
  relying on a tool's blanket refusal. `https://www.ville-ideale.fr/robots.txt` returns 200
  and is an *allowlist*: thirteen named search-engine agents (Google, Bingbot, Applebot,
  Qwantbot, ia_archiver...) get `Disallow:` (full access), and everything else gets:

  ```
  User-agent: *
  Disallow: /
  ```

  No crawl-delay is declared and no sitemap is listed. So the block is blanket for any agent
  that is not a named search engine, including ours, and there is no "polite rate" carve-out
  to comply with. Note the trap this creates: the only technical way in would be to present
  ourselves as Googlebot, which is precisely the user-agent spoofing to defeat bot detection
  that plan section 10.5 rules out. It is refused here.
* CNIL guidance excludes collecting from sites that oppose scraping; the Weezevent case
  (art. 323-3 Code pénal) and the sui generis database right add real risk. User comments
  carry copyright and personal data.
* Decision: `ingestion/villeideale.py` ships **disabled and permission-gated**. It contains
  the Option A permission-request email template and an `ingest()` that only accepts an
  owner-provided export, aggregates only, never comments, and only when
  `meta/permissions/ville_ideale.yml` records `granted: true` in writing.
* The default quality-of-life layer is **Option B**: rebuilt from open data
  (INSEE BPE, SSMSI, ANCT) in `ingestion/quality_of_life.py`, with published weights.

## 4. Licenses and mandatory citations (rendered in the site footer)

| Source | License | Citation |
|---|---|---|
| DVF geolocated | Licence Ouverte 2.0 | DVF - DGFiP / Etalab |
| geo.api.gouv.fr, Contours IRIS | Licence Ouverte 2.0 | IGN / INSEE |
| Notaires-INSEE indices | INSEE open data | Indices Notaires-INSEE |
| Notarial figures (if ever used) | Free with citation | ADSN BIEN Notaires |
| ANIL Carte des loyers | Licence Ouverte 2.0 | Estimations ANIL a partir des donnees du Groupe SeLoger et de leboncoin |
| GTFS timetables (SNCF, Transilien, IDFM) | ODbL, via transport.data.gouv.fr | Horaires GTFS - SNCF / Ile-de-France Mobilites, via transport.data.gouv.fr |
| Basemap: OpenFreeMap vector tiles, Positron style (OpenStreetMap data, OpenMapTiles schema) | ODbL data, free keyless hosting | OpenFreeMap, (c) OpenMapTiles, (c) OpenStreetMap contributors: rendered by the attribution control and in the footer |
| ville-ideale (only with permission) | Written permission | ville-ideale.fr |

ODbL is share-alike on derived databases: the commute mart is derived from GTFS, so if it is
ever redistributed as data (rather than displayed), it goes out under ODbL with attribution.
The map's line and station files (`transit/*.geojson`) are already served as data files,
derived from the IDFM shapes and stops: they go out under the licence `config/commute.json`
records for that feed (Licence Mobilités), with the attribution the footer renders.
The basemap is fetched by the visitor's browser from tiles.openfreemap.org, so that host sees
the visitor's IP address and the area viewed; nothing else of the visitor leaves the page.

Access: the deployed site (thierrylam.fr/real_estate) is private: HTTP Basic auth at the edge
on every file, `X-Robots-Tag: noindex`, no workers.dev or preview address. The aggregates are
therefore not published to the open web, and the DVF rule against search engine indexing holds
by construction. The login exists only as GitHub and Cloudflare secrets (README, "Private
deployment").

## 5. Polite access rules for everything we do fetch

* One identified User-Agent with a contact hint (`ingestion/common.py`).
* Geoplateforme geocoder throttled at 40 rps (cap is 50), batch endpoint, cached by address
  hash so reruns cost the API nothing (finding B2).
* Raw downloads snapshot to R2 with sha256 sidecars: any past state can be rebuilt without
  re-hitting the sources (finding B4).

## 6. Secrets

* Aggregator keys and R2 credentials live in GitHub Actions secrets / local `.env` only
  (`.env` is gitignored, `.env.example` documents the names). None are required for Phase 1.

## 7. If this ever stops being a study project

Re-review before any commercial use: the ADSN BIEN citation terms, the ANIL citation, the
aggregator contract's redistribution clauses, and a CNIL-register entry if any personal
data processing appears (there is none today).
