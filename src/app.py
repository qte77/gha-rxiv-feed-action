"""Main entry point for the rxiv-feed action.

Dispatches by ``SERVER`` env var to a per-server fetcher. arxiv is the
default. All side-effects (env reads, filesystem, network) live inside
``main()`` or the ``_run_*`` helpers — never at module level — so
``import src.app`` is cheap and test-safe.
"""

import json
import sys
from datetime import date, timedelta
from os import getenv

from src.fetchers.arxiv import (
    build_date_query,
    build_search_query,
    get_parsed_output,
    get_total_results,
    scan_page,
)
from src.fetchers.arxiv_citations import enrich_row, get_citations
from src.fetchers.biorxiv import (
    build_date_range,
    next_cursor,
    parse_biorxiv_json,
    prune_existing_csvs,
)
from src.fetchers.common import (
    filter_new_rows,
    get_api_response,
    load_all_existing_ids,
    rename_arxiv_columns,
    seed_week_stub,
    write_file,
)
from src.fetchers.osf import build_osf_url, parse_osf_json
from src.validation import validate_env

_BIORXIV_HEADER = ["Date", "ISOWeek", "DOI", "Version", "Category", "Title", "Authors", "Abstract"]
_ARXIV_HEADER = [
    "Date",
    "ISOWeek",
    "Updated",
    "DOI",
    "Version",
    "Title",
    "Category",
    "Authors",
    "Abstract",
]
_OSF_SERVERS = frozenset({"psyarxiv", "socarxiv"})
_ARXIV_CITATIONS_HEADER = ["Citations", "References", "InfluentialCitations"]

# action.yaml commits the saved rows on this code, then fails the job. Not 1 or 2:
# Python uses those for crashes and usage errors, which must not reach the commit step.
EXIT_INCOMPLETE = 3


class IncompleteFetchError(Exception):
    """The API failed partway; the rows fetched before that are already written."""


def _incomplete(server: str, window: str, cause: RuntimeError) -> IncompleteFetchError:
    """Name the inputs that fetch the missing papers again."""
    return IncompleteFetchError(
        f"{server} papers are missing. Run again with SERVER={server} {window} to fetch them. "
        f"Cause: {cause}"
    )


def _run_biorxiv(
    server: str,
    out_dir: str,
    days: int,
    categories: set,
    date_from: str = "",
    date_to: str = "",
    include_citations: bool = False,
    api_key: str = "",
) -> None:
    """Fetch bioRxiv / medRxiv weekly stats and write per-week CSVs.

    Raises ``IncompleteFetchError`` after writing what it has if the API failed.
    """
    pruned = prune_existing_csvs(out_dir, categories)
    if pruned:
        print(f"Pruned {pruned} rows outside CATEGORIES from {out_dir}")
    existing_ids = load_all_existing_ids(out_dir)
    print(f"Loaded {len(existing_ids)} existing paper IDs from {out_dir}")

    base_url = f"https://api.biorxiv.org/details/{server}"
    start_date, end_date = build_date_range(
        days, date_from=date_from or None, date_to=date_to or None
    )
    print(f"Fetching {server} from {start_date} to {end_date}")
    cursor = 0
    all_weeks: dict = {}
    error: RuntimeError | None = None

    while True:
        url = f"{base_url}/{start_date}/{end_date}/{cursor}/json"
        try:
            data = get_api_response(url)
        except RuntimeError as e:
            print(f"API error at cursor={cursor}, stopping: {e}")
            error = e
            break
        payload = json.loads(data)
        weekly = parse_biorxiv_json(data, categories)
        for week, rows in weekly.items():
            all_weeks.setdefault(week, []).extend(rows)
        nxt = next_cursor(payload.get("messages", []), cursor)
        if nxt is None:
            break
        cursor = nxt

    header = _BIORXIV_HEADER + (_ARXIV_CITATIONS_HEADER if include_citations else [])
    for (year, week), rows in all_weeks.items():
        new_rows = filter_new_rows(rows, existing_ids)
        if new_rows:
            if include_citations:
                new_rows = [
                    enrich_row(row, get_citations(f"DOI:{row[2]}", api_key=api_key))
                    for row in new_rows
                ]
            year_dir = f"{out_dir}/{year}"
            write_file(new_rows, str(week), year_dir, header)
            existing_ids.update((row[2], str(row[3])) for row in new_rows)
            print(f"Wrote {year}/week {week}: {len(new_rows)} new papers")
    if error:
        raise _incomplete(server, f"DATE_FROM={start_date} DATE_TO={end_date}", error) from error


