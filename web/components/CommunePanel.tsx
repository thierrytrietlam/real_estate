"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { getSeries } from "@/lib/data";
import { fmtEur, fmtInt, fmtPeriode } from "@/lib/format";
import { BASELINE, GRID, INK, INK_MUTED, INK_SECONDARY, SERIES_1, SERIES_2 } from "@/lib/colors";
import type { Level, SeriesDoc, SeriesPoint } from "@/lib/types";
import { LEVEL_LABELS, PARENT_LEVEL, TYPOLOGY_LABELS, TYPOLOGY_ORDER } from "@/lib/types";

echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer]);

/** the code of the area a doc is compared against, read from the doc's own names */
function parentCode(level: Level, d: SeriesDoc): string | undefined {
  if (level === "iris") return d.commune;
  if (level === "commune") return d.dep;
  if (level === "departement") return d.region;
  return undefined;
}

function subtitle(level: Level, d: SeriesDoc | null): string {
  if (level === "iris") return `Quartier · ${d?.nom_commune ?? ""}`;
  if (level === "commune") return d?.nom_dep ?? "";
  if (level === "departement") return `Département · ${d?.nom_region ?? ""}`;
  return LEVEL_LABELS.region;
}

interface Props {
  level: Level;
  code: string;
  nom: string;
  typologie: string;
  periodType: "year" | "quarter";
  periode: string;
  commute?: [number, string, string] | null;
  commuteLabel?: string;
  daysOnsite?: number;
  onClose: () => void;
}

