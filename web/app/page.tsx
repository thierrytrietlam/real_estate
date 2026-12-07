"use client";

import { useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import ControlBar from "@/components/ControlBar";
import CommuteBar, { type CommuteSettings } from "@/components/CommuteBar";
import Legend from "@/components/Legend";
import CommunePanel from "@/components/CommunePanel";
import TransitPanel from "@/components/TransitPanel";
import { getChoropleth, getCommute, getManifest, getTransitIndex } from "@/lib/data";
import { quantileBreaks } from "@/lib/colors";
import type { CellMap, CommuteMap, Level, Manifest, TransitIndex, TransitLine } from "@/lib/types";
import { LEVEL_LABELS, LEVEL_ORDER } from "@/lib/types";

const PriceMap = dynamic(() => import("@/components/PriceMap"), { ssr: false });

/** exports older than the level switch ship communes only */
const COMMUNES_ONLY: Partial<Record<Level, string>> = { commune: "geo/communes.geojson" };
/** rail and tram on at first sight; bus (2,000 lines, 5 MB) waits to be asked for */
const TRANSIT_DEFAULT: Record<string, boolean> = { metro: true, rer: true, train: true, ter: true, tram: true };

const depOf = (code: string) => (code.startsWith("97") ? code.slice(0, 3) : code.slice(0, 2));

export default function Home() {
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [level, setLevel] = useState<Level>("commune");
  const [typologie, setTypologie] = useState("ensemble");
  const [periodType, setPeriodType] = useState<"year" | "quarter">("year");
  const [periode, setPeriode] = useState<string>("");
  const [showNature, setShowNature] = useState(true);
  const [showLabels, setShowLabels] = useState(true);
  const [showStations, setShowStations] = useState(true);
  const [cells, setCells] = useState<{ level: Level; data: CellMap } | null>(null);
  const [selected, setSelected] = useState<{ level: Level; code: string; nom: string } | null>(null);
  const [commute, setCommute] = useState<CommuteMap | null>(null);
  const [commuteSettings, setCommuteSettings] = useState<CommuteSettings>({
    destination: null,
    maxMinutes: 60,
    colorBy: "prix",
    daysOnsite: 1,
  });
  const [transit, setTransit] = useState<TransitIndex | null>(null);
  const [transitOn, setTransitOn] = useState<Record<string, boolean>>(TRANSIT_DEFAULT);
  const [hiddenLines, setHiddenLines] = useState<string[]>([]);
  const [sidebarOpen, setSidebarOpen] = useState(true);

  // small screens start on the map; the filters are one click away
  useEffect(() => {
    if (window.innerWidth < 900) setSidebarOpen(false);
  }, []);

  useEffect(() => {
    getManifest().then((m) => {
      if (!m) return;
      setManifest(m);
      const years = m.periods.year ?? [];
      setPeriode(years[years.length - 1] ?? "");
      if (m.transit) getTransitIndex(m.transit).then((t) => setTransit(t)).catch(() => {});
    });
  }, []);

  useEffect(() => {
    if (!manifest || !periode) return;
    let alive = true;
    getChoropleth(level, periodType, periode, typologie).then((c) => alive && setCells({ level, data: c ?? {} }));
    return () => {
      alive = false;
    };
  }, [manifest, level, typologie, periodType, periode]);

  useEffect(() => {
    if (!commuteSettings.destination) {
      setCommute(null);
      return;
    }
    getCommute(commuteSettings.destination).then((c) => setCommute(c));
  }, [commuteSettings.destination]);

  const geo = manifest?.geo ?? COMMUNES_ONLY;
  const levels = useMemo(
    () => LEVEL_ORDER.filter((l) => geo[l] && manifest?.levels.includes(l)),
    [geo, manifest],
  );
  // Commute times are per commune: a quartier inherits its commune's, a department has none.
  const commuteApplies = level === "commune" || level === "iris";
  const areaCommute = commuteApplies ? commute : null;
  const colorBy = commuteApplies ? commuteSettings.colorBy : "prix";

  // Price classes are computed on the areas that survive the commute budget: otherwise
  // the ramp is dominated by places you would never live in.
  const visibleCells = useMemo(() => {
    if (!cells) return null;
    if (!areaCommute) return cells.data;
    const out: CellMap = {};
    for (const [code, cell] of Object.entries(cells.data)) {
      const t = areaCommute[cells.level === "iris" ? code.slice(0, 5) : code];
      if (t && t[0] <= commuteSettings.maxMinutes) out[code] = cell;
    }
    return out;
  }, [cells, areaCommute, commuteSettings.maxMinutes]);

  const breaks = useMemo(
    () => quantileBreaks(Object.values(visibleCells ?? {}).map((c) => c[0])),
    [visibleCells],
  );

  // the commute files cover all of France; count only the communes this map draws
  const matched = useMemo(() => {
    if (!commute || !manifest) return null;
    const built = new Set(manifest.departments_built);
    return Object.entries(commute).filter(([code, c]) => c[0] <= commuteSettings.maxMinutes && built.has(depOf(code)))
      .length;
  }, [commute, manifest, commuteSettings.maxMinutes]);

  const hiddenSet = useMemo(() => new Set(hiddenLines), [hiddenLines]);

  const onFilterChange = (
    patch: Partial<{
      level: Level;
      typologie: string;
      periodType: "year" | "quarter";
      periode: string;
      showNature: boolean;
      showLabels: boolean;
    }>,
  ) => {
    if (patch.level !== undefined) setLevel(patch.level);
    if (patch.typologie !== undefined) setTypologie(patch.typologie);
    if (patch.showNature !== undefined) setShowNature(patch.showNature);
    if (patch.showLabels !== undefined) setShowLabels(patch.showLabels);
    if (patch.periodType !== undefined && manifest) {
      setPeriodType(patch.periodType);
      const list = manifest.periods[patch.periodType] ?? [];
      setPeriode(list[list.length - 1] ?? "");
    }
    if (patch.periode !== undefined) setPeriode(patch.periode);
  };

  const onToggleLine = (line: TransitLine, visible: boolean) =>
    setHiddenLines((h) => (visible ? h.filter((id) => !line.ids.includes(id)) : [...new Set([...h, ...line.ids])]));

  if (!manifest) {
    return (
      <div className="empty">
        <p>
          Données non trouvées. Lancez d&apos;abord le pipeline :
          <code> uv run python -m pipeline.cli all</code>
        </p>
      </div>
    );
  }

  const destinations = manifest.commute_destinations ?? [];
  const destLabel = destinations.find((d) => d.key === commuteSettings.destination)?.label;

  return (
    <div className="app">
      {/* every filter in one side column the map can take back: hidden, it is gone, not shrunk */}
      <aside className={sidebarOpen ? "sidebar" : "sidebar collapsed"} aria-label="Filtres">
        <div className="side-head">
          <strong>Filtres</strong>
          <button type="button" className="side-close" onClick={() => setSidebarOpen(false)}>
            ‹ Masquer
          </button>
        </div>
        <details className="side-section" open>
          <summary>Carte</summary>
          <ControlBar
            manifest={manifest}
            levels={levels}
            level={level}
            typologie={typologie}
            periodType={periodType}
            periode={periode}
            showNature={showNature}
            showLabels={showLabels}
            onChange={onFilterChange}
          />
        </details>
        {transit && (
          <details className="side-section" open>
            <summary>Transports en commun</summary>
            <TransitPanel
              index={transit}
              on={transitOn}
              hidden={hiddenSet}
              showStations={showStations}
              onToggleMode={(key, on) => setTransitOn((s) => ({ ...s, [key]: on }))}
              onToggleLine={onToggleLine}
              onAll={(on) => {
                setTransitOn(Object.fromEntries(transit.modes.map((m) => [m.key, on])));
                setHiddenLines([]);
              }}
              onToggleStations={setShowStations}
            />
          </details>
        )}
        {destinations.length > 0 && (
          <details className="side-section">
            <summary>
              Trajet vers le travail
              {destLabel && <span className="side-state"> · {destLabel}</span>}
            </summary>
            <CommuteBar
              destinations={destinations}
              settings={commuteSettings}
              matched={matched}
              onChange={(patch) =>
                // clearing the workplace must not leave the map coloured by a commute it no longer has
                setCommuteSettings((s) => ({ ...s, ...patch, ...(patch.destination === null ? { colorBy: "prix" } : {}) }))
              }
            />
          </details>
        )}
      </aside>
      <div className="map-area">
        <PriceMap
          level={level}
          geo={geo}
          cells={cells?.data ?? null}
          cellsLevel={cells?.level ?? null}
          breaks={breaks}
          nonCoveredReason={manifest.non_covered.reason}
          commute={areaCommute}
          maxMinutes={commuteSettings.maxMinutes}
          colorBy={colorBy}
          transitModes={transit?.modes ?? []}
          transitOn={transitOn}
          hiddenLines={hiddenLines}
          stationsPath={transit?.stations ?? null}
          showStations={showStations}
          showNature={showNature}
          showLabels={showLabels}
          onSelect={(lvl, code, nom) => setSelected({ level: lvl, code, nom })}
        />
        {!sidebarOpen && (
          <button type="button" className="side-open" onClick={() => setSidebarOpen(true)}>
            ☰ Filtres
          </button>
        )}
        <Legend
          breaks={breaks}
          nonCovered={level === "commune" && manifest.non_covered.departments.length > 0}
          colorBy={colorBy}
          commuteActive={!!areaCommute}
          maxMinutes={commuteSettings.maxMinutes}
          levelLabel={LEVEL_LABELS[level]}
        />
        {selected && (
          <CommunePanel
            key={`${selected.level}-${selected.code}`}
            level={selected.level}
            code={selected.code}
            nom={selected.nom}
            typologie={typologie}
            periodType={periodType}
            periode={periode}
            commute={
              selected.level === "commune" || selected.level === "iris"
                ? (commute?.[selected.code.slice(0, 5)] ?? null)
                : null
            }
            commuteLabel={
              commuteSettings.destination && (selected.level === "commune" || selected.level === "iris")
                ? manifest.commute_destinations?.find((d) => d.key === commuteSettings.destination)?.label
                : undefined
            }
            daysOnsite={commuteSettings.daysOnsite}
            onClose={() => setSelected(null)}
          />
        )}
      </div>
    </div>
  );
}
