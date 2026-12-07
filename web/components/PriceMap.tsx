"use client";

import maplibregl from "maplibre-gl";
import type {
  FilterSpecification,
  GeoJSONSourceSpecification,
  LayerSpecification,
  StyleSpecification,
} from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { useEffect, useRef, useState } from "react";
import { dataUrl } from "@/lib/data";
import { fmtEur, fmtInt, fmtLine } from "@/lib/format";
import {
  COMMUTE_BREAKS,
  COMMUTE_RAMP,
  NON_COVERED,
  NOT_SERVED,
  NO_DATA,
  OUT_OF_RANGE,
  SEQ_RAMP,
} from "@/lib/colors";
import type { CellMap, CommuteMap, Level, TransitMode } from "@/lib/types";
import { LEVEL_ORDER } from "@/lib/types";

interface Props {
  level: Level;
  /** level -> contour file of the published tree */
  geo: Partial<Record<Level, string>>;
  cells: CellMap | null;
  /** the level `cells` belongs to: painting waits until the map shows that level */
  cellsLevel: Level | null;
  breaks: number[];
  nonCoveredReason: string;
  /** keyed by commune code; null where the commute layer does not apply */
  commute: CommuteMap | null;
  maxMinutes: number;
  colorBy: "prix" | "trajet";
  transitModes: TransitMode[];
  transitOn: Record<string, boolean>;
  hiddenLines: string[];
  /** transit/stations.geojson, or null when the export has no stations */
  stationsPath: string | null;
  showStations: boolean;
  showNature: boolean;
  showLabels: boolean;
  onSelect: (level: Level, code: string, nom: string) => void;
}

/**
 * Light vector basemap (OpenStreetMap data, OpenMapTiles schema), free and keyless. Its land,
 * roads and buildings sit under the prices; its water and our green spaces are drawn over them,
 * so rivers, lakes and parks show at their exact place; its place names stay on top.
 */
const BASEMAP_STYLE = "https://tiles.openfreemap.org/styles/positron";
const WATER = "#9ecae9";
const GREEN = "#b8dca5";
const LABEL_FONT = ["Noto Sans Regular"];

// Empty layers that pin the stacking order, whatever loads first:
// basemap land < prices < water, parks < transit lines < stations < labels < place names
const ANCHOR_AREAS = "anchor-areas";
const ANCHOR_TRANSIT = "anchor-transit";
const ANCHOR_STATIONS = "anchor-stations";
const ANCHOR_STATION_LABELS = "anchor-station-labels";
const EMPTY: GeoJSONSourceSpecification = { type: "geojson", data: { type: "FeatureCollection", features: [] } };
const anchor = (id: string) => ({ id, type: "line", source: "anchor" }) as LayerSpecification;

interface Basemap {
  style: StyleSpecification;
  nature: string[]; // water and green-space layers, switched together
  labels: string[]; // the basemap's own symbol layers
}

/** Positron re-stacked for a price map. */
function priceMapStyle(base: StyleSpecification): Basemap {
  const over = new Set(["water", "waterway"]);
  const drop = new Set(["highway-shield-us-interstate", "road_shield_us"]);
  const layers = base.layers.filter((l) => !drop.has(l.id));
  const lower = layers.filter((l) => l.type !== "symbol" && !over.has(l.id));
  const water = layers
    .filter((l) => over.has(l.id))
    .map((l) =>
      l.type === "fill"
        ? ({ ...l, paint: { ...l.paint, "fill-color": WATER, "fill-opacity": 1 } } as LayerSpecification)
        : ({ ...l, paint: { ...(l.type === "line" ? l.paint : {}), "line-color": WATER } } as LayerSpecification),
    );
  // parks, gardens, woods: OpenMapTiles keeps urban parks in landcover (class grass, subclass park)
  const green = {
    id: "greenspace",
    type: "fill",
    source: "openmaptiles",
    "source-layer": "landcover",
    filter: [
      "any",
      ["==", ["get", "class"], "wood"],
      ["match", ["get", "subclass"], ["park", "garden", "recreation_ground", "village_green", "golf_course"], true, false],
    ],
    // faint over the whole region, where forests would hide the prices; plain once zoomed in
    paint: { "fill-color": GREEN, "fill-opacity": ["interpolate", ["linear"], ["zoom"], 8, 0.35, 11, 0.9] },
  } as LayerSpecification;
  const labels = layers.filter((l) => l.type === "symbol");
  const placeAt = labels.findIndex((l) => l.id.startsWith("label_"));
  const cut = placeAt < 0 ? labels.length : placeAt;
  return {
    style: {
      ...base,
      sources: { ...base.sources, anchor: EMPTY },
      layers: [
        ...lower,
        anchor(ANCHOR_AREAS),
        green,
        ...water,
        anchor(ANCHOR_TRANSIT),
        anchor(ANCHOR_STATIONS),
        ...labels.slice(0, cut),
        anchor(ANCHOR_STATION_LABELS), // station names yield to city names, win over street names
        ...labels.slice(cut),
      ],
    },
    nature: ["greenspace", ...water.map((l) => l.id)],
    labels: labels.map((l) => l.id),
  };
}

