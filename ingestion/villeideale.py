"""ville-ideale.fr module. DISABLED BY DEFAULT, permission gated (plan sections 1.3 and 10).

Why there is no scraper here:
* the site publishes ROBOTS_DISALLOWED (checked live 2026-08-06);
* CNIL guidance excludes collecting from sites that oppose scraping via robots.txt or terms;
* French case law penalizes extraction against terms of use (Weezevent, Penal Code art. 323-3)
  and upholds the sui generis database right (Leboncoin, Cour de cassation 2022);
* user comments carry copyright and personal data on top.

The only clean route to these subjective ratings is Option A: written permission from the
owner. This module therefore ships two things only:
1. the permission-request email template (French), ready to send;
2. an ingest() for a CSV the owner would export, aggregates only, never comments,
   which refuses to run unless the permission file says granted: true.

The default quality-of-life layer is Option B (open data), see quality_of_life.py.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import yaml

from ingestion.common import REPO_ROOT, Config, Paths, log, update_source_state

AGGREGATE_COLUMNS = [
    "code_insee",
    "ville",
    "note_globale",
    "environnement",
    "transports",
    "commerces",
    "securite",
    "sante",
    "sports_loisirs",
    "culture",
    "enseignement",
    "qualite_vie",
    "nb_avis",
]


class PermissionMissing(RuntimeError):
    pass


def _permission_granted(cfg: Config) -> bool:
    pfile = Path(cfg.ville_ideale.permission_file)
    if not pfile.is_absolute():
        pfile = REPO_ROOT / pfile
    if not pfile.exists():
        return False
    doc = yaml.safe_load(pfile.read_text(encoding="utf-8")) or {}
    return doc.get("granted") is True


def email_template() -> str:
    return """Objet : Demande d'autorisation de reutilisation de donnees agregees (projet d'etude non commercial)

Bonjour,

Je developpe, dans un cadre d'etude personnel et non commercial, une plateforme de suivi des prix
immobiliers a partir des donnees ouvertes officielles (DVF, INSEE). Je souhaiterais y ajouter, a titre
de contexte, les notes moyennes par ville publiees sur ville-ideale.fr.

Ma demande porte exclusivement sur :
* les notes numeriques agregees par ville (les 9 criteres, la note globale, le nombre d'avis) ;
* jamais le texte des commentaires ;
* avec citation systematique de ville-ideale.fr comme source, et lien vers vos pages.

Accepteriez vous soit un export CSV ponctuel, soit une autorisation ecrite de collecte a un rythme
que vous fixeriez ? Je m'engage a cesser toute utilisation sur simple demande de votre part.

Merci pour votre travail et votre reponse,
Cordialement
"""


def ingest(cfg: Config, paths: Paths, csv_path: str) -> int:
    """Load an owner-provided export. Refuses without written permission (granted: true)."""
    if not cfg.ville_ideale.enabled or not _permission_granted(cfg):
        raise PermissionMissing(
            "ville-ideale ingestion is disabled. Obtain WRITTEN permission first (Option A), "
            f"then record it in {cfg.ville_ideale.permission_file} with granted: true. "
            "Use email_template() to ask. No scraper exists in this repo by design."
        )
    df = pd.read_csv(csv_path, dtype={"code_insee": str})
    forbidden = [c for c in df.columns if "comment" in c.lower() or "avis_texte" in c.lower()]
    if forbidden:
        raise ValueError(f"aggregates only: refuse columns {forbidden} (comments are never ingested)")
    keep = [c for c in AGGREGATE_COLUMNS if c in df.columns]
    if "code_insee" not in keep:
        raise ValueError("export must contain code_insee")
    out_dir = paths.stage / "ville_ideale"
    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.register("v", df[keep])
    con.execute(f"copy (select * from v) to '{(out_dir / 'ville_ideale.parquet').as_posix()}' (format parquet)")
    update_source_state(
        paths, "ville_ideale",
        status="loaded_with_permission", rows=len(df), citation=cfg.ville_ideale.citation,
    )
    log.info("ville_ideale: %d cities ingested under written permission", len(df))
    return len(df)
