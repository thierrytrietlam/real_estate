"use client";

import { useEffect, useState } from "react";
import { getSourceState } from "@/lib/data";
import type { SourceState } from "@/lib/types";

export default function FreshnessBadge() {
  const [state, setState] = useState<SourceState | null>(null);
  useEffect(() => {
    getSourceState().then(setState);
  }, []);
  const dvf = state?.dvf;
  if (!dvf) return null;
  const date = dvf.last_update_utc?.slice(0, 10) ?? "";
  return (
    <span className="freshness" title={`Statut: ${dvf.status ?? "?"} · ${dvf.rows?.toLocaleString("fr-FR") ?? "?"} lignes`}>
      DVF jusqu&apos;à {dvf.period_end ?? "?"} · maj {date}
    </span>
  );
}