/** Offline fallback: prices, lines and stations still draw, without basemap or any text. */
function plainStyle(): Basemap {
  return {
    style: {
      version: 8,
      sources: { anchor: EMPTY },
      layers: [
        { id: "bg", type: "background", paint: { "background-color": "#f9f9f7" } },
        anchor(ANCHOR_AREAS),
        anchor(ANCHOR_TRANSIT),
        anchor(ANCHOR_STATIONS),
        anchor(ANCHOR_STATION_LABELS),
      ],
    },
    nature: [],
    labels: [],
  };
}

const srcId = (l: Level) => `area-${l}`;
const fillId = (l: Level) => `area-${l}-fill`;
const edgeId = (l: Level) => `area-${l}-line`;

/** bottom to top: rail is drawn over bus */
const TRANSIT_ORDER = ["bus", "autre", "tram", "metro", "ter", "train", "rer"];
const TRANSIT_WIDTH: Record<string, number> = {
  bus: 1.1,
  autre: 2,
  tram: 2.2,
  metro: 2.6,
  ter: 2.4,
  train: 2.6,
  rer: 3.2,
};
const trId = (key: string) => `tr-${key}`;

/** the commune whose commute time an area inherits: an IRIS code starts with its commune's */
const communeKey = (level: Level, code: string) => (level === "iris" ? code.slice(0, 5) : code);

function esc(s: string): string {
  return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);
}

/** feature-state: v = price, m = commute minutes (-1 = not served), both set together. */
function fillColorExpression(
  breaks: number[],
  colorBy: "prix" | "trajet",
  commuteActive: boolean,
  maxMinutes: number,
): maplibregl.ExpressionSpecification {
  const priceStep: unknown[] = ["step", ["coalesce", ["feature-state", "v"], -1], SEQ_RAMP[0]];
  breaks.forEach((b, i) => priceStep.push(b, SEQ_RAMP[Math.min(i + 1, SEQ_RAMP.length - 1)]));

  const commuteStep: unknown[] = ["step", ["coalesce", ["feature-state", "m"], 99999], COMMUTE_RAMP[0]];
  COMMUTE_BREAKS.forEach((b, i) => commuteStep.push(b, COMMUTE_RAMP[Math.min(i + 1, COMMUTE_RAMP.length - 1)]));

  const base =
    colorBy === "trajet"
      ? [
          "case",
          ["<", ["coalesce", ["feature-state", "m"], -1], 0],
          NOT_SERVED,
          commuteStep as maplibregl.ExpressionSpecification,
        ]
      : [
          "case",
          ["==", ["coalesce", ["feature-state", "v"], -1], -1],
          NO_DATA,
          priceStep as maplibregl.ExpressionSpecification,
        ];

  const withBudget = commuteActive
    ? [
        "case",
        // beyond the commute budget, or no timetable path at all
        ["<", ["coalesce", ["feature-state", "m"], -1], 0],
        NOT_SERVED,
        [">", ["coalesce", ["feature-state", "m"], 99999], maxMinutes],
        OUT_OF_RANGE,
        base as maplibregl.ExpressionSpecification,
      ]
    : base;

  return [
    "case",
    ["==", ["get", "nc"], 1],
    NON_COVERED,
    withBudget as maplibregl.ExpressionSpecification,
  ] as maplibregl.ExpressionSpecification;
}

