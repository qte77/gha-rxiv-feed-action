"""Dispatch tests for src/app.py.

Tests `main()` only — the per-server logic is covered by fetcher tests.
Patches `_run_arxiv` / `_run_biorxiv` so the test never touches HTTP.
"""

from unittest.mock import patch

import pytest

from src.app import main


def test_main_dispatches_to_arxiv(monkeypatch):
    """SERVER=arxiv routes to _run_arxiv only."""
    monkeypatch.setenv("SERVER", "arxiv")
    monkeypatch.setenv("TOPICS", "cat:cs.AI")
    monkeypatch.setenv("OUT_DIR", "./data/arxiv-test")

    with (
        patch("src.app._run_arxiv", create=True) as mock_arxiv,
        patch("src.app._run_biorxiv", create=True) as mock_bio,
    ):
        main()

    mock_arxiv.assert_called_once()
    mock_bio.assert_not_called()


def test_main_dispatches_to_biorxiv(monkeypatch):
    """SERVER=biorxiv routes to _run_biorxiv only."""
    monkeypatch.setenv("SERVER", "biorxiv")
    monkeypatch.setenv("OUT_DIR", "./data/biorxiv-test")

    with (
        patch("src.app._run_arxiv", create=True) as mock_arxiv,
        patch("src.app._run_biorxiv", create=True) as mock_bio,
    ):
        main()

    mock_bio.assert_called_once()
    mock_arxiv.assert_not_called()


@pytest.mark.parametrize(
    ("server", "expected_header"),
    [("arxiv", "Date,ISOWeek,"), ("biorxiv", "Date,ISOWeek,"), ("medrxiv", "Date,ISOWeek,")],
)
def test_main_seed_only_writes_stub_and_skips_fetch(monkeypatch, tmp_path, server, expected_header):
    """SEED_ONLY=true seeds this week's header-only CSV and never fetches."""
    monkeypatch.setenv("SERVER", server)
    monkeypatch.setenv("TOPICS", "cat:cs.AI")
    monkeypatch.setenv("OUT_DIR", str(tmp_path))
    monkeypatch.setenv("SEED_ONLY", "true")

    with (
        patch("src.app._run_arxiv", create=True) as mock_arxiv,
        patch("src.app._run_biorxiv", create=True) as mock_bio,
    ):
        main()

    mock_arxiv.assert_not_called()
    mock_bio.assert_not_called()
    (stub,) = tmp_path.glob("*/*.csv")
    lines = stub.read_text(encoding="UTF8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(expected_header)


def test_main_raises_on_invalid_env(monkeypatch):
    """validate_env is called inside main; bad SERVER raises ValueError."""
    monkeypatch.setenv("SERVER", "chemrxiv")

    with (
        patch("src.app._run_arxiv", create=True),
        patch("src.app._run_biorxiv", create=True),
        pytest.raises(ValueError, match="SERVER"),
    ):
        main()


def _arxiv_page(total: int, *papers: tuple[str, str]) -> bytes:
    """Build an arXiv Atom response from (arxiv_id, published) pairs."""
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/{arxiv_id}</id><title>T {arxiv_id}</title>"
        f"<published>{published}</published><updated>{published}</updated>"
        f"<summary>A.</summary><author><name>Smith J</name></author>"
        f'<category term="cs.AI"/></entry>'
        for arxiv_id, published in papers
    )
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
        f"<opensearch:totalResults>{total}</opensearch:totalResults>{entries}</feed>"
    ).encode()


def _run_arxiv_with(responses: list, out_dir, **overrides) -> None:
    """Run _run_arxiv against canned API responses, one paper per page."""
    from src.app import _run_arxiv

    settings = {
        "topics": "cat:cs.AI",
        "include_citations": False,
        "max_age_days": 7,
        "date_from": "2026-12-07",
        "date_to": "2026-12-13",
        "page_size": 1,
        "max_pages": 5,
    }
    with patch("src.app.get_api_response", side_effect=responses):
        _run_arxiv(out_dir=str(out_dir), **(settings | overrides))


