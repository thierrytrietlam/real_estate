"use client";

import { useEffect, useState } from "react";
import { getBacktest, getSourceState } from "@/lib/data";
import type { SourceState } from "@/lib/types";

interface GateDoc {
  gate?: string;
  passed?: boolean;
  status?: string;
  anchors?: { name: string; status: string; observed_median?: number; expected_median?: number; diff_pct?: number }[];
  [k: string]: unknown;
}

export default function Methodologie() {
  const [gates, setGates] = useState<Record<string, GateDoc | null>>({});
  const [state, setState] = useState<SourceState | null>(null);

  useEffect(() => {
    Promise.all([
      getBacktest("p0"),
      getBacktest("p1"),
      getBacktest("p2"),
      getBacktest("p3"),
      getSourceState(),
    ]).then(([p0, p1, p2, p3, st]) => {
      setGates({
        p0: p0 as GateDoc | null,
        p1: p1 as GateDoc | null,
        p2: p2 as GateDoc | null,
        p3: p3 as GateDoc | null,
      });
      setState(st);
    });
  }, []);

  return (
    <article className="prose">
      <h1>Méthodologie</h1>

      <h2>Source et champ</h2>
      <p>
        Les prix affichés sont des <strong>médianes de ventes notariées</strong> issues de DVF
        (Demandes de valeurs foncières, DGFiP, géolocalisation Etalab), champ «&nbsp;ancien&nbsp;»&nbsp;:
        mutations de type «&nbsp;Vente&nbsp;» uniquement, VEFA exclue (la TVA de 20&nbsp;% du neuf fausse les
        médianes). Les départements 57, 67, 68 et Mayotte relèvent du Livre foncier et sont absents
        de DVF&nbsp;: ceux que la carte couvre apparaissent en gris, jamais à zéro, et la légende ne
        mentionne que ceux-là. La publication officielle couvre une
        fenêtre glissante de 5 ans&nbsp;; chaque nouvelle publication est archivée pour approfondir
        l&apos;historique au fil du temps.
      </p>

      <h2>Règle «&nbsp;un logement par mutation&nbsp;»</h2>
      <p>
        Une mutation DVF peut contenir plusieurs lignes (lots, parcelles, dépendances). Ne sont
        retenues que les mutations contenant <strong>exactement un</strong> local Maison ou
        Appartement&nbsp;; les dépendances attachées sont tolérées mais leur surface n&apos;entre jamais
        dans le diviseur&nbsp;; les ventes en bloc, les mutations multi-communes et celles incluant un
        local commercial sont écartées. Prix au m² = valeur foncière / surface réelle bâtie du
        logement unique. Pour une maison, le terrain attaché fait partie du prix (propre à DVF).
      </p>

      <h2>Valeurs aberrantes, en trois couches</h2>
      <ol>
        <li>Bornes de bon sens&nbsp;: prix ≥ 10&nbsp;000&nbsp;€, surface 9-600&nbsp;m², prix/m² 100-100&nbsp;000&nbsp;€ (plafond identique aux Statistiques DVF officielles).</li>
        <li>Écrêtage P1-P99 par département, année et type de bien (appliqué aux groupes d&apos;au moins 50 ventes).</li>
        <li>Publication de la <strong>médiane</strong> avec P25/P75, jamais de moyenne.</li>
      </ol>

      <h2>Typologies et confiance</h2>
      <p>
        Studio, T2, T3, T4, T5+ d&apos;après le nombre de pièces principales&nbsp;; 0 ou inconnu reste dans
        «&nbsp;ensemble&nbsp;». Cellules de <strong>moins de 5 ventes&nbsp;: supprimées</strong>&nbsp;;
        5-10&nbsp;: confiance faible&nbsp;; 11+&nbsp;: standard. n est affiché à côté de chaque chiffre.
      </p>

      <h2>Estimations rétropolées (à venir, phase 2)</h2>
      <p>
        L&apos;historique antérieur aux années mesurées sera reconstruit en chaînant l&apos;indice
        Notaires-INSEE le plus fin disponible (département &gt; région/agglomération &gt; province &gt;
        national). Ces valeurs porteront <code>is_estimated</code>, seront tracées en pointillés et ne
        seront jamais présentées comme des ventes observées. Les indices sont hédoniques à qualité
        constante alors que nos médianes sont brutes&nbsp;: le biais de composition et la rupture de
        série T3&nbsp;2022 sont assumés et documentés ici.
      </p>

      <h2>Portes de validation (backtests, bloquantes en CI)</h2>
      <table>
        <thead>
          <tr><th>Porte</th><th>Contenu</th><th>Résultat</th></tr>
        </thead>
        <tbody>
          <tr>
            <td>P0</td>
            <td>
              Régression de volume : entrepôt non vide, et aucun compte clé en baisse de plus de
              10 % par rapport à la référence acceptée, à périmètre égal
            </td>
            <td>{fmtGate(gates.p0)}</td>
          </tr>
          <tr>
            <td>P1</td>
            <td>Cohérence interne vs Statistiques DVF officielles (communes ≥ 30 ventes, écart ≤ 3 %)</td>
            <td>{fmtGate(gates.p1)}</td>
          </tr>
          <tr>
            <td>P2</td>
            <td>Ancrages publiés (Versailles, Paris)</td>
            <td>{fmtGate(gates.p2)}</td>
          </tr>
          <tr>
            <td>P3</td>
            <td>Rétropolation en aveugle (erreur médiane par taille de commune)</td>
            <td>{fmtGate(gates.p3)}</td>
          </tr>
        </tbody>
      </table>
      {gates.p2?.anchors && (
        <ul>
          {gates.p2.anchors.map((a) => (
            <li key={a.name}>
              <code>{a.name}</code> : {a.status}
              {a.observed_median != null && a.expected_median != null && (
                <> — observé {a.observed_median} vs attendu {a.expected_median} (écart {a.diff_pct} %)</>
              )}
            </li>
          ))}
        </ul>
      )}

      <h2>Temps de trajet domicile-travail</h2>
      <p>
        Les temps affichés sont des durées <strong>porte-à-porte</strong> pour une arrivée avant
        9 h un jour de semaine ordinaire, calculées sur les <strong>horaires réels</strong> (GTFS
        SNCF et Île-de-France Mobilités publiés sur transport.data.gouv.fr), pas sur une distance.
        Un unique parcours <em>Connection Scan</em> remonte le temps depuis le lieu de travail et
        donne, en une passe, l&apos;heure de départ la plus tardive possible depuis chaque arrêt de
        France.
      </p>
      <p>
        L&apos;accès depuis la commune retient le meilleur des trois modes : marche (≤ 1,6 km),
        vélo (≤ 5 km) ou <strong>voiture jusqu&apos;à une gare</strong> (≤ 30 km à 32 km/h + 10 min
        de stationnement, uniquement vers des arrêts ferroviaires et jamais directement au bureau).
        Les correspondances exigent 3 minutes à pied ; rester dans le même train n&apos;en demande
        aucune. Les réseaux d&apos;opérateurs différents sont raccordés par des cheminements
        piétons de moins de 450 m.
      </p>
      <p>
        Limites assumées : horaires théoriques (ni perturbations, ni affluence, ni tarifs),
        correspondances à pied non chaînées, et couverture hors Île-de-France limitée aux gares
        du réseau SNCF. «&nbsp;Non desservi&nbsp;» signifie «&nbsp;absent des horaires chargés
        ici&nbsp;», pas «&nbsp;sans transport&nbsp;».
      </p>

      <h2>Ce que la plateforme ne fait pas</h2>
      <ul>
        <li>Aucun scraping de portails d&apos;annonces (bases protégées, Cass. 2022-10-05 n° 21-16.307)&nbsp;: les prix d&apos;affichage n&apos;arriveront que par une API d&apos;agrégateur sous licence (phase 3).</li>
        <li>Aucune page de transaction individuelle&nbsp;: agrégats uniquement (Licence Ouverte, pas de réidentification).</li>
        <li>ville-ideale.fr n&apos;est pas collecté (robots.txt)&nbsp;: la couche qualité de vie sera reconstruite à partir de données ouvertes (BPE INSEE, SSMSI).</li>
      </ul>

      <h2>Fraîcheur des sources</h2>
      <ul>
        {state &&
          Object.entries(state).map(([k, v]) => (
            <li key={k}>
              <code>{k}</code> : {String(v.status)} · {v.rows ? `${v.rows.toLocaleString("fr-FR")} lignes ·` : ""}{" "}
              maj {v.last_update_utc?.slice(0, 10) ?? "?"}
            </li>
          ))}
      </ul>
    </article>
  );
}

function fmtGate(g: GateDoc | null | undefined): string {
  if (!g) return "non exécutée";
  if (g.status === "NOT_RUN") return "non exécutée";
  return g.passed ? "PASS" : "FAIL";
}
