# Usage

Full reference for the composite action: examples, inputs, and the
release/versioning policy. The [README](../README.md) keeps only a
minimal example.

## Examples

Default: fetch the last week of arXiv submissions in CS/AI categories.

```yaml
- uses: qte77/gha-rxiv-feed-action@v0.4.0
  with:
    TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

### arXiv with custom topics + citation enrichment

```yaml
- uses: qte77/gha-rxiv-feed-action@v0.4.0
  with:
    TOPICS: "cat:cs.CV+OR+cat:cs.LG"
    INCLUDE_CITATIONS: "true"
    SEMANTIC_SCHOLAR_API_KEY: ${{ secrets.SEMANTIC_SCHOLAR_KEY }}
    TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

### bioRxiv / medRxiv

```yaml
- uses: qte77/gha-rxiv-feed-action@v0.4.0
  with:
    SERVER: "biorxiv"
    OUT_DIR: "./data/biorxiv"
    CATEGORIES: "neuroscience,bioinformatics"
    TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

### psyArXiv / SocArxiv

Both read the OSF preprints API. `CATEGORIES` takes top-level OSF subjects
(see [`docs/categories.md`](categories.md)), and `Authors` stays empty. Neither
server is in the scheduled matrix, so run them as their own step.

```yaml
- uses: qte77/gha-rxiv-feed-action@v0.4.0
  with:
    SERVER: "psyarxiv"
    OUT_DIR: "./data/psyarxiv"
    CATEGORIES: "Social and Behavioral Sciences"
    TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

### Multi-server matrix

```yaml
strategy:
  max-parallel: 1   # serialize to avoid concurrent auto-PR merges
  matrix:
    include:
      - server: arxiv
        topics: "cat:cs.CV+OR+cat:cs.LG"
      - server: biorxiv
        categories: "bioinformatics,microbiology"
      - server: medrxiv
        categories: "infectious diseases,genetic and genomic medicine"
steps:
  - uses: qte77/gha-rxiv-feed-action@v0.4.0
    with:
      OUT_DIR: "./data/${{ matrix.server }}"
      SERVER: ${{ matrix.server }}
      TOPICS: ${{ matrix.topics }}
      CATEGORIES: ${{ matrix.categories }}
      TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

### Merging the data PR

The action opens one PR per run and squash-merges it without bypassing branch
rules. It enables auto-merge when the repository allows it (Settings > General >
"Allow auto-merge"), otherwise it merges directly once the PR is mergeable. The
step waits until the PR is merged, updating the branch if a base that requires
up-to-date branches has moved, so the next job of a `max-parallel: 1` matrix
starts from the new base. After 15 minutes, or on a closed or conflicting PR, the
step fails and leaves the PR open. The `TOKEN` needs `contents: write` and
`pull-requests: write`.

### Manual backfill via workflow_dispatch

The reference workflow at `.github/workflows/update-rxiv-feed.yaml`
accepts `date_from`, `date_to`, and `server` inputs so any historic
window can be re-fetched without editing the workflow file:

```bash
gh workflow run update-rxiv-feed.yaml \
  -f date_from=2026-03-09 -f date_to=2026-05-17 -f server=biorxiv