def _run_osf(
    provider: str,
    out_dir: str,
    days: int,
    categories: set,
    date_from: str = "",
    date_to: str = "",
) -> None:
    """Fetch an OSF-hosted preprint server (psyArXiv, SocArxiv) and write per-week CSVs.

    Raises ``IncompleteFetchError`` after writing what it has if the API failed.
    """
    existing_ids = load_all_existing_ids(out_dir)
    print(f"Loaded {len(existing_ids)} existing paper IDs from {out_dir}")

    start_date, end_date = build_date_range(
        days, date_from=date_from or None, date_to=date_to or None
    )
    print(f"Fetching {provider} from {start_date} to {end_date}")
    url: str | None = build_osf_url(provider, start_date, end_date)
    all_weeks: dict = {}
    error: RuntimeError | None = None

    while url:
        try:
            data = get_api_response(url)
        except RuntimeError as e:
            print(f"API error at {url}, stopping: {e}")
            error = e
            break
        weekly, url = parse_osf_json(data, categories)
        for week, rows in weekly.items():
            all_weeks.setdefault(week, []).extend(rows)

    for (year, week), rows in all_weeks.items():
        new_rows = filter_new_rows(rows, existing_ids)
        if new_rows:
            write_file(new_rows, str(week), f"{out_dir}/{year}", _BIORXIV_HEADER)
            existing_ids.update((row[2], str(row[3])) for row in new_rows)
            print(f"Wrote {year}/week {week}: {len(new_rows)} new papers")
    if error:
        window = f"DATE_FROM={start_date} DATE_TO={end_date}"
        raise _incomplete(provider, window, error) from error


def _warn_arxiv_gaps(total: int, fetch_limit: int, older: bool) -> None:
    """Put a possible gap that does not fail the job on the run page."""
    if total == 0:
        print(
            "::warning title=arXiv returned no results::arXiv reports 0 results. "
            "If TOPICS should match papers, run again."
        )
    if total > fetch_limit and not older:
        print(
            f"::warning title=arXiv page cap reached::Fetched {fetch_limit} of {total} results. "
            "Raise MAX_PAGES or narrow DATE_FROM/DATE_TO to fetch the rest."
        )


def _arxiv_paginate(
    base_url: str,
    search_query: str,
    page_size: int,
    max_pages: int,
    allowed: set,
    effective_max_age: int | None,
) -> tuple[dict, RuntimeError | None]:
    """Paginate arXiv API, return (weekly dict of parsed rows, API error if one cut it short).

    An empty page before the reported total is an API error. A total of 0 and
    papers left beyond the page cap print a ``::warning::``.
    """
    probe_url = f"{base_url}search_query={search_query}&start=0&max_results=1&sortBy=submittedDate"
    try:
        total = get_total_results(get_api_response(probe_url))
    except RuntimeError as e:
        return {}, e
    fetch_limit = min(total, max_pages * page_size)
    print(f"arXiv reports {total} total results. Fetching up to {fetch_limit}.")

    out: dict = {}
    start = 0
    older = False  # reached papers older than the rolling window
    while start < fetch_limit:
        page_url = (
            f"{base_url}search_query={search_query}"
            f"&start={start}&max_results={page_size}&sortBy=submittedDate"
        )
        try:
            page = get_api_response(page_url)
        except RuntimeError as e:
            return out, e
        count, older = scan_page(page, effective_max_age)
        if not count:
            return out, RuntimeError(f"arXiv sent an empty page at start={start} of {total}")
        weekly = get_parsed_output(page, allowed_categories=allowed, max_age_days=effective_max_age)
        if older and not weekly:
            print(f"No matching papers on page starting at {start}. Stopping.")
            break
        for key, rows in weekly.items():
            out.setdefault(key, []).extend(rows)
        start += page_size
    _warn_arxiv_gaps(total, fetch_limit, older)
    return out, None


def _arxiv_window(date_from: str, date_to: str, max_age_days: int) -> str:
    """Name the DATE_FROM/DATE_TO inputs that fetch this run's whole window again."""
    today = date.today()
    if date_from:
        return f"DATE_FROM={date_from} DATE_TO={date_to or today}"
    # One extra day: a paper counts as N days old until it turns N + 1.
    return f"DATE_FROM={today - timedelta(days=max_age_days + 1)} DATE_TO={today}"