def test_run_arxiv_fails_and_names_the_dates_when_the_probe_fails(tmp_path):
    """A failed probe must not look like a week without papers."""
    from src.app import IncompleteFetchError

    with pytest.raises(
        IncompleteFetchError, match="SERVER=arxiv DATE_FROM=2026-12-07 DATE_TO=2026-12-13"
    ):
        _run_arxiv_with([RuntimeError("boom")], tmp_path)

    assert not list(tmp_path.glob("*/*.csv"))


def test_run_arxiv_saves_fetched_papers_then_fails_when_a_later_page_fails(tmp_path):
    """Rows fetched before the failure are on disk when the error is raised."""
    from src.app import IncompleteFetchError

    responses = [
        _arxiv_page(2),
        _arxiv_page(2, ("2612.00001v1", "2026-12-08T10:00:00Z")),
        RuntimeError("boom"),
    ]
    with pytest.raises(
        IncompleteFetchError, match="SERVER=arxiv DATE_FROM=2026-12-07 DATE_TO=2026-12-13"
    ):
        _run_arxiv_with(responses, tmp_path)

    assert "2612.00001" in (tmp_path / "2026" / "50.csv").read_text(encoding="UTF8")


def test_run_arxiv_failure_without_dates_names_the_rolling_window(tmp_path):
    """A scheduled run has no dates; the named window covers MAX_AGE_DAYS in full."""
    from datetime import date, timedelta

    from src.app import IncompleteFetchError

    today = date.today()
    # A paper counts as 7 days old until it turns 8, so the window starts 8 days back.
    expected = f"DATE_FROM={today - timedelta(days=8)} DATE_TO={today}"
    with pytest.raises(IncompleteFetchError, match=expected):
        _run_arxiv_with([RuntimeError("boom")], tmp_path, date_from="", date_to="")


def test_run_arxiv_ends_cleanly_when_the_remaining_papers_are_too_old(tmp_path):
    """Reaching papers past MAX_AGE_DAYS is the normal end of a scheduled run."""
    responses = [_arxiv_page(9), _arxiv_page(9, ("2001.00001v1", "2020-01-01T10:00:00Z"))]
    _run_arxiv_with(responses, tmp_path, date_from="", date_to="")


def _days_ago(days: int) -> str:
    """Return an arXiv timestamp ``days`` days in the past."""
    from datetime import datetime, timedelta

    return f"{datetime.now() - timedelta(days=days):%Y-%m-%dT%H:%M:%SZ}"


def test_run_arxiv_saves_fetched_papers_then_fails_on_an_empty_page(tmp_path):
    """An empty reply before the reported total is reached is not the end of the run."""
    from src.app import IncompleteFetchError

    responses = [
        _arxiv_page(2),
        _arxiv_page(2, ("2612.00001v1", "2026-12-08T10:00:00Z")),
        _arxiv_page(2),
    ]
    with pytest.raises(IncompleteFetchError, match="empty page at start=1 of 2"):
        _run_arxiv_with(responses, tmp_path)

    assert "2612.00001" in (tmp_path / "2026" / "50.csv").read_text(encoding="UTF8")


def test_run_arxiv_continues_past_a_recent_page_without_matching_papers(tmp_path):
    """Only papers older than the window end a run; other categories do not."""
    responses = [
        _arxiv_page(2),
        _arxiv_page(2, ("2612.00001v1", "2026-12-08T10:00:00Z")).replace(b"cs.AI", b"math.CO"),
        _arxiv_page(2, ("2612.00002v1", "2026-12-08T10:00:00Z")),
    ]
    _run_arxiv_with(responses, tmp_path)

    assert "2612.00002" in (tmp_path / "2026" / "50.csv").read_text(encoding="UTF8")


