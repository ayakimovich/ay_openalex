# ay_openalex

Automated weekly pipeline that fetches publications from [OpenAlex](https://openalex.org/authors/a5030425945), classifies them by publication type, and writes separate OpenAlex-formatted JSON files via GitHub Actions.

## Sync Status

<!-- sync-status:start -->
- **Last checked:** `2026-12-23T14:44:45Z`
- **Last data update:** `2026-12-23T14:44:45Z`
- **Total works:** 104 (`peer_reviewed`: 60, `preprints`: 8, `datasets`: 28, `code_releases`: 4, `other`: 4)
<!-- sync-status:end -->

## Output Files

All generated files live in `data/`. Each category file is a JSON array of publication objects with the schema `{title, year, authors, venue, doi, url, type, pdf}`:

| File | Description | Raw JSON URL |
| --- | --- | --- |
| `data/publications.json` | Joint list of peer-reviewed papers and preprints | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/publications.json |
| `data/peer_reviewed.json` | Peer-reviewed journal articles, reviews, data papers, software papers, conference papers, books, and book chapters | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/peer_reviewed.json |
| `data/preprints.json` | Preprints (e.g., arXiv, bioRxiv, medRxiv) | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/preprints.json |
| `data/datasets.json` | Data depositions (e.g., Figshare, RODARE, MDC Repository) | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/datasets.json |
| `data/code_releases.json` | Software / code archives (e.g., Zenodo software releases) | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/code_releases.json |
| `data/other.json` | Errata, conference abstracts, and peer-review responses | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/other.json |
| `data/summary.json` | Total and per-category counts with sync timestamps | https://raw.githubusercontent.com/ayakimovich/ay_openalex/main/data/summary.json |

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
- Configure automated duplicate author profile consolidation (`duplicate_profile_check`). When new works are found on split `"Artur Yakimovich"` profiles, `scripts/consolidate_profiles.py` submits OpenAlex Curation API requests to move them to `A5030425945` and opens a GitHub Issue so you can review or remove any false positive on the OpenAlex website.
