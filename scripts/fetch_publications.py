#!/usr/bin/env python3
"""Fetch, classify, and export OpenAlex publications into category JSON files."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "curation.yaml"
OPENALEX_API_BASE = "https://api.openalex.org"
PLACEHOLDER_KEYS = {"", "your_openalex_api_key_here", "CHANGE_ME", "placeholder"}

PEER_REVIEWED_TYPES = {
    "article",
    "review",
    "data-paper",
    "software-paper",
    "conference-paper",
    "book-chapter",
    "book",
    "monograph",
}

PUBLISHED_SOURCE_TYPES = {
    "journal",
    "conference",
    "book series",
    "ebook platform",
}

PREPRINT_HOST_KEYWORDS = (
    "arxiv",
    "biorxiv",
    "medrxiv",
    "chemrxiv",
    "research square",
    "preprints.org",
    "osf preprints",
    "ssrn",
    "techrxiv",
    "authorea",
)

DATASET_HOST_KEYWORDS = (
    "figshare",
    "dryad",
    "rodare",
    "mdc repository",
    "dataverse",
    "pangaea",
    "mendeley data",
)


def load_dotenv_if_present(env_path: Path) -> None:
    """Load simple KEY=VALUE lines from .env if present (without overriding env)."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def get_api_key() -> str | None:
    """Return configured OpenAlex API key, or None if unset/placeholder."""
    key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if key in PLACEHOLDER_KEYS:
        return None
    return key


def normalize_openalex_id(raw_id: str) -> str:
    """Normalize an OpenAlex ID to its short form (e.g., W12345 or A12345)."""
    return raw_id.strip().rstrip("/").split("/")[-1].upper()


def normalize_doi(doi: str) -> str:
    """Normalize a DOI string to bare 10.xxxx/... form."""
    cleaned = doi.strip()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "DOI:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    return cleaned.strip()


def request_json(
    session: requests.Session,
    url: str,
    params: dict[str, Any] | None = None,
    api_key: str | None = None,
    max_retries: int = 4,
) -> dict[str, Any]:
    """Perform a GET request to OpenAlex with retry/backoff on transient errors."""
    query = dict(params or {})
    if api_key:
        query["api_key"] = api_key

    for attempt in range(max_retries):
        resp = session.get(url, params=query, timeout=30)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
            wait_s = 2 ** (attempt + 1)
            print(
                f"OpenAlex returned HTTP {resp.status_code}; retrying in {wait_s}s...",
                file=sys.stderr,
            )
            time.sleep(wait_s)
            continue
        resp.raise_for_status()

    raise RuntimeError(f"Failed to fetch {url} after {max_retries} attempts")


def fetch_works_by_filter(
    session: requests.Session,
    filter_expr: str,
    api_key: str | None,
) -> list[dict[str, Any]]:
    """Fetch all works matching an OpenAlex filter expression."""
    url = f"{OPENALEX_API_BASE}/works"
    results: list[dict[str, Any]] = []

    if api_key:
        cursor = "*"
        while cursor:
            data = request_json(
                session,
                url,
                params={"filter": filter_expr, "per-page": 200, "cursor": cursor},
                api_key=api_key,
            )
            batch = data.get("results") or []
            results.extend(batch)
            next_cursor = (data.get("meta") or {}).get("next_cursor")
            if not batch or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
    else:
        data = request_json(
            session,
            url,
            params={"filter": filter_expr, "per-page": 200},
            api_key=None,
        )
        results = data.get("results") or []
        total_count = (data.get("meta") or {}).get("count", len(results))
        if total_count > len(results):
            print(
                f"WARNING: Query '{filter_expr}' has {total_count} works, but only "
                f"{len(results)} were fetched because OPENALEX_API_KEY is not set "
                "(cursor pagination requires a free API key).",
                file=sys.stderr,
            )

    return results


def fetch_work_by_doi(
    session: requests.Session,
    doi: str,
    api_key: str | None,
) -> dict[str, Any] | None:
    """Fetch a single OpenAlex work by DOI."""
    bare_doi = normalize_doi(doi)
    encoded = quote(f"https://doi.org/{bare_doi}", safe="")
    url = f"{OPENALEX_API_BASE}/works/{encoded}"
    try:
        return request_json(session, url, api_key=api_key)
    except requests.HTTPError as exc:
        print(f"WARNING: Could not fetch extra DOI '{bare_doi}': {exc}", file=sys.stderr)
        return None


