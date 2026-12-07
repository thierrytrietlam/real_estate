const nf = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 0 });

export const fmtEur = (v: number | null | undefined) =>
  v == null ? "—" : `${nf.format(Math.round(v))} €/m²`;

export const fmtInt = (v: number | null | undefined) => (v == null ? "—" : nf.format(v));

export const fmtPeriode = (p: string) => p.replace("-Q", " T");

/** "RER A", "TER Normandie" (not "TER · TER Normandie"), "6 · Remplacement Métro 6" */
export const fmtLine = (ligne: string, nom?: string) =>
  !nom || nom === ligne ? ligne : nom.startsWith(ligne) ? nom : `${ligne} · ${nom}`;