def test_run_arxiv_warns_when_it_reports_no_results(tmp_path, capsys):
    """A total of 0 may be an empty reply, so it shows up on the run page."""
    _run_arxiv_with([_arxiv_page(0)], tmp_path)

    assert "::warning title=arXiv returned no results::" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("date_from", "date_to", "age_days", "warns"),
    [
        ("2026-12-07", "2026-12-13", 1, True),  # date window larger than the cap
        ("", "", 1, True),  # rolling window: the last page is still inside it
        ("", "", 30, False),  # rolling window: the run reached older papers
    ],
)
def test_run_arxiv_warns_when_the_page_cap_cuts_the_window(
    tmp_path, capsys, date_from, date_to, age_days, warns
):
    """The cap is only a gap if papers of the window are left beyond it."""
    responses = [_arxiv_page(9), _arxiv_page(9, ("2612.00001v1", _days_ago(age_days)))]
    _run_arxiv_with(responses, tmp_path, date_from=date_from, date_to=date_to, max_pages=1)

    assert ("::warning title=arXiv page cap reached::" in capsys.readouterr().out) is warns


_OLD_ARXIV_HEADER = ["Published", "ISOWeek", "Updated", "ID", "Version", "Title", "Categories"]
_OLD_ARXIV_ROW = ["2026-12-07T10:00:00Z", "50", "", "2612.00000", "1", "Old", "cs.AI"]


@pytest.mark.parametrize(
    "old_rows",
    [
        pytest.param(
            [[*_OLD_ARXIV_HEADER, "Authors", "Abstract"], [*_OLD_ARXIV_ROW, "", ""]],
            id="9-columns",
        ),
        pytest.param([_OLD_ARXIV_HEADER, _OLD_ARXIV_ROW], id="7-columns"),
        pytest.param(
            [
                [*_OLD_ARXIV_HEADER, "Authors", "Abstract"],
                [*_OLD_ARXIV_ROW, "", ""],
                # A row appended with citations before the fix: 12 cells under 9 columns.
                ["2026-12-08", "50", "", "2612.00009", "1", "Hit", "cs.AI", "", "", "5", "6", "7"],
            ],
            id="already-hit-by-297",
        ),
        pytest.param(
            [[*_OLD_ARXIV_HEADER, "Authors", "Abstract"], [*_OLD_ARXIV_ROW, "", ""], []],
            id="blank-line",
        ),
    ],
)
def test_run_arxiv_with_citations_renames_an_old_header_before_widening(tmp_path, old_rows):
    """A week file with the pre-v0.4.0 header gets 12 cells on every line (#297)."""
    import csv

    from src.app import _ARXIV_CITATIONS_HEADER, _ARXIV_HEADER

    week = tmp_path / "2026" / "50.csv"
    week.parent.mkdir()
    with week.open("w", newline="", encoding="UTF8") as f:
        csv.writer(f).writerows(old_rows)
    responses = [_arxiv_page(1), _arxiv_page(1, ("2612.00001v1", "2026-12-08T10:00:00Z"))]
    counts = {"citation_count": 7, "reference_count": 3, "influential_count": 1}

    with patch("src.app.get_citations", return_value=counts):
        _run_arxiv_with(responses, tmp_path, include_citations=True)

    rows = list(csv.reader(week.open(newline="", encoding="UTF8")))
    assert rows[0] == _ARXIV_HEADER + _ARXIV_CITATIONS_HEADER
    assert [len(row) for row in rows] == [12] * (len(old_rows) + 1)
    assert rows[1][:7] == ["2026-12-07", *_OLD_ARXIV_ROW[1:]]
    assert rows[-1][3:5] == ["2612.00001", "1"]
    assert rows[-1][9:] == ["7", "3", "1"]


def test_cli_maps_an_incomplete_fetch_to_its_own_exit_code(capsys):
    """action.yaml commits the saved rows on this code only, then fails the job."""
    from src.app import EXIT_INCOMPLETE, IncompleteFetchError, cli

    with patch("src.app.main", side_effect=IncompleteFetchError("refetch these dates")):
        assert cli() == EXIT_INCOMPLETE
    assert "::error title=Incomplete fetch::refetch these dates" in capsys.readouterr().out

    with patch("src.app.main"):
        assert cli() == 0


