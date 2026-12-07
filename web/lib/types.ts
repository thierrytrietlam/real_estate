export interface CommuteDestination {
  key: string;
  label: string;
  arrival_time: string;
  communes: number;
  max_minutes: number;
}

export type Level = "region" | "departement" | "commune" | "iris";

/** coarse to fine, the order of the level switch */
export const LEVEL_ORDER: Level[] = ["region", "departement", "commune", "iris"];

export interface TransitLine {
  ids: string[];
  ligne: string;
  nom: string;
  couleur: string;
}

export interface TransitMode {
  key: string;
  label: string;
  routes: number;
  lines: TransitLine[];
}

export interface TransitIndex {
  source: string;
  modes: TransitMode[];
  /** stations.geojson: one point per rail, metro or tram station */
  stations?: string;
}

export interface Manifest {
  mode: "geojson" | "pmtiles";
  levels: string[];
  /** level -> contour file; absent in exports older than the level switch */
  geo?: Partial<Record<Level, string>>;
  transit?: string | null;
  typologies: string[];
  periods: { year?: string[]; quarter?: string[] };
  departments_built: string[];
  non_covered: { departments: string[]; reason: string };
  commute_destinations?: CommuteDestination[];
  citations: string[];
}

/** code -> [minutes, access_mode, stop_name] */
export type CommuteMap = Record<string, [number, string, string]>;

/** code -> [median_eur_m2, n_ventes, lowConfidence(0|1)] */
export type CellMap = Record<string, [number, number, number]>;

/** [periode, median, p25, p75, n, confidence] */
export type SeriesPoint = [string, number, number, number, number, string];
/** [periode, median, index_used] */
export type EstimatedPoint = [string, number, string];

export interface SeriesBundle {
  year: SeriesPoint[];
  quarter: SeriesPoint[];
  estimated?: EstimatedPoint[];
}

export interface SeriesDoc {
  level: string;
  code: string;
  nom?: string;
  dep?: string;
  region?: string;
  nom_dep?: string;
  nom_region?: string;
  /** IRIS docs: the commune the quartier belongs to */
  commune?: string;
  nom_commune?: string;
  series: Record<string, SeriesBundle>;
  loyers_m2?: Record<string, number>;
}

export interface SourceStateEntry {
  status?: string;
  rows?: number;
  period_start?: string;
  period_end?: string;
  last_update_utc?: string;
  citation?: string;
  license?: string;
  [k: string]: unknown;
}

export type SourceState = Record<string, SourceStateEntry>;

export const TYPOLOGY_LABELS: Record<string, string> = {
  ensemble: "Ensemble",
  appartement: "Appartements",
  maison: "Maisons",
  studio: "Studios",
  t2: "T2",
  t3: "T3",
  t4: "T4",
  t5_plus: "T5 et plus",
};

export const LEVEL_LABELS: Record<Level, string> = {
  commune: "Commune",
  iris: "Quartier (IRIS)",
  departement: "Département",
  region: "Région",
};

/** level -> the level its panel compares against */
export const PARENT_LEVEL: Partial<Record<Level, Level>> = {
  iris: "commune",
  commune: "departement",
  departement: "region",
};

export const TYPOLOGY_ORDER = ["ensemble", "appartement", "maison", "studio", "t2", "t3", "t4", "t5_plus"];
