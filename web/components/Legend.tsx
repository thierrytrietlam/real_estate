"use client";

import {
  COMMUTE_BREAKS,
  COMMUTE_RAMP,
  NON_COVERED,
  NOT_SERVED,
  NO_DATA,
  OUT_OF_RANGE,
  SEQ_RAMP,
} from "@/lib/colors";
import { fmtInt } from "@/lib/format";

interface Props {
  breaks: number[];
  nonCovered: boolean;
  colorBy?: "prix" | "trajet";
  commuteActive?: boolean;
  maxMinutes?: number;
  levelLabel?: string;
}

/** "< 2 243", "2 243 – 2 704", "≥ 4 035": the hover text of each colour */
function bandLabel(cuts: number[], i: number): string {
  if (i === 0) return `< ${fmtInt(cuts[0])}`;
  if (i >= cuts.length) return `≥ ${fmtInt(cuts[cuts.length - 1])}`;
  return `${fmtInt(cuts[i - 1])} – ${fmtInt(cuts[i])}`;
}

/** One colour bar with its cut values underneath: small enough to never cover the map. */
export default function Legend({
  breaks,
  nonCovered,
  colorBy = "prix",
  commuteActive = false,
  maxMinutes,
  levelLabel,
}: Props) {
  const commuteMode = colorBy === "trajet";
  const cuts = commuteMode ? COMMUTE_BREAKS : breaks;
  if (cuts.length === 0) return null;
  // the map paints class i with ramp[i], i = 0..cuts.length (fillColorExpression)
  const ramp = (commuteMode ? COMMUTE_RAMP : SEQ_RAMP).slice(0, cuts.length + 1);

  return (
    <details className="legend" open aria-label="Légende">
      <summary>
        {commuteMode ? "Trajet porte-à-porte (min)" : "Prix médian (€/m²)"}
        {levelLabel && !commuteMode && <span className="legend-level"> · {levelLabel}</span>}
      </summary>
      <div className="legend-ramp" style={{ gridTemplateColumns: `repeat(${ramp.length}, 1fr)` }}>
        {ramp.map((c, i) => (
          <span key={c} style={{ background: c }} title={bandLabel(cuts, i)} />
        ))}
      </div>
      <div className="legend-ticks">
        {cuts.map((b, i) => (
          <span key={b} style={{ left: `${((i + 1) / ramp.length) * 100}%` }}>
            {fmtInt(b)}
          </span>
        ))}
      </div>
      <div className="legend-extra">
        {!commuteMode && (
          <span>
            <i style={{ background: NO_DATA }} />
            Non publié (n &lt; 5)
          </span>
        )}
        {commuteActive && (
          <>
            <span>
              <i style={{ background: OUT_OF_RANGE }} />
              Au-delà de {maxMinutes} min
            </span>
            <span>
              <i style={{ background: NOT_SERVED }} />
              Non desservi
            </span>
          </>
        )}
        {nonCovered && (
          <span>
            <i style={{ background: NON_COVERED }} />
            Livre foncier
          </span>
        )}
      </div>
    </details>
  );
}