def test_run_biorxiv_saves_fetched_papers_then_fails_on_api_error(tmp_path):
    """A RuntimeError mid-pagination keeps already-fetched rows and then fails the run."""
    import json

    from src.app import IncompleteFetchError, _run_biorxiv

    first_page = json.dumps(
        {
            "messages": [{"status": "ok", "total": 200, "count": 100, "cursor": 0}],
            "collection": [
                {
                    "doi": "10.1101/2024.01.15.1234",
                    "version": "1",
                    "category": "neuroscience",
                    "title": "Kept Paper",
                    "authors": "Smith J",
                    "abstract": "A.",
                    "date": "2024-01-15",
                }
            ],
        }
    ).encode()

    with (
        patch(
            "src.app.get_api_response", side_effect=[first_page, RuntimeError("boom")]
        ) as mock_get,
        pytest.raises(
            IncompleteFetchError, match="SERVER=biorxiv DATE_FROM=2024-01-15 DATE_TO=2024-01-21"
        ),
    ):
        _run_biorxiv(
            server="biorxiv",
            out_dir=str(tmp_path),
            days=7,
            categories=set(),
            date_from="2024-01-15",
            date_to="2024-01-21",
        )

    assert mock_get.call_count == 2
    written = (tmp_path / "2024" / "3.csv").read_text(encoding="UTF8")
    assert "10.1101/2024.01.15.1234" in written


def test_main_dispatches_psyarxiv_to_osf_fetcher(monkeypatch):
    """SERVER=psyarxiv routes to _run_osf with the psyarxiv provider."""
    monkeypatch.setenv("SERVER", "psyarxiv")
    monkeypatch.setenv("OUT_DIR", "./data/psyarxiv-test")
    monkeypatch.setenv("CATEGORIES", "Neuroscience")

    with (
        patch("src.app._run_arxiv", create=True) as mock_arxiv,
        patch("src.app._run_biorxiv", create=True) as mock_bio,
        patch("src.app._run_osf", create=True) as mock_osf,
    ):
        main()

    mock_osf.assert_called_once()
    assert mock_osf.call_args.kwargs["provider"] == "psyarxiv"
    assert mock_osf.call_args.kwargs["categories"] == {"Neuroscience"}
    mock_arxiv.assert_not_called()
    mock_bio.assert_not_called()


def test_main_dispatches_socarxiv_to_osf_fetcher(monkeypatch):
    """SERVER=socarxiv routes to _run_osf with the socarxiv provider."""
    monkeypatch.setenv("SERVER", "socarxiv")
    monkeypatch.setenv("OUT_DIR", "./data/socarxiv-test")
    monkeypatch.setenv("CATEGORIES", "Sociology")

    with (
        patch("src.app._run_arxiv", create=True) as mock_arxiv,
        patch("src.app._run_biorxiv", create=True) as mock_bio,
        patch("src.app._run_osf", create=True) as mock_osf,
    ):
        main()

    mock_osf.assert_called_once()
    assert mock_osf.call_args.kwargs["provider"] == "socarxiv"
    assert mock_osf.call_args.kwargs["categories"] == {"Sociology"}
    mock_arxiv.assert_not_called()
    mock_bio.assert_not_called()


def test_run_osf_follows_next_links_then_fails_on_api_error(tmp_path):
    """_run_osf paginates via links.next, keeps rows when a later page fails, then fails."""
    import json

    from src.app import IncompleteFetchError, _run_osf

    page = {
        "data": [
            {
                "id": "abc12_v1",
                "attributes": {
                    "title": "T",
                    "description": "D",
                    "date_published": "2026-10-20T09:30:00.000000",
                    "version": 1,
                    "subjects": [[{"id": "s1", "text": "Neuroscience"}]],
                },
                "links": {"preprint_doi": "https://doi.org/10.31234/osf.io/abc12_v1"},
            }
        ],
        "links": {"next": "https://api.osf.io/v2/preprints/?page=2"},
    }

    with (
        patch(
            "src.app.get_api_response",
            side_effect=[json.dumps(page).encode(), RuntimeError("boom")],
        ) as mock_get,
        pytest.raises(
            IncompleteFetchError, match="SERVER=psyarxiv DATE_FROM=2026-10-19 DATE_TO=2026-10-25"
        ),
    ):
        _run_osf(
            provider="psyarxiv",
            out_dir=str(tmp_path),
            days=7,
            categories=set(),
            date_from="2026-10-19",
            date_to="2026-10-25",
        )

    assert mock_get.call_args_list[1].args[0] == "https://api.osf.io/v2/preprints/?page=2"
    written = (tmp_path / "2026" / "43.csv").read_text(encoding="UTF8")
    assert "10.31234/osf.io/abc12_v1" in written