export default function CommunePanel({
  level,
  code,
  nom,
  typologie,
  periodType,
  periode,
  commute,
  commuteLabel,
  daysOnsite = 1,
  onClose,
}: Props) {
  const [doc, setDoc] = useState<SeriesDoc | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "missing" | "error">("loading");
  const [depDoc, setDepDoc] = useState<SeriesDoc | null>(null);
  const chartRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    setDoc(null);
    setDepDoc(null);
    setStatus("loading");
    getSeries(level, code)
      .then((d) => {
        if (!alive) return;
        setDoc(d);
        // no file at all = every cell of this area was suppressed by the n<5 rule
        setStatus(d ? "ready" : "missing");
        const parent = PARENT_LEVEL[level];
        const pcode = d ? parentCode(level, d) : undefined;
        if (parent && pcode) getSeries(parent, pcode).then((dd) => alive && setDepDoc(dd)).catch(() => {});
      })
      .catch(() => alive && setStatus("error"));
    return () => {
      alive = false;
    };
  }, [level, code]);

  const points: SeriesPoint[] = useMemo(
    () => doc?.series?.[typologie]?.[periodType] ?? [],
    [doc, typologie, periodType],
  );
  const estimated = doc?.series?.[typologie]?.estimated ?? [];
  const current = points.find((p) => p[0] === periode) ?? points[points.length - 1];
  const prev = current ? points[points.findIndex((p) => p[0] === current[0]) - 1] : undefined;
  const deltaPct = current && prev ? (100 * (current[1] - prev[1])) / prev[1] : null;
  const parentLabel = depDoc
    ? `${LEVEL_LABELS[depDoc.level as Level] ?? ""} ${depDoc.nom ?? depDoc.code}`.trim()
    : "";
  // every typology at the period on screen: the "detailed prices" of this area
  const shownPeriode = current?.[0] ?? periode;
  const byTypology = TYPOLOGY_ORDER.flatMap((t) => {
    const p = doc?.series?.[t]?.[periodType]?.find((q) => q[0] === shownPeriode);
    return p ? [[t, p] as const] : [];
  });

  // chart
  useEffect(() => {
    if (!chartRef.current || points.length === 0) return;
    const chart = echarts.init(chartRef.current);
    const depPoints: SeriesPoint[] = depDoc?.series?.[typologie]?.[periodType] ?? [];
    const axis = periodType === "year"
      ? Array.from(new Set([...estimated.map((e) => e[0]), ...points.map((p) => p[0])])).sort()
      : points.map((p) => p[0]);
    const at = (arr: SeriesPoint[], x: string) => arr.find((p) => p[0] === x);
    const median = axis.map((x) => at(points, x)?.[1] ?? null);
    const p25 = axis.map((x) => at(points, x)?.[2] ?? null);
    const band = axis.map((x) => {
      const p = at(points, x);
      return p ? p[3] - p[2] : null;
    });
    const dep = axis.map((x) => at(depPoints, x)?.[1] ?? null);
    const est = axis.map((x) => {
      const e = estimated.find((q) => q[0] === x);
      // join the dashed estimate to the first measured point
      if (!e && x === points[0]?.[0] && estimated.length > 0) return points[0][1];
      return e ? e[1] : null;
    });

    const series: object[] = [
      {
        name: "P25-P75",
        type: "line",
        stack: "band",
        data: p25,
        lineStyle: { opacity: 0 },
        symbol: "none",
        silent: true,
        tooltip: { show: false },
      },
      {
        name: "P25-P75 ",
        type: "line",
        stack: "band",
        data: band,
        lineStyle: { opacity: 0 },
        symbol: "none",
        areaStyle: { color: SERIES_1, opacity: 0.12 },
        silent: true,
        tooltip: { show: false },
      },
      {
        name: "Médiane",
        type: "line",
        data: median,
        color: SERIES_1,
        lineStyle: { width: 2 },
        symbol: "circle",
        symbolSize: 5,
        connectNulls: false,
      },
      ...(dep.some((v) => v != null)
        ? [
            {
              name: parentLabel,
              type: "line",
              data: dep,
              color: SERIES_2,
              lineStyle: { width: 2 },
              symbol: "circle",
              symbolSize: 4,
            },
          ]
        : []),
      ...(est.some((v) => v != null)
        ? [
            {
              name: "Estimation (indice)",
              type: "line",
              data: est,
              color: SERIES_1,
              lineStyle: { width: 2, type: "dashed" },
              symbol: "none",
            },
          ]
        : []),
    ];

    chart.setOption({
      grid: { left: 56, right: 12, top: 34, bottom: 44 },
      legend: {
        top: 0,
        left: 0,
        icon: "roundRect",
        itemWidth: 12,
        itemHeight: 3,
        textStyle: { color: INK_SECONDARY, fontSize: 11 },
        data: series.map((s) => (s as { name: string }).name).filter((n) => !n.startsWith("P25")),
      },
      tooltip: {
        trigger: "axis",
        valueFormatter: (v: number | null) => (v == null ? "—" : fmtEur(v)),
        axisPointer: { type: "line", lineStyle: { color: BASELINE } },
      },
      xAxis: {
        type: "category",
        data: axis.map(fmtPeriode),
        axisLine: { lineStyle: { color: BASELINE } },
        axisLabel: { color: INK_MUTED, fontSize: 10, rotate: periodType === "quarter" ? 45 : 0 },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value",
        scale: true,
        splitLine: { lineStyle: { color: GRID } },
        axisLabel: {
          color: INK_MUTED,
          fontSize: 10,
          formatter: (v: number) => fmtInt(v),
        },
      },
      series,
    });
    const onResize = () => chart.resize();
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      chart.dispose();
    };
  }, [points, estimated, depDoc, parentLabel, periodType, typologie]);

  return (
    <aside className="panel">
      <div className="panel-head">
        <div>
          <h2>{doc?.nom ?? nom}</h2>
          <div className="sub">
            {subtitle(level, doc)} · {TYPOLOGY_LABELS[typologie] ?? typologie}
          </div>
        </div>
        <button type="button" className="close" onClick={onClose} aria-label="Fermer">
          ×
        </button>
      </div>

      {status === "loading" && <div className="muted">Chargement…</div>}

      {status === "error" && (
        <div className="note">
          Données indisponibles pour le moment (erreur de chargement). Ce n&apos;est pas une absence
          de données : réessayez.
        </div>
      )}

      {status === "missing" && (
        <div className="note">
          Aucune donnée publiable pour cette zone sur la période couverte : toutes les cellules
          comptent moins de 5&nbsp;ventes et sont supprimées (règle A5). Les ventes existent dans DVF,
          elles ne sont simplement pas publiables à ce niveau d&apos;agrégation.
        </div>
      )}

      {status === "ready" && points.length === 0 && (
        <div className="note">
          Aucune cellule publiable pour cette typologie ici. Essayez «&nbsp;Ensemble&nbsp;», qui agrège
          toutes les typologies et franchit plus souvent le seuil de 5&nbsp;ventes.
        </div>
      )}

      {current && (
        <div className="tiles">
          <div className="tile hero">
            <div className="tile-label">Prix médian · {fmtPeriode(current[0])}</div>
            <div className="tile-value" style={{ color: INK }}>{fmtEur(current[1])}</div>
            {deltaPct != null && (
              <div className={`delta ${deltaPct >= 0 ? "up" : "down"}`}>
                {deltaPct >= 0 ? "▲" : "▼"} {Math.abs(deltaPct).toFixed(1)} % vs {fmtPeriode(prev![0])}
              </div>
            )}
          </div>
          <div className="tile">
            <div className="tile-label">Ventes (n)</div>
            <div className="tile-value small">{fmtInt(current[4])}</div>
            <span className={`badge ${current[5] === "faible" ? "warn" : "ok"}`}>
              {current[5] === "faible" ? "confiance faible (5-10)" : "standard (11+)"}
            </span>
          </div>
          <div className="tile">
            <div className="tile-label">P25 – P75</div>
            <div className="tile-value small">
              {fmtInt(current[2])} – {fmtInt(current[3])} €/m²
            </div>
          </div>
        </div>
      )}

      {commuteLabel && (
        <div className="commute-block">
          <div className="tile-label">Trajet vers {commuteLabel}</div>
          {commute ? (
            <>
              <div className="tile-value small">
                {commute[0]} min porte-à-porte
                <span className="muted">
                  {" "}
                  ({Math.round((commute[0] * 2 * daysOnsite) / 6) / 10} h/semaine)
                </span>
              </div>
              <div className="note" style={{ margin: "4px 0 0" }}>
                Accès en <strong>{commute[1]}</strong> jusqu&apos;à {commute[2]}, puis transports.
                Horaire visé : arrivée avant 9 h un jour de semaine.
              </div>
            </>
          ) : (
            <div className="note" style={{ margin: "4px 0 0" }}>
              Aucun trajet trouvé dans la fenêtre horaire retenue.
            </div>
          )}
        </div>
      )}

      {byTypology.length > 0 && (
        <table className="typ-table">
          <caption>Détail par typologie · {fmtPeriode(shownPeriode)}</caption>
          <thead>
            <tr>
              <th scope="col">Typologie</th>
              <th scope="col">Médiane</th>
              <th scope="col">P25 – P75</th>
              <th scope="col">Ventes</th>
            </tr>
          </thead>
          <tbody>
            {byTypology.map(([t, p]) => (
              <tr key={t} className={t === typologie ? "on" : ""}>
                <th scope="row">{TYPOLOGY_LABELS[t] ?? t}</th>
                <td>{fmtEur(p[1])}</td>
                <td>
                  {fmtInt(p[2])} – {fmtInt(p[3])}
                </td>
                <td>
                  {fmtInt(p[4])}
                  {p[5] === "faible" && <span className="muted"> · faible</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <div ref={chartRef} className="chart" role="img" aria-label="Série temporelle du prix médian" />

      {estimated.length > 0 && (
        <p className="note">
          Les segments en pointillés sont des <strong>estimations</strong> rétropolées par indice
          Notaires-INSEE, jamais des ventes observées.
        </p>
      )}

      {doc?.loyers_m2 && (
        <p className="note">
          Loyer indicatif :{" "}
          {Object.entries(doc.loyers_m2)
            .map(([t, v]) => `${t.replace("_", "-")} ${v} €/m²`)
            .join(" · ")}
          <br />
          <em>Estimations ANIL à partir des données du Groupe SeLoger et de leboncoin.</em>
        </p>
      )}

      <p className="note muted">
        Médianes de ventes notariées DVF, champ « ancien » (VEFA exclu). Cellules de moins de
        5 ventes supprimées ; n affiché systématiquement.
      </p>
    </aside>
  );
}
