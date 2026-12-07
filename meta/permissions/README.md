# Permissions

Written permissions for gated sources live here. Example for ville-ideale (Option A of the
plan): after receiving a written yes, create `ville_ideale.yml`:

```yaml
granted: true
granted_by: "owner name / email"
granted_on: "YYYY-MM-DD"
scope: "aggregate numeric ratings only, no comments, citation required"
evidence: "path or link to the written agreement"
```

Without this file (and `ville_ideale.enabled: true` in config), `ingestion/villeideale.py`
refuses to ingest anything. Generate the request email with:

    uv run python -m pipeline.cli email-template
