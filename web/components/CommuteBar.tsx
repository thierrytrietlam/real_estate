"use client";

import type { CommuteDestination } from "@/lib/types";

export interface CommuteSettings {
  destination: string | null;
  maxMinutes: number;
  colorBy: "prix" | "trajet";
  daysOnsite: number;
}

interface Props {
  destinations: CommuteDestination[];
  settings: CommuteSettings;
  matched: number | null;
  onChange: (patch: Partial<CommuteSettings>) => void;
}

const BUDGETS = [30, 45, 60, 90, 120, 180];

export default function CommuteBar({ destinations, settings, matched, onChange }: Props) {
  if (destinations.length === 0) return null;
  const active = settings.destination !== null;
  const dest = destinations.find((d) => d.key === settings.destination);
  const weeklyHours = dest && active ? (settings.maxMinutes * 2 * settings.daysOnsite) / 60 : 0;

  return (
    <div className="commute-bar">
      <label>
        Lieu de travail
        <select
          value={settings.destination ?? ""}
          onChange={(e) => onChange({ destination: e.target.value || null })}
        >
          <option value="">Aucun (ignorer le trajet)</option>
          {destinations.map((d) => (
            <option key={d.key} value={d.key}>
              {d.label}
            </option>
          ))}
        </select>
      </label>

      <label>
        Trajet max (aller)
        <select
          value={settings.maxMinutes}
          disabled={!active}
          onChange={(e) => onChange({ maxMinutes: Number(e.target.value) })}
        >
          {BUDGETS.map((b) => (
            <option key={b} value={b}>
              {b < 60 ? `${b} min` : `${Math.floor(b / 60)} h${b % 60 ? ` ${b % 60}` : ""}`}
            </option>
          ))}
        </select>
      </label>

      <label>
        Jours sur site / semaine
        <select
          value={settings.daysOnsite}
          disabled={!active}
          onChange={(e) => onChange({ daysOnsite: Number(e.target.value) })}
        >
          {[1, 2, 3, 4, 5].map((d) => (
            <option key={d} value={d}>
              {d}
            </option>
          ))}
        </select>
      </label>

      <label>
        Colorer par
        <span className="seg">
          <button
            type="button"
            className={settings.colorBy === "prix" ? "on" : ""}
            onClick={() => onChange({ colorBy: "prix" })}
          >
            Prix
          </button>
          <button
            type="button"
            className={settings.colorBy === "trajet" ? "on" : ""}
            disabled={!active}
            onClick={() => onChange({ colorBy: "trajet" })}
          >
            Trajet
          </button>
        </span>
      </label>

      {active && (
        <div className="commute-summary">
          <strong>{matched ?? "…"}</strong> communes à {settings.maxMinutes} min ou moins
          {weeklyHours > 0 && (
            <>
              {" "}
              · <strong>{weeklyHours.toFixed(1)} h</strong> de trajet par semaine au pire cas
              ({settings.daysOnsite} j sur site, aller-retour)
            </>
          )}
        </div>
      )}
    </div>
  );
}