```

Defaults are empty strings, so the scheduled cron behaviour is
preserved exactly. `server` empty = run all three servers in its matrix
(arxiv, biorxiv, medrxiv); psyarxiv and socarxiv are not in that matrix.

### Incomplete fetches

If a server's API still fails after its retries, the action commits the papers it
already fetched and then fails the job. The error names the `SERVER`, `DATE_FROM`
and `DATE_TO` to run again; papers that are already stored are not duplicated.
arXiv is treated the same way when it sends an empty page before the total it
reported.

Two arXiv cases only add a warning to the run, which stays green:

- arXiv reports 0 results, which can be a real answer for narrow `TOPICS`.
- Papers of the requested window are left beyond `MAX_PAGES` x `PAGE_SIZE`
  results. Raise `MAX_PAGES` or narrow `DATE_FROM`/`DATE_TO`.

## Inputs

| Name | Required | Default | Description |
| ---- | -------- | ------- | ----------- |
| `SERVER` | No | `arxiv` | API server: `arxiv`, `biorxiv`, `medrxiv`, `psyarxiv`, or `socarxiv`. |
| `OUT_DIR` | No | `./data/arxiv` | Directory to write CSV output files. Convention: `./data/<server>` so multiple servers can coexist when using a matrix. |
| `TOPICS` | No | `cat:cs.CV+OR+cat:cs.LG+OR+cat:cs.CL+OR+cat:cs.AI+OR+cat:cs.NE+OR+cat:cs.RO` | arXiv search_query (URL-encoded, OR-joined). See [`docs/categories.md`](categories.md#arxiv-canonical). arXiv only. |
| `INCLUDE_CITATIONS` | No | `false` | Enrich new rows with Semantic Scholar citation counts (`Citations`, `References`, `InfluentialCitations` columns). arXiv (`ARXIV:` lookup), bioRxiv/medRxiv (`DOI:` lookup). |
| `SEMANTIC_SCHOLAR_API_KEY` | No | _(empty)_ | Optional Semantic Scholar API key, sent as the `x-api-key` header for higher rate limits. Used when `INCLUDE_CITATIONS=true`. |
| `MAX_AGE_DAYS` | No | `7` | Skip arXiv papers published more than N days ago. Ignored when `DATE_FROM` is set. arXiv only. |
| `DATE_FROM` | No | _(empty)_ | YYYY-MM-DD lower bound. **arXiv**: bounds `submittedDate` (empty uses `MAX_AGE_DAYS`). **bioRxiv/medRxiv/psyArXiv/SocArxiv**: overrides the rolling `DAYS` window (empty uses `DAYS`). Useful for backfill dispatches. |
| `DATE_TO` | No | _(empty)_ | YYYY-MM-DD upper bound. Empty = today. Server semantics mirror `DATE_FROM`. |
| `PAGE_SIZE` | No | `1000` | arXiv pagination page size. arXiv only. |
| `MAX_PAGES` | No | `5` | Cap on arXiv pagination pages per run. arXiv only. |
| `DAYS` | No | `1` | Number of days back to fetch. bioRxiv/medRxiv/psyArXiv/SocArxiv only. |
| `CATEGORIES` | No | _(empty)_ | Comma-separated bioRxiv/medRxiv categories, or psyArXiv/SocArxiv top-level subjects, to keep. See [`docs/categories.md`](categories.md). bioRxiv/medRxiv/psyArXiv/SocArxiv only. |
| `SEED_ONLY` | No | `false` | When `true`, skip fetching and only write a header-only CSV for the current ISO week if absent (avoids a 404 for consumers polling the in-progress week). |
| `TOKEN` | No | `${{ github.token }}` | GitHub token for pushing changes. |

## Versioning

No floating major tag — pin `@vX.Y.Z` or a commit SHA in `uses:`.

Releases are automated in two steps: run the **Bump version** workflow
(`workflow_dispatch`; pick major/minor/patch) to open a `chore(release)`
PR, then merge it. Merging changes `pyproject.toml`, which triggers **Tag
and Release** to tag `vX.Y.Z` on the `main` merge commit and publish the
GitHub Release from the matching [`CHANGELOG.md`](../CHANGELOG.md) section.
No moving/major tag is created. **Publish Release** (`workflow_dispatch`)
re-publishes a release for an existing tag if the automatic step failed.

All three are thin callers of the
[qte77/.github reusable workflows](https://github.com/qte77/.github#reusable-workflows),
SHA-pinned. Tags and releases are never deleted or overwritten. Requires
the repository setting Settings → Actions → General → "Allow GitHub
Actions to create and approve pull requests", and the bump PR must be merged by a user (a
`GITHUB_TOKEN` merge does not trigger **Tag and Release**).
