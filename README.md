# ay_openalex

Automated weekly pipeline that fetches publications from [OpenAlex](https://openalex.org/authors/a5030425945), classifies them by publication type, and writes separate OpenAlex-formatted JSON files via GitHub Actions.

## Sync Status

<!-- sync-status:start -->
- **Last checked:** `2026-12-22T15:55:27Z`
- **Last data update:** `2026-12-22T15:51:20Z`
- **Total works:** 104 (`peer_reviewed`: 60, `preprints`: 8, `datasets`: 28, `code_releases`: 4, `other`: 4)
<!-- sync-status:end -->

## Output Files

All generated files live in `data/` and follow the OpenAlex list-response format (`{"meta": {...}, "results": [...]}`), where each item in `results` is a full OpenAlex Work JSON object:

| File | Description |
| --- | --- |
| `data/peer_reviewed.json` | Peer-reviewed journal articles, reviews, data papers, software papers, conference papers, books, and book chapters |
| `data/preprints.json` | Preprints (e.g., arXiv, bioRxiv, medRxiv) |
| `data/datasets.json` | Data depositions (e.g., Figshare, RODARE, MDC Repository) |
| `data/code_releases.json` | Software / code archives (e.g., Zenodo software releases) |
| `data/other.json` | Editorials, errata, conference abstracts, peer-review responses, and repository-only duplicates |
| `data/summary.json` | Total and per-category counts with the last-updated timestamp |

## Setup

### 1. Add your OpenAlex API key (GitHub Actions)
1. Get a free API key at <https://openalex.org/settings/api>.
2. In your GitHub repository, go to **Settings → Secrets and variables → Actions → New repository secret**.
3. Create a secret named `OPENALEX_API_KEY` with your key.

The workflow in `.github/workflows/update-publications.yml` runs automatically every Monday at `06:00 UTC` (and can be triggered manually via **Actions → Update OpenAlex Publications → Run workflow**). It only commits when publication data actually changes.

### 2. Run locally
```bash
cp .env.example .env
# Edit .env and replace the placeholder with your OpenAlex API key (optional for <200 works)

python3 -m pip install -r requirements.txt
python3 scripts/fetch_publications.py
```

## Manual Curation & Overrides

Edit `config/curation.yaml` to:
- Add missing DOIs not yet linked to your OpenAlex author profile (`extra_dois`)
- Exclude misattributed or duplicate OpenAlex work IDs (`exclude_ids`)
- Override the assigned category for any specific work ID (`category_overrides`)