def has_published_venue(work: dict[str, Any]) -> bool:
    """Return True if any location of the work is a journal, conference, or book venue."""
    locations: list[dict[str, Any]] = []
    if work.get("primary_location"):
        locations.append(work["primary_location"])
    locations.extend(work.get("locations") or [])

    for loc in locations:
        source = (loc or {}).get("source") or {}
        if source.get("type") in PUBLISHED_SOURCE_TYPES:
            return True
    return False


def primary_source_name(work: dict[str, Any]) -> str:
    """Return lowercased display_name of the primary location source, if any."""
    source = ((work.get("primary_location") or {}).get("source") or {})
    return (source.get("display_name") or "").lower()


def classify_work(work: dict[str, Any], overrides: dict[str, str]) -> str:
    """Classify an OpenAlex work into one of the configured publication categories."""
    short_id = normalize_openalex_id(work.get("id", ""))
    if short_id in overrides:
        return overrides[short_id]

    work_type = (work.get("type") or "").lower()
    source_name = primary_source_name(work)

    if work_type == "software":
        return "code_releases"

    if work_type == "dataset":
        return "datasets"

    if work_type == "preprint":
        return "preprints"

    if work_type in PEER_REVIEWED_TYPES:
        if any(k in source_name for k in PREPRINT_HOST_KEYWORDS) and not has_published_venue(work):
            return "preprints"
        if has_published_venue(work):
            return "peer_reviewed"
        # Repository-only item marked as article (often a preprint or repository duplicate)
        return "other"

    if any(k in source_name for k in PREPRINT_HOST_KEYWORDS):
        return "preprints"

    if any(k in source_name for k in DATASET_HOST_KEYWORDS):
        return "datasets"

    return "other"