def _run_arxiv(
    out_dir: str,
    topics: str,
    include_citations: bool,
    max_age_days: int,
    date_from: str,
    date_to: str,
    page_size: int,
    max_pages: int,
    api_key: str = "",
) -> None:
    """Fetch arXiv stats by topic, optionally enrich with citation counts.

    Raises ``IncompleteFetchError`` after writing what it has if the API failed.
    """
    import re

    allowed = set(re.findall(r"cat:([a-zA-Z\-]+\.[A-Z]+)", topics))
    print(f"Allowed categories: {sorted(allowed)}")

    date_query = build_date_query(date_from=date_from or None, date_to=date_to or None)
    effective_max_age = None if date_query else max_age_days
    search_query = build_search_query(topics, date_query)

    existing_ids = load_all_existing_ids(out_dir, dedup_cols=(3, 4))
    print(f"Loaded {len(existing_ids)} existing paper IDs from {out_dir}")

    base_url = "https://export.arxiv.org/api/query?"
    header = _ARXIV_HEADER + (_ARXIV_CITATIONS_HEADER if include_citations else [])

    all_weeks, error = _arxiv_paginate(
        base_url, search_query, page_size, max_pages, allowed, effective_max_age
    )

    total_new = 0
    for (year, week), rows in all_weeks.items():
        new_rows = filter_new_rows(rows, existing_ids, dedup_cols=(3, 4))
        if not new_rows:
            continue
        if include_citations:
            new_rows = [
                enrich_row(row, get_citations(f"ARXIV:{row[3]}", api_key=api_key))
                for row in new_rows
            ]
        year_dir = f"{out_dir}/{year}"
        # A pre-v0.4.0 header is not a prefix of the current one, so it would not be widened (#297).
        rename_arxiv_columns(f"{year_dir}/{week}.csv")
        write_file(new_rows, str(week), year_dir, header, dedup_cols=(3, 4))
        existing_ids.update((row[3], str(row[4])) for row in new_rows)
        total_new += len(new_rows)
        print(f"Wrote {year}/week {week}: {len(new_rows)} new papers")
    print(f"Done. {total_new} new papers written.")
    if error:
        window = _arxiv_window(date_from, date_to, max_age_days)
        raise _incomplete("arxiv", window, error) from error


_ENV_KEYS = (
    "OUT_DIR",
    "SERVER",
    "DAYS",
    "CATEGORIES",
    "TOPICS",
    "INCLUDE_CITATIONS",
    "MAX_AGE_DAYS",
    "DATE_FROM",
    "DATE_TO",
    "PAGE_SIZE",
    "MAX_PAGES",
    "SEED_ONLY",
)


def main() -> None:
    """Read env, validate, dispatch to the per-server runner."""
    # Only include set vars in the env dict. validate_env treats absence as
    # "use the default"; empty strings as malformed.
    env = {k: v for k in _ENV_KEYS if (v := getenv(k)) is not None}
    validate_env(env)

    server = env.get("SERVER") or "arxiv"
    out_dir = env.get("OUT_DIR") or "./data/arxiv"
    include_citations = env.get("INCLUDE_CITATIONS", "false").lower() == "true"
    api_key = getenv("SEMANTIC_SCHOLAR_API_KEY") or ""

    if env.get("SEED_ONLY") == "true":
        header = _ARXIV_HEADER if server == "arxiv" else _BIORXIV_HEADER
        if seed_week_stub(out_dir, header):
            print(f"Seeded header-only CSV for the current ISO week in {out_dir}")
        return

    if server == "arxiv":
        _run_arxiv(
            out_dir=out_dir,
            topics=env.get("TOPICS")
            or "cat:cs.CV+OR+cat:cs.LG+OR+cat:cs.CL+OR+cat:cs.AI+OR+cat:cs.NE+OR+cat:cs.RO",
            include_citations=include_citations,
            max_age_days=int(env.get("MAX_AGE_DAYS") or "7"),
            date_from=env.get("DATE_FROM", ""),
            date_to=env.get("DATE_TO", ""),
            page_size=int(env.get("PAGE_SIZE") or "1000"),
            max_pages=int(env.get("MAX_PAGES") or "5"),
            api_key=api_key,
        )
    elif server in _OSF_SERVERS:
        _run_osf(
            provider=server,
            out_dir=out_dir,
            days=int(env.get("DAYS") or "1"),
            categories={c.strip() for c in env.get("CATEGORIES", "").split(",") if c.strip()},
            date_from=env.get("DATE_FROM", ""),
            date_to=env.get("DATE_TO", ""),
        )
    else:
        _run_biorxiv(
            server=server,
            out_dir=out_dir,
            days=int(env.get("DAYS") or "1"),
            categories={c.strip() for c in env.get("CATEGORIES", "").split(",") if c.strip()},
            date_from=env.get("DATE_FROM", ""),
            date_to=env.get("DATE_TO", ""),
            include_citations=include_citations,
            api_key=api_key,
        )


def cli() -> int:
    """Run main() and map an incomplete fetch to its own exit code."""
    try:
        main()
    except IncompleteFetchError as e:
        print(f"::error title=Incomplete fetch::{e}")
        return EXIT_INCOMPLETE
    return 0


if __name__ == "__main__":
    sys.exit(cli())
