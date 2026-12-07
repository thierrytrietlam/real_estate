"use client";

import type { Level, Manifest } from "@/lib/types";
import { LEVEL_LABELS, TYPOLOGY_LABELS, TYPOLOGY_ORDER } from "@/lib/types";
import { fmtPeriode } from "@/lib/format";

type Patch = Partial<{
  level: Level;
  typologie: string;
  periodType: "year" | "quarter";
  periode: string;
  showNature: boolean;
  showLabels: boolean;
}>;

interface Props {
  manifest: Manifest;
  levels: Level[];
  level: Level;
  typologie: string;
  periodType: "year" | "quarter";
  periode: string;
  showNature: boolean;
  showLabels: boolean;
  onChange: (patch: Patch) => void;
}

export default function ControlBar({
  manifest,
  levels,
  level,
  typologie,
  periodType,
  periode,
  showNature,
  showLabels,
  onChange,
}: Props) {
  const typologies = TYPOLOGY_ORDER.filter((t) => manifest.typologies.includes(t));
  const years = [...(manifest.periods.year ?? [])].reverse();
  const quarters = [...(manifest.periods.quarter ?? [])].reverse();

  return (
    <div className="controls" role="group" aria-label="Filtres">
      {levels.length > 1 && (
        <label>
          Niveau
          <span className="seg">
            {levels.map((l) => (
              <button key={l} type="button" className={level === l ? "on" : ""} onClick={() => onChange({ level: l })}>
                {LEVEL_LABELS[l]}
              </button>
            ))}
          </span>
        </label>
      )}

      <label>
        Typologie
        <select value={typologie} onChange={(e) => onChange({ typologie: e.target.value })}>
          {typologies.map((t) => (
            <option key={t} value={t}>
              {TYPOLOGY_LABELS[t] ?? t}
            </option>
          ))}
        </select>
      </label>

      {/* one list for years and quarters: the granularity follows the period picked */}
      <label>
        Période
        <select
          value={`${periodType}:${periode}`}
          onChange={(e) => {
            const [type, p] = e.target.value.split(":") as ["year" | "quarter", string];
            onChange({ periodType: type, periode: p });
          }}
        >
          <optgroup label="Années">
            {years.map((p) => (
              <option key={p} value={`year:${p}`}>
                {p}
              </option>
            ))}
          </optgroup>
          <optgroup label="Trimestres">
            {quarters.map((p) => (
              <option key={p} value={`quarter:${p}`}>
                {fmtPeriode(p)}
              </option>
            ))}
          </optgroup>
        </select>
      </label>

      <label className="chk">
        <input type="checkbox" checked={showNature} onChange={(e) => onChange({ showNature: e.target.checked })} />
        Eau et espaces verts
      </label>
      <label className="chk">
        <input type="checkbox" checked={showLabels} onChange={(e) => onChange({ showLabels: e.target.checked })} />
        Noms des villes et des rues
      </label>
    </div>
  );
}
