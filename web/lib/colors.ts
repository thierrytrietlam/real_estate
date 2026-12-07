/**
 * Sequential single-hue ramp (blue, light -> dark), 7 classes, from the validated
 * reference palette. Choropleth = magnitude, so sequential is the only correct job here.
 */
export const SEQ_RAMP = [
  "#cde2fb", // 100
  "#9ec5f4", // 200
  "#6da7ec", // 300
  "#3987e5", // 400
  "#256abf", // 500
  "#184f95", // 600
  "#0d366b", // 700
];

/**
 * Second sequential context (commute minutes) takes the next categorical hue, orange,
 * as its own one-hue ramp: two sequential scales on one map must not share a hue.
 * Light -> dark = quick -> slow.
 */
export const COMMUTE_RAMP = [
  "#fde3d6",
  "#fac5ab",
  "#f5a380",
  "#eb6834",
  "#c74e20",
  "#9c3b17",
  "#6d280f",
];

/** Fixed, human-meaningful commute bands in minutes (not quantiles: 45 min means 45 min). */
export const COMMUTE_BREAKS = [20, 30, 45, 60, 90, 120];

export const OUT_OF_RANGE = "#eceae4"; // beyond the chosen commute budget
export const NOT_SERVED = "#e3e0d6"; // no timetable path at all

export const NO_DATA = "#f0efec"; // neutral: cell suppressed (n<5) or no sales
export const NON_COVERED = "#c3c2b7"; // Livre foncier zones, explained in the legend
export const SERIES_1 = "#2a78d6"; // median line
export const SERIES_2 = "#eb6834"; // department comparison line
export const INK = "#0b0b0b";
export const INK_SECONDARY = "#52514e";
export const INK_MUTED = "#898781";
export const GRID = "#e1e0d9";
export const BASELINE = "#c3c2b7";

/** Quantile class breaks (6 cuts -> 7 classes) from the values currently on screen. */
export function quantileBreaks(values: number[], classes = SEQ_RAMP.length): number[] {
  if (values.length === 0) return [];
  const sorted = [...values].sort((a, b) => a - b);
  const breaks: number[] = [];
  for (let i = 1; i < classes; i++) {
    const pos = (i / classes) * (sorted.length - 1);
    const lo = Math.floor(pos);
    const frac = pos - lo;
    breaks.push(sorted[lo] + frac * ((sorted[Math.min(lo + 1, sorted.length - 1)] ?? sorted[lo]) - sorted[lo]));
  }
  // dedupe (small datasets can produce equal cuts, MapLibre 'step' needs strictly ascending)
  const unique: number[] = [];
  for (const b of breaks) {
    const r = Math.round(b);
    if (unique.length === 0 || r > unique[unique.length - 1]) unique.push(r);
  }
  return unique;
}