function fitTo(map: maplibregl.Map, features: { geometry: { coordinates: unknown }; properties?: { nc?: number } }[]) {
  // Fit to the covered features only: a non-covered department (Livre foncier) would
  // otherwise stretch the view across empty space in partial builds.
  const bounds = new maplibregl.LngLatBounds();
  const fit = features.filter((f) => f.properties?.nc !== 1);
  const walk = (coords: unknown): void => {
    if (typeof (coords as number[])[0] === "number") bounds.extend(coords as [number, number]);
    else for (const c of coords as unknown[]) walk(c);
  };
  for (const f of fit.length ? fit : features) walk(f.geometry.coordinates);
  if (!bounds.isEmpty()) map.fitBounds(bounds, { padding: 24, animate: false });
}

function setVisible(map: maplibregl.Map, ids: string[], on: boolean) {
  for (const id of ids) if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
}

export default function PriceMap({
  level,
  geo,
  cells,
  cellsLevel,
  breaks,
  nonCoveredReason,
  commute,
  maxMinutes,
  colorBy,
  transitModes,
  transitOn,
  hiddenLines,
  stationsPath,
  showStations,
  showNature,
  showLabels,
  onSelect,
}: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const basemapRef = useRef<Basemap | null>(null);
  const [ready, setReady] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [tip, setTip] = useState<{ x: number; y: number; html: string } | null>(null);
  // the level whose contours are loaded and visible; lags `level` while a file downloads
  const [shown, setShown] = useState<Level | null>(null);
  const [transitTick, setTransitTick] = useState(0);
  const [stationsReady, setStationsReady] = useState(false);

  const codesRef = useRef<Partial<Record<Level, string[]>>>({});
  const fittedRef = useRef(false);
  const transitLoading = useRef(new Set<string>());
  const hoveredRef = useRef<{ level: Level; id: string | number } | null>(null);
  // the map's event handlers are bound once: they read the live props through refs
  const live = useRef({ shown, cells, commute, nonCoveredReason, onSelect, transitModes });
  live.current = { shown, cells: cellsLevel === shown ? cells : null, commute, nonCoveredReason, onSelect, transitModes };

  // init once: the basemap style first, the plain one if its host does not answer
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return;
    let cancelled = false;
    let created: maplibregl.Map | null = null;
    (async () => {
      const base = await fetch(BASEMAP_STYLE)
        .then((r) => (r.ok ? (r.json() as Promise<StyleSpecification>) : null))
        .catch(() => null);
      if (cancelled || !containerRef.current) return;
      const built = base ? priceMapStyle(base) : plainStyle();
      basemapRef.current = built;
      const map = new maplibregl.Map({
        container: containerRef.current,
        style: built.style,
        center: [2.35, 48.75],
        zoom: 8,
        attributionControl: false,
      });
      created = map;
      map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-left");
      // basemap credits (OpenFreeMap, OpenMapTiles, OpenStreetMap) come from the style's sources
      map.addControl(new maplibregl.AttributionControl({}), "bottom-right");

      const clearHover = () => {
        const h = hoveredRef.current;
        if (h && map.getSource(srcId(h.level))) map.setFeatureState({ source: srcId(h.level), id: h.id }, { hover: false });
        hoveredRef.current = null;
      };
      const near = (p: maplibregl.Point, r: number): [maplibregl.PointLike, maplibregl.PointLike] => [
        [p.x - r, p.y - r],
        [p.x + r, p.y + r],
      ];

      map.on("mousemove", (e) => {
        const { shown: lvl, cells: liveCells, commute: liveCommute, nonCoveredReason: ncReason, transitModes: modes } =
          live.current;
        const visible = (id: string) => map.getLayer(id) && map.getLayoutProperty(id, "visibility") !== "none";
        const stations = visible("stations-circle")
          ? map.queryRenderedFeatures(near(e.point, 6), { layers: ["stations-circle"] })
          : [];
        // lines are thin: look a few pixels around the pointer
        const trLayers = modes.map((m) => `${trId(m.key)}-line`).filter(visible);
        const lines = !stations.length && trLayers.length ? map.queryRenderedFeatures(near(e.point, 4), { layers: trLayers }) : [];
        const area = lvl && map.getLayer(fillId(lvl)) ? map.queryRenderedFeatures(e.point, { layers: [fillId(lvl)] })[0] : undefined;

        clearHover();
        if (area && lvl && area.id !== undefined) {
          hoveredRef.current = { level: lvl, id: area.id };
          map.setFeatureState({ source: srcId(lvl), id: area.id }, { hover: true });
        }
        map.getCanvas().style.cursor = area ? "pointer" : "";
        if (!area && !lines.length && !stations.length) {
          setTip(null);
          return;
        }

        const parts: string[] = [];
        if (stations.length) {
          const seen = new Set<string>();
          for (const f of stations) {
            const p = f.properties as { id: string; nom: string; lignes: string };
            if (seen.has(p.id) || seen.size >= 2) continue;
            seen.add(p.id);
            parts.push(`<span class="tip-station"></span><strong>${esc(p.nom)}</strong><br/><em>${esc(p.lignes)}</em>`);
          }
        } else if (lines.length) {
          const labels = new Map<string, string>();
          for (const f of lines) {
            const p = f.properties as { mode?: string; ligne?: string; nom?: string; couleur?: string };
            const mode = modes.find((m) => m.key === p.mode)?.label ?? "";
            const name = fmtLine(p.ligne ?? "", p.nom);
            labels.set(`${mode}|${name}`, `<span class="tip-line" style="background:${esc(p.couleur ?? "#777")}"></span>${esc(mode)} ${esc(name)}`);
          }
          const all = [...labels.values()];
          parts.push(all.slice(0, 4).join("<br/>") + (all.length > 4 ? `<br/><em>+ ${all.length - 4} autres lignes</em>` : ""));
        }
        if (area && lvl) {
          const code = String(area.properties?.code ?? "");
          const nom = String(area.properties?.nom ?? "");
          const nc = area.properties?.nc === 1;
          const cell = liveCells?.[code];
          const value = nc
            ? `<em>${esc(ncReason)}</em>`
            : cell
              ? `<strong>${fmtEur(cell[0])}</strong> · ${fmtInt(cell[1])} ventes${cell[2] ? " · n faible" : ""}`
              : "<em>Non publié (moins de 5 ventes)</em>";
          const sub = lvl === "iris" && area.properties?.nom_commune ? `<br/><em>${esc(String(area.properties.nom_commune))}</em>` : "";
          const trip = liveCommute?.[communeKey(lvl, code)];
          const tripLine = liveCommute
            ? trip
              ? `<br/>🚆 ${trip[0]} min porte-à-porte · ${esc(trip[1])} jusqu'à ${esc(trip[2])}`
              : "<br/><em>Aucun trajet en transports dans la fenêtre</em>"
            : "";
          parts.push(`<strong>${esc(nom)}</strong>${sub}<br/>${value}${tripLine}`);
        }
        setTip({ x: e.point.x, y: e.point.y, html: parts.join('<hr class="tip-sep"/>') });
      });
      map.on("mouseout", () => {
        clearHover();
        map.getCanvas().style.cursor = "";
        setTip(null);
      });
      map.on("click", (e) => {
        const lvl = live.current.shown;
        if (!lvl || !map.getLayer(fillId(lvl))) return;
        const f = map.queryRenderedFeatures(e.point, { layers: [fillId(lvl)] })[0];
        if (!f || f.properties?.nc === 1) return;
        live.current.onSelect(lvl, String(f.properties?.code), String(f.properties?.nom ?? ""));
      });
      map.on("load", () => setReady(true));
      mapRef.current = map;
    })();
    return () => {
      cancelled = true;
      created?.remove();
      mapRef.current = null;
    };
  }, []);

  // level switch: load the level's contours once, then show only that level
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    let alive = true;
    (async () => {
      if (!codesRef.current[level]) {
        const path = geo[level];
        if (!path) return;
        const resp = await fetch(dataUrl(path)).catch(() => null);
        if (!resp || !resp.ok) {
          // Without this the canvas stays blank and the page looks healthy but shows nothing.
          if (alive) setLoadError(`Contours indisponibles : le fichier ${path} n'a pas pu être chargé.`);
          return;
        }
        const geojson = await resp.json();
        if (!map.getSource(srcId(level))) {
          map.addSource(srcId(level), { type: "geojson", data: geojson, promoteId: "code" });
          map.addLayer(
            { id: fillId(level), type: "fill", source: srcId(level), paint: { "fill-color": NO_DATA, "fill-opacity": 0.78 } },
            ANCHOR_AREAS,
          );
          map.addLayer(
            {
              id: edgeId(level),
              type: "line",
              source: srcId(level),
              paint: {
                "line-color": ["case", ["boolean", ["feature-state", "hover"], false], "#0b0b0b", "#fcfcfb"],
                "line-width": [
                  "case",
                  ["boolean", ["feature-state", "hover"], false],
                  2,
                  level === "iris" ? 0.3 : level === "commune" ? 0.6 : 1.2,
                ],
              },
            },
            ANCHOR_AREAS,
          );
          codesRef.current[level] = geojson.features.map((f: { properties: { code: string } }) => String(f.properties.code));
          if (!fittedRef.current) {
            fittedRef.current = true;
            fitTo(map, geojson.features);
          }
        }
      }
      if (!alive) return;
      setLoadError(null);
      for (const l of LEVEL_ORDER) setVisible(map, [fillId(l), edgeId(l)], l === level);
      setShown(level);
    })();
    return () => {
      alive = false;
    };
  }, [level, geo, ready]);

  // paint cells whenever data, breaks or the commute settings change
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready || !shown || !cells || cellsLevel !== shown || !map.getSource(srcId(shown))) return;
    const source = srcId(shown);
    map.removeFeatureState({ source });
    hoveredRef.current = null;
    for (const [code, cell] of Object.entries(cells)) {
      map.setFeatureState({ source, id: code }, { v: cell[0] });
    }
    if (commute) {
      for (const code of codesRef.current[shown] ?? []) {
        const trip = commute[communeKey(shown, code)];
        if (trip) map.setFeatureState({ source, id: code }, { m: trip[0] });
      }
    }
    if (breaks.length > 0 || colorBy === "trajet") {
      map.setPaintProperty(fillId(shown), "fill-color", fillColorExpression(breaks, colorBy, !!commute, maxMinutes));
    }
  }, [cells, cellsLevel, shown, breaks, ready, commute, maxMinutes, colorBy]);

  // transit lines: each mode's file is fetched the first time it is switched on
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    for (const m of transitModes) {
      const id = trId(m.key);
      if (!transitOn[m.key] || map.getSource(id) || transitLoading.current.has(m.key)) continue;
      transitLoading.current.add(m.key);
      fetch(dataUrl(`transit/${m.key}.geojson`))
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
        .then((geojson) => {
          if (map.getSource(id)) return;
          map.addSource(id, { type: "geojson", data: geojson });
          const w = TRANSIT_WIDTH[m.key] ?? 2;
          const width = (k: number): maplibregl.ExpressionSpecification =>
            ["interpolate", ["linear"], ["zoom"], 8, (w + k) * 0.6, 12, w + k, 15, (w + k) * 2];
          // over the water, under any mode drawn on top of this one
          const before =
            TRANSIT_ORDER.slice(TRANSIT_ORDER.indexOf(m.key) + 1)
              .map((k) => `${trId(k)}-casing`)
              .find((l) => map.getLayer(l)) ?? ANCHOR_TRANSIT;
          const layout = { "line-join": "round", "line-cap": "round" } as const;
          map.addLayer(
            {
              id: `${id}-casing`,
              type: "line",
              source: id,
              layout,
              paint: { "line-color": "#ffffff", "line-width": width(1.6), "line-opacity": m.key === "bus" ? 0.5 : 0.9 },
            },
            before,
          );
          map.addLayer(
            {
              id: `${id}-line`,
              type: "line",
              source: id,
              layout,
              paint: {
                "line-color": ["get", "couleur"],
                "line-width": width(0),
                "line-opacity": m.key === "bus" ? 0.75 : 1,
              },
            },
            before,
          );
          setTransitTick((t) => t + 1);
        })
        .catch(() => setLoadError(`Tracés indisponibles : transit/${m.key}.geojson n'a pas pu être chargé.`))
        .finally(() => transitLoading.current.delete(m.key));
    }
  }, [transitModes, transitOn, ready]);

  // transit visibility and per-line filters
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready) return;
    const filter: FilterSpecification | null = hiddenLines.length
      ? ["!", ["in", ["get", "id"], ["literal", hiddenLines]]]
      : null;
    for (const m of transitModes) {
      for (const layer of [`${trId(m.key)}-casing`, `${trId(m.key)}-line`]) {
        if (!map.getLayer(layer)) continue;
        map.setLayoutProperty(layer, "visibility", transitOn[m.key] ? "visible" : "none");
        map.setFilter(layer, filter);
      }
    }
  }, [transitModes, transitOn, hiddenLines, transitTick, ready]);

  // stations: a white dot at the platforms' centre, the name from zoom 12
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready || !stationsPath || !showStations || map.getSource("stations")) return;
    map.addSource("stations", { type: "geojson", data: dataUrl(stationsPath) });
    const hub = (big: number, small: number): maplibregl.ExpressionSpecification =>
      ["case", [">=", ["get", "rank"], 3], big, small];
    map.addLayer(
      {
        id: "stations-circle",
        type: "circle",
        source: "stations",
        minzoom: 10,
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, hub(3, 2), 13, hub(5.5, 4), 16, hub(8, 6)],
          "circle-color": "#ffffff",
          "circle-stroke-color": "#1b1b1b",
          "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 10, 1, 14, 1.8],
        },
      },
      ANCHOR_STATIONS,
    );
    if (map.getStyle().glyphs) {
      map.addLayer(
        {
          id: "stations-label",
          type: "symbol",
          source: "stations",
          minzoom: 12,
          layout: {
            "text-field": ["get", "nom"],
            "text-font": LABEL_FONT,
            "text-size": ["interpolate", ["linear"], ["zoom"], 12, 10, 16, 13],
            "text-anchor": "top",
            "text-offset": [0, 0.7],
            "text-max-width": 8,
            "symbol-sort-key": ["-", 0, ["get", "rank"]], // hubs first
          },
          paint: { "text-color": "#1b1b1b", "text-halo-color": "#ffffff", "text-halo-width": 1.4 },
        },
        ANCHOR_STATION_LABELS,
      );
    }
    setStationsReady(true);
  }, [stationsPath, showStations, ready]);

  // a station shows while one of its modes is on
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ready || !stationsReady) return;
    const on = transitModes.map((m) => m.key).filter((k) => k !== "bus" && transitOn[k]);
    const filter = (on.length ? ["any", ...on.map((k) => ["==", ["get", `m_${k}`], 1])] : ["==", 1, 0]) as FilterSpecification;
    for (const id of ["stations-circle", "stations-label"]) {
      if (!map.getLayer(id)) continue;
      map.setFilter(id, filter);
      map.setLayoutProperty(id, "visibility", showStations ? "visible" : "none");
    }
  }, [transitModes, transitOn, showStations, stationsReady, ready]);

  // basemap switches: water and parks, place names
  useEffect(() => {
    const map = mapRef.current;
    const b = basemapRef.current;
    if (!map || !ready || !b) return;
    setVisible(map, b.nature, showNature);
    setVisible(map, b.labels, showLabels);
  }, [showNature, showLabels, ready]);

  return (
    <div className="map-wrap">
      <div ref={containerRef} className="map-container" />
      {loadError && <div className="map-error">{loadError}</div>}
      {tip && (
        <div
          className="map-tooltip"
          style={{ left: tip.x + 12, top: tip.y + 12 }}
          dangerouslySetInnerHTML={{ __html: tip.html }}
        />
      )}
    </div>
  );
}