def sort_works(works: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort works deterministically by publication_date descending, then OpenAlex ID."""
    return sorted(
        works,
        key=lambda w: (
            w.get("publication_date") or f"{w.get('publication_year') or 0:04d}-00-00",
            w.get("id") or "",
        ),
        reverse=True,
    )


def detect_duplicate_titles(
    buckets: dict[str, list[dict[str, Any]]],
    categories: tuple[str, ...] = ("peer_reviewed", "preprints", "other"),
) -> list[dict[str, Any]]:
    """Flag works sharing an identical normalized title across core categories."""
    by_title: dict[str, list[dict[str, str]]] = {}
    for cat in categories:
        for work in buckets.get(cat) or []:
            title = work.get("title") or ""
            norm = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
            if not norm:
                continue
            by_title.setdefault(norm, []).append(
                {
                    "id": normalize_openalex_id(work.get("id", "")),
                    "category": cat,
                    "type": work.get("type") or "",
                    "year": str(work.get("publication_year") or ""),
                    "title": title,
                }
            )
    return [
        {"title": items[0]["title"], "works": items}
        for items in by_title.values()
        if len(items) > 1
    ]


def format_work_for_target_schema(work: dict[str, Any], category: str) -> dict[str, Any]:
    """Convert an OpenAlex work object into the target 8-field publication schema."""
    title = (work.get("title") or "").strip()
    year = int(work.get("publication_year") or 0)

    author_names: list[str] = []
    for authorship in work.get("authorships") or []:
        name = (
            ((authorship.get("author") or {}).get("display_name"))
            or authorship.get("raw_author_name")
            or ""
        ).strip()
        if name:
            author_names.append(name)
    authors = ", ".join(author_names)

    primary_loc = work.get("primary_location") or {}
    venue = ((primary_loc.get("source") or {}).get("display_name") or "").strip()
    if not venue:
        for loc in work.get("locations") or []:
            cand = ((loc or {}).get("source") or {}).get("display_name") or ""
            if cand.strip():
                venue = cand.strip()
                break

    raw_doi = work.get("doi") or ""
    doi = normalize_doi(raw_doi) if raw_doi else ""

    if doi:
        url = f"https://doi.org/{doi}"
    else:
        url = (
            primary_loc.get("landing_page_url")
            or ((work.get("best_oa_location") or {}).get("landing_page_url"))
            or work.get("id")
            or ""
        )

    best_oa = work.get("best_oa_location") or {}
    pdf = (
        best_oa.get("pdf_url")
        or primary_loc.get("pdf_url")
        or ((work.get("open_access") or {}).get("oa_url"))
        or ""
    )

    oa_type = (work.get("type") or "").lower()
    src_type = ((primary_loc.get("source") or {}).get("type") or "").lower()
    if category == "peer_reviewed":
        if oa_type == "conference-paper" or src_type == "conference":
            item_type = "conference"
        elif oa_type == "book-chapter":
            item_type = "book-chapter"
        elif oa_type == "book":
            item_type = "book"
        else:
            item_type = "journal"
    elif category == "preprints":
        item_type = "preprint"
    elif category == "datasets":
        item_type = "dataset"
    elif category == "code_releases":
        item_type = "software"
    else:
        item_type = oa_type or "other"

    return {
        "title": title,
        "year": year,
        "authors": authors,
        "venue": venue,
        "doi": doi,
        "url": url,
        "type": item_type,
        "pdf": pdf,
    }


def write_json_array_if_changed(path: Path, payload: list[dict[str, Any]]) -> bool:
    """Write a JSON array file only if its contents changed."""
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if existing == payload:
                return False
        except json.JSONDecodeError:
            pass

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return True


def write_category_json(
    path: Path,
    category: str,
    works: list[dict[str, Any]],
) -> bool:
    """Write a category JSON array matching the target 8-field schema if changed."""
    sorted_works = sort_works(works)
    payload = [format_work_for_target_schema(w, category) for w in sorted_works]
    return write_json_array_if_changed(path, payload)


def main() -> int:
    load_dotenv_if_present(REPO_ROOT / ".env")
    config = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))

    author_cfg = config.get("author") or {}
    author_id = normalize_openalex_id(author_cfg["openalex_id"])
    orcid = author_cfg.get("orcid")
    include_orcid = bool(author_cfg.get("include_orcid", False))
    output_dir = REPO_ROOT / (config.get("output_dir") or "data")
    categories: list[str] = config.get("categories") or [
        "peer_reviewed",
        "preprints",
        "datasets",
        "code_releases",
        "other",
    ]
    extra_dois: list[str] = config.get("extra_dois") or []
    exclude_ids = {normalize_openalex_id(i) for i in (config.get("exclude_ids") or [])}
    overrides = {
        normalize_openalex_id(k): v
        for k, v in (config.get("category_overrides") or {}).items()
    }

    for work_id, cat in overrides.items():
        if cat not in categories:
            raise ValueError(
                f"Invalid category override '{cat}' for {work_id}. "
                f"Must be one of: {', '.join(categories)}"
            )

    api_key = get_api_key()
    if not api_key:
        print(
            "INFO: OPENALEX_API_KEY is not set (or still using placeholder). "
            "Running in keyless mode (single page up to 200 works).",
            file=sys.stderr,
        )

    session = requests.Session()
    session.headers.update({"User-Agent": "ay-openalex-sync/0.1"})

    works_by_id: dict[str, dict[str, Any]] = {}

    for work in fetch_works_by_filter(session, f"author.id:{author_id}", api_key):
        short_id = normalize_openalex_id(work["id"])
        works_by_id[short_id] = work

    if include_orcid and orcid:
        for work in fetch_works_by_filter(session, f"author.orcid:{orcid}", api_key):
            short_id = normalize_openalex_id(work["id"])
            works_by_id.setdefault(short_id, work)

    for doi in extra_dois:
        work = fetch_work_by_doi(session, doi, api_key)
        if work and work.get("id"):
            short_id = normalize_openalex_id(work["id"])
            works_by_id[short_id] = work

    # Apply exclusions
    for ex_id in exclude_ids:
        works_by_id.pop(ex_id, None)

    buckets: dict[str, list[dict[str, Any]]] = {cat: [] for cat in categories}
    for work in works_by_id.values():
        cat = classify_work(work, overrides)
        if cat not in buckets:
            cat = "other" if "other" in buckets else categories[-1]
        buckets[cat].append(work)

    checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    changed_files: list[str] = []

    for cat in categories:
        out_path = output_dir / f"{cat}.json"
        if write_category_json(out_path, cat, buckets[cat]):
            changed_files.append(str(out_path.relative_to(REPO_ROOT)))

    # Joint JSON combining peer-reviewed papers and preprints
    joint_tagged = [
        (w, "peer_reviewed") for w in buckets.get("peer_reviewed", [])
    ] + [
        (w, "preprints") for w in buckets.get("preprints", [])
    ]
    joint_tagged.sort(
        key=lambda item: (
            item[0].get("publication_date") or f"{item[0].get('publication_year') or 0:04d}-00-00",
            item[0].get("id") or "",
        ),
        reverse=True,
    )
    joint_payload = [
        format_work_for_target_schema(work, cat) for work, cat in joint_tagged
    ]
    joint_path = output_dir / "publications.json"
    if write_json_array_if_changed(joint_path, joint_payload):
        changed_files.append(str(joint_path.relative_to(REPO_ROOT)))

    summary_path = output_dir / "summary.json"
    previous_updated_at: str | None = None
    if summary_path.is_file():
        try:
            previous_updated_at = json.loads(summary_path.read_text(encoding="utf-8")).get(
                "updated_at"
            )
        except json.JSONDecodeError:
            previous_updated_at = None

    data_updated_at = checked_at if (changed_files or not previous_updated_at) else previous_updated_at
    duplicate_warnings = detect_duplicate_titles(buckets)
    summary_counts = {cat: len(buckets[cat]) for cat in categories}
    summary_payload = {
        "author_id": f"https://openalex.org/{author_id}",
        "orcid": f"https://orcid.org/{orcid}" if orcid else None,
        "total_works": sum(summary_counts.values()),
        "counts_by_category": summary_counts,
        "duplicate_title_warnings": duplicate_warnings,
        "updated_at": data_updated_at,
        "last_checked_at": checked_at,
    }
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(summary_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    readme_path = REPO_ROOT / "README.md"
    if readme_path.is_file():
        status_block = (
            "<!-- sync-status:start -->\n"
            f"- **Last checked:** `{checked_at}`\n"
            f"- **Last data update:** `{data_updated_at}`\n"
            f"- **Total works:** {summary_payload['total_works']} "
            f"(`peer_reviewed`: {summary_counts.get('peer_reviewed', 0)}, "
            f"`preprints`: {summary_counts.get('preprints', 0)}, "
            f"`datasets`: {summary_counts.get('datasets', 0)}, "
            f"`code_releases`: {summary_counts.get('code_releases', 0)}, "
            f"`other`: {summary_counts.get('other', 0)})\n"
            "<!-- sync-status:end -->"
        )
        readme_text = readme_path.read_text(encoding="utf-8")
        updated_readme, n_subs = re.subn(
            r"<!-- sync-status:start -->.*?<!-- sync-status:end -->",
            status_block,
            readme_text,
            flags=re.S,
        )
        if n_subs > 0 and updated_readme != readme_text:
            readme_path.write_text(updated_readme, encoding="utf-8")

    # Print summary for console & GitHub Actions step summary
    lines = [
        "## OpenAlex Publications Sync Summary",
        f"- **Author:** `https://openalex.org/{author_id}`",
        f"- **Total works:** {summary_payload['total_works']}",
        "",
        "| Category | Count | File |",
        "| --- | ---: | --- |",
    ]
    for cat in categories:
        lines.append(f"| `{cat}` | {len(buckets[cat])} | `data/{cat}.json` |")
    lines.append("")
    if changed_files:
        lines.append("**Updated files:** " + ", ".join(f"`{f}`" for f in changed_files))
    else:
        lines.append("**No publication changes detected.**")

    if duplicate_warnings:
        lines.append("")
        lines.append(f"**Duplicate title warnings ({len(duplicate_warnings)}):**")
        for dup in duplicate_warnings:
            ids = ", ".join(f"`{w['id']}` ({w['category']})" for w in dup["works"])
            lines.append(f"- {dup['title']}: {ids}")

    report = "\n".join(lines) + "\n"
    print(report)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(report)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