def test_run_biorxiv_enriches_rows_with_citations(tmp_path):
    """INCLUDE_CITATIONS on bio/med looks up DOI: ids and adds citation columns."""
    import json

    from src.app import _run_biorxiv

    page = json.dumps(
        {
            "messages": [{"status": "ok", "total": 1, "count": 1, "cursor": 0}],
            "collection": [
                {
                    "doi": "10.1101/2024.01.15.1234",
                    "version": "1",
                    "category": "neuroscience",
                    "title": "T",
                    "authors": "A",
                    "abstract": "B",
                    "date": "2024-01-15",
                }
            ],
        }
    ).encode()
    counts = {"citation_count": 7, "reference_count": 3, "influential_count": 1}

    with (
        patch("src.app.get_api_response", return_value=page),
        patch("src.app.get_citations", return_value=counts) as mock_cit,
    ):
        _run_biorxiv(
            server="biorxiv",
            out_dir=str(tmp_path),
            days=7,
            categories=set(),
            date_from="2024-01-15",
            date_to="2024-01-21",
            include_citations=True,
            api_key="secret",
        )

    mock_cit.assert_called_once_with("DOI:10.1101/2024.01.15.1234", api_key="secret")
    header, row = (tmp_path / "2024" / "3.csv").read_text(encoding="UTF8").splitlines()
    assert header.endswith("Abstract,Citations,References,InfluentialCitations")
    assert row.endswith(",7,3,1")


def test_main_passes_citation_settings_to_biorxiv(monkeypatch):
    """INCLUDE_CITATIONS and SEMANTIC_SCHOLAR_API_KEY reach the bio/med runner."""
    monkeypatch.setenv("SERVER", "medrxiv")
    monkeypatch.setenv("OUT_DIR", "./data/medrxiv-test")
    monkeypatch.setenv("INCLUDE_CITATIONS", "true")
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "secret")

    with patch("src.app._run_biorxiv") as mock_bio:
        main()

    assert mock_bio.call_args.kwargs["include_citations"] is True
    assert mock_bio.call_args.kwargs["api_key"] == "secret"


def test_run_biorxiv_fetches_every_record_when_pages_hold_30(tmp_path):
    """Cursor moves 0, 30, 60 with 30-record pages, so no record in the window is skipped (#316)."""
    import json

    from src.app import _run_biorxiv

    def page(start: int, count: int) -> bytes:
        records = [
            {
                "doi": f"10.1101/2024.01.15.{n:04d}",
                "version": "1",
                "category": "neuroscience",
                "title": f"Paper {n}",
                "authors": "Smith J",
                "abstract": "A.",
                "date": "2024-01-15",
            }
            for n in range(start, start + count)
        ]
        messages = [{"status": "ok", "total": "65", "count": count, "cursor": str(start)}]
        return json.dumps({"messages": messages, "collection": records}).encode()

    with patch(
        "src.app.get_api_response", side_effect=[page(0, 30), page(30, 30), page(60, 5)]
    ) as mock_get:
        _run_biorxiv(
            server="biorxiv",
            out_dir=str(tmp_path),
            days=7,
            categories=set(),
            date_from="2024-01-15",
            date_to="2024-01-21",
        )

    cursors = [call.args[0].split("/")[-2] for call in mock_get.call_args_list]
    assert cursors == ["0", "30", "60"]
    written = (tmp_path / "2024" / "3.csv").read_text(encoding="UTF8")
    assert all(f"10.1101/2024.01.15.{n:04d}" in written for n in range(65))
