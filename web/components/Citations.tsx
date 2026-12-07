"use client";

import { useEffect, useState } from "react";
import { getManifest } from "@/lib/data";

export default function Citations() {
  const [citations, setCitations] = useState<string[]>([]);
  useEffect(() => {
    getManifest().then((m) => setCitations(m?.citations ?? []));
  }, []);
  return (
    <footer className="citations">
      <div>
        {citations.map((c) => (
          <span key={c}>{c}</span>
        ))}
        {/* the basemap is a frontend choice, so its credit lives here, not in the export */}
        <span>Fond de carte : OpenFreeMap, © OpenMapTiles, © contributeurs OpenStreetMap</span>
      </div>
      <div className="muted">
        Projet d&apos;étude · agrégats uniquement, aucune transaction individuelle · règle de
        suppression n&nbsp;&lt;&nbsp;5
      </div>
    </footer>
  );
}
