#!/usr/bin/env python3
"""Detect duplicate OpenAlex author profiles and submit curations to consolidate works."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

import requests
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "curation.yaml"
OPENALEX_API_BASE = "https://api.openalex.org"
CURATIONS_URL = "https://user.openalex.org/curations"
PLACEHOLDER_KEYS = {"", "your_openalex_api_key_here", "CHANGE_ME", "placeholder"}
TITLE_TOKENS = {"dr", "phd", "prof", "professor", "md", "msc", "bsc"}


def load_dotenv_if_present(env_path: Path) -> None:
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
    key = os.environ.get("OPENALEX_API_KEY", "").strip()
    return None if key in PLACEHOLDER_KEYS else key


def normalize_id(raw_id: str) -> str:
    return raw_id.strip().rstrip("/").split("/")[-1].upper()


def normalize_orcid(orcid: str | None) -> str | None:
    if not orcid:
        return None
    return orcid.strip().rstrip("/").split("/")[-1]


def is_matching_duplicate_profile(
    author: dict[str, Any],
    main_author_id: str,
    main_orcid: str | None,
    required_tokens: set[str],
    ignore_ids: set[str],
) -> bool:
    """Return True if an author record is a safe duplicate match for the main author."""
    aid = normalize_id(author.get("id", ""))
    if aid == main_author_id or aid in ignore_ids:
        return False

    # Never touch a profile verified with a different ORCID
    cand_orcid = normalize_orcid(author.get("orcid"))
    if cand_orcid and main_orcid and cand_orcid != main_orcid:
        return False

    name = (author.get("display_name") or "").lower()
    tokens = [t for t in re.findall(r"[a-z]+", name) if t not in TITLE_TOKENS]
    return set(tokens) == required_tokens


def fetch_existing_curations(session: requests.Session, api_key: str) -> set[tuple[str, str]]:
    """Return set of (entity_id, target_author_id) for all existing curations."""
    existing: set[tuple[str, str]] = set()
    page = 1
    while True:
        resp = session.get(
            CURATIONS_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            params={"page": page, "per_page": 100},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        for item in data.get("results") or []:
            eid = normalize_id(item.get("entity_id", ""))
            val = normalize_id(str(item.get("value", "")))
            if eid and val:
                existing.add((eid, val))
        meta = data.get("meta") or {}
        if page >= (meta.get("total_pages") or 1):
            break
        page += 1
    return existing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Report duplicates without submitting curations")
    parser.add_argument(
        "--report-file",
        type=Path,
        default=None,
        help="Optional path to write a Markdown report when curations are submitted",
    )
    args = parser.parse_args()

    load_dotenv_if_present(REPO_ROOT / ".env")
    config = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))

    dup_cfg = config.get("duplicate_profile_check") or {}
    if not dup_cfg.get("enabled", True):
        print("Duplicate profile check is disabled in config/curation.yaml.")
        return 0

    api_key = get_api_key()
    if not api_key:
        print(
            "INFO: Skipping duplicate profile consolidation because OPENALEX_API_KEY is not set.",
            file=sys.stderr,
        )
        return 0

    author_cfg = config.get("author") or {}
    main_author_id = normalize_id(author_cfg["openalex_id"])
    main_orcid = normalize_orcid(author_cfg.get("orcid"))
    search_name = dup_cfg.get("search_name", "Artur Yakimovich")
    required_tokens = {
        t.lower()
        for t in (dup_cfg.get("required_name_tokens") or re.findall(r"[a-zA-Z]+", search_name))
    }
    ignore_ids = {normalize_id(i) for i in (dup_cfg.get("ignore_author_ids") or [])}
    auto_curate = bool(dup_cfg.get("auto_curate", True)) and not args.dry_run

    session = requests.Session()
    session.headers.update({"User-Agent": "ay-openalex-sync/0.1"})

    resp = session.get(
        f"{OPENALEX_API_BASE}/authors",
        params={
            "api_key": api_key,
            "filter": f"display_name.search:{search_name}",
            "per-page": 50,
        },
        timeout=30,
    )
    resp.raise_for_status()
    candidates = resp.json().get("results") or []

    dup_profiles = [
        a
        for a in candidates
        if is_matching_duplicate_profile(
            a, main_author_id, main_orcid, required_tokens, ignore_ids
        )
    ]

    existing_curations = fetch_existing_curations(session, api_key)

    submitted: list[dict[str, str]] = []
    skipped_pending: list[dict[str, str]] = []
    found_dry_run: list[dict[str, str]] = []

    for prof in dup_profiles:
        dup_id = normalize_id(prof["id"])
        rw = session.get(
            f"{OPENALEX_API_BASE}/works",
            params={"api_key": api_key, "filter": f"author.id:{dup_id}", "per-page": 200},
            timeout=30,
        )
        rw.raise_for_status()
        works = rw.json().get("results") or []
        for work in works:
            wid = normalize_id(work["id"])
            title = work.get("title") or "(untitled)"
            doi = work.get("doi") or ""
            raw_name = None
            for au in work.get("authorships") or []:
                au_id = normalize_id(((au.get("author") or {}).get("id")) or "")
                if au_id == dup_id:
                    raw_name = au.get("raw_author_name")
                    break
            if not raw_name:
                continue

            if (wid, main_author_id) in existing_curations:
                skipped_pending.append({"work_id": wid, "from_author": dup_id, "title": title})
                continue

            entry = {
                "work_id": wid,
                "from_author": dup_id,
                "raw_author_name": raw_name,
                "title": title,
                "doi": doi,
            }
            if not auto_curate:
                found_dry_run.append(entry)
                continue

            escaped_name = raw_name.replace("\\", "\\\\").replace('"', '\\"')
            payload = {
                "entity": "works",
                "entity_id": f"https://openalex.org/{wid}",
                "property": f'authorships[raw_author_name="{escaped_name}"].author.id',
                "action": "replace",
                "value": f"https://openalex.org/{main_author_id}",
            }
            rc = session.post(
                CURATIONS_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=30,
            )
            rc.raise_for_status()
            cur_id = rc.json().get("id", "")
            entry["curation_id"] = cur_id
            submitted.append(entry)

    lines = ["## Duplicate OpenAlex Profile Check"]
    lines.append(f"- **Main profile:** `https://openalex.org/{main_author_id}`")
    lines.append(
        "- **Matching duplicate profiles checked:** "
        + (", ".join(f"`{normalize_id(p['id'])}`" for p in dup_profiles) or "none")
    )
    if submitted:
        lines.append("")
        lines.append(
            f"Submitted **{len(submitted)}** curation request(s) to move works to `{main_author_id}`:"
        )
        lines.append("")
        lines.append("| Work ID | From Profile | Title | DOI | Curation ID |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in submitted:
            lines.append(
                f"| [{item['work_id']}](https://openalex.org/{item['work_id']}) "
                f"| `{item['from_author']}` | {item['title']} | {item['doi']} | `{item['curation_id']}` |"
            )
        lines.append("")
        lines.append(
            "If any of these works do not belong to you, please remove them from your profile on the OpenAlex website once applied."
        )
    elif found_dry_run:
        lines.append(f"- **Dry run — would move {len(found_dry_run)} work(s):**")
        for item in found_dry_run:
            lines.append(f"  - `{item['work_id']}` (from `{item['from_author']}`): {item['title']}")
    elif skipped_pending:
        lines.append(
            f"- **Already queued/curated:** {len(skipped_pending)} work(s) pending OpenAlex rebuild (no new submissions needed)."
        )
    else:
        lines.append("- **No live works found on duplicate profiles.**")

    report = "\n".join(lines) + "\n"
    print(report)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")

    if args.report_file and submitted:
        args.report_file.parent.mkdir(parents=True, exist_ok=True)
        args.report_file.write_text(report, encoding="utf-8")

    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a", encoding="utf-8") as fh:
            fh.write(f"submitted_count={len(submitted)}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
