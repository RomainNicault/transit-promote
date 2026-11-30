# transit-promote

Reusable GitHub Actions workflow that publishes a **private transit repository** on its **public twin**, automatically, once a content gate passes.

Use it when the source of a public project sits close to private material: work happens in the private transit; only what passes the gate reaches the public repository. No human approval: the caller schedules the workflow.

## How it works

1. The agent or the author works in the private transit repository and moves the transit branch `publication` (configurable) to the commit to publish.
2. The public repository runs this workflow on a schedule. It fetches the transit with a GitHub App token, then decides:
   - nothing new, candidate already promoted, or same tree as the public `main` outside `.github/`: skip;
   - candidate not on the transit `main`, or a public commit outside `.github/` since the last promotion without a `Transit-Commit` trailer: refuse;
   - otherwise: run the gate.
3. The gate reads the whole candidate tree, never executes it, and refuses: paths outside the allowlist, non-regular or binary files, files over the size limit, generic leaks (e-mail addresses, absolute local paths, access tokens, private key blocks, password manager references), project patterns, and any match of the private lexicon (also on normalised, decoded and joined text). Public logs only say `gate passed` or `gate failed`.
4. On success: one squashed commit (candidate tree, plus the public `.github/`), pushed as `promotion/<sha>`, pull request, checks, rebase merge. The commit carries `Transit-Commit: <sha>`.
5. A refused candidate is recorded once (artifact `refused-<sha>`) and skipped afterwards: move `publication` to a new commit.

The first promotion replaces the public tree outside `.github/`.

## Set up a project

In the **public** repository:

- `.github/workflows/promote.yml`:

```yaml
name: Promote
on:
  schedule:
    - cron: "23 * * * *"
  workflow_dispatch:
permissions:
  contents: read
  actions: read
concurrency:
  group: promote
  cancel-in-progress: false
jobs:
  promote:
    uses: RomainNicault/transit-promote/.github/workflows/promote.yml@<commit sha>
    with:
      transit_repo: RomainNicault/<project>-transit
      app_client_id: ${{ vars.PROMOTE_APP_CLIENT_ID }}
    secrets:
      PROMOTE_APP_KEY: ${{ secrets.PROMOTE_APP_KEY }}
      PRIVATE_LEXICON: ${{ secrets.PRIVATE_LEXICON }}
```

- `.github/transit.toml`, the gate policy (read from `main`, never from the candidate):

```toml
allowed_paths = ["README\\.md", "LICENSE", "src/[a-z0-9_/]+\\.py"]
# forbidden_ext = [".woff2"]
# max_blob = 2000000
# allowed_emails = ["<address>"]
# [extra_patterns]
# "Ghost Admin API key" = "\\b[0-9a-f]{24}:[0-9a-f]{64}\\b"
```

- Secrets `PROMOTE_APP_KEY` (private key of the promotion App) and `PRIVATE_LEXICON` (one regular expression), on the repository or on the job environment (input `environment`, default `promotion`, restricted to `main`), variable `PROMOTE_APP_CLIENT_ID`. Add `repository_dispatch: types: [promote]` to let a token with Contents write trigger a run (scheduled runs can lag by hours).
- The promotion App needs Contents and Pull requests (write) on both the public and the transit repositories.

Optional inputs: `candidate_ref` (default `publication`), `require_deployed` (candidate must carry a `deployed/*` tag in the transit), `min_interval_hours` (default 0), `commit_title`.

## Local diagnosis

`PROMOTE_EXPLAIN=1 python3 scripts/gate.py <sha> <base>` in a clone holding both commits prints the reasons on stderr. The workflow never sets it.

## License

MIT
