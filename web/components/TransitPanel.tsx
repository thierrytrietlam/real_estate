"use client";

import type { CSSProperties } from "react";
import { fmtInt, fmtLine } from "@/lib/format";
import type { TransitIndex, TransitLine } from "@/lib/types";

interface Props {
  index: TransitIndex;
  on: Record<string, boolean>;
  hidden: Set<string>;
  showStations: boolean;
  onToggleMode: (key: string, on: boolean) => void;
  onToggleLine: (line: TransitLine, visible: boolean) => void;
  onAll: (on: boolean) => void;
  onToggleStations: (on: boolean) => void;
}

/** the badge text: "1", "3B", "A", "T3a"; TER groups by region, "TER Normandie" -> "Normandie" */
const chipLabel = (l: TransitLine) => (l.ligne === "TER" ? l.nom.replace(/^TER\s+/, "") : l.ligne);

/** dark text on light line colours (métro 1 yellow), white on dark ones */
function inkOn(hex: string): string {
  const n = parseInt(hex.slice(1), 16);
  const lum = 0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255);
  return lum > 160 ? "#0b0b0b" : "#ffffff";
}

export default function TransitPanel({
  index,
  on,
  hidden,
  showStations,
  onToggleMode,
  onToggleLine,
  onAll,
  onToggleStations,
}: Props) {
  return (
    <div className="transit">
      <div className="transit-all">
        <button type="button" onClick={() => onAll(true)}>
          Tout afficher
        </button>
        <button type="button" onClick={() => onAll(false)}>
          Tout masquer
        </button>
      </div>
      {index.stations && (
        <label className="transit-row">
          <input type="checkbox" checked={showStations} onChange={(e) => onToggleStations(e.target.checked)} />
          <span className="station-dot" />
          Gares et stations
          <span className="muted">noms en zoomant</span>
        </label>
      )}
      {index.modes.map((m) => (
        <div key={m.key} className="transit-mode">
          <label className="transit-row">
            <input type="checkbox" checked={!!on[m.key]} onChange={(e) => onToggleMode(m.key, e.target.checked)} />
            {m.label}
            <span className="muted">{m.key === "bus" ? `${fmtInt(m.lines.length)} lignes` : m.lines.length}</span>
          </label>
          {/* one badge per line while its mode is on; bus (~2,000 lines) keeps the mode switch only */}
          {on[m.key] && m.key !== "bus" && m.lines.length > 1 && (
            <div className="chips">
              {m.lines.map((l) => {
                const visible = !l.ids.every((id) => hidden.has(id));
                return (
                  <button
                    key={l.ids[0]}
                    type="button"
                    className={visible ? "chip on" : "chip"}
                    style={{ "--c": l.couleur, "--c-ink": inkOn(l.couleur) } as CSSProperties}
                    aria-pressed={visible}
                    title={`${fmtLine(l.ligne, l.nom)} · ${visible ? "masquer" : "afficher"}`}
                    onClick={() => onToggleLine(l, !visible)}
                  >
                    {chipLabel(l)}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      ))}
      <div className="transit-source">{index.source}</div>
    </div>
  );
}
