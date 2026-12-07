import type { CellMap, CommuteMap, Manifest, SeriesDoc, SourceState, TransitIndex } from "./types";

const BASE = process.env.NEXT_PUBLIC_BASE_PATH ?? "";
const cache = new Map<string, Promise<unknown>>();

/** 404 = the file legitimately does not exist (all cells suppressed). Anything else is an
 *  error and must not be cached, otherwise one flaky fetch permanently mislabels a commune
 *  as "no publishable data". */
export class DataFetchError extends Error {}

async function getJSON<T>(path: string): Promise<T | null> {
  if (!cache.has(path)) {
    const p = fetch(`${BASE}/data/${path}`).then(async (r) => {
      if (r.ok) return r.json();
      if (r.status === 404) return null;
      throw new DataFetchError(`${path}: HTTP ${r.status}`);
    });
    p.catch(() => cache.delete(path)); // let the next call retry
    cache.set(path, p);
  }
  return cache.get(path) as Promise<T | null>;
}

export const getManifest = () => getJSON<Manifest>("manifest.json");

export const getChoropleth = (level: string, periodType: string, periode: string, typologie: string) =>
  getJSON<CellMap>(`choropleth/${level}/${periodType}/${periode}/${typologie}.json`);

export const getSeries = (level: string, code: string) =>
  getJSON<SeriesDoc>(`series/${level}/${code}.json`);

export const getCommute = (destination: string) => getJSON<CommuteMap>(`commute/${destination}.json`);

export const getSourceState = () => getJSON<SourceState>("meta/source_state.json");

export const getBacktest = (gate: string) => getJSON<Record<string, unknown>>(`meta/backtest_${gate}.json`);

export const getTransitIndex = (path: string) => getJSON<TransitIndex>(path);

/** URL of a file of the published tree, for the map's own fetches (contours, lines). */
export const dataUrl = (path: string) => `${BASE}/data/${path}`;
export const tilesUrl = () => `${BASE}/tiles/communes.pmtiles`;
