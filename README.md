# Lumen PR triage

A self-updating [Panel](https://panel.holoviz.org) board that sorts every open pull request on
[holoviz/lumen](https://github.com/holoviz/lumen) into a triage bucket and says what to do next for each one.

Buckets, in order of urgency: Merge now, Duplicate, CI red, Stalled, Re-review, Needs rebase, Review queue,
Maintainer WIP, Contributor draft.

- The server re-reads GitHub every 3 minutes, so new, moved, merged and closed PRs show up without a reload.
- Click a tile, a row or a dot to open the PR overview: why it is in its bucket, the next step, linked issues,
  reviews, failing checks, files and the latest comments.
- The Insights tab shows the open queue over the last 90 days, weekly flow, and where the old and big PRs are.

It only reads from GitHub. It never comments, labels, merges or closes anything.

## Run locally

Needs the [GitHub CLI](https://cli.github.com), logged in (`gh auth login`) or with `GH_TOKEN` set.

```bash
pip install -r requirements.txt
panel serve app.py --port 5007
```

## Deploy on Render

1. In Render, choose **New > Blueprint** and pick this repo. `render.yaml` sets up a free Docker web service.
2. Set `GH_TOKEN` to a GitHub token with read access to public repositories.
3. Render's free plan sleeps after 15 idle minutes. To keep the board fetching, add the repo variable
   `RENDER_URL` (for example `https://lumen-pr-triage.onrender.com`); the `keep-awake` workflow then pings
   `/liveness` every 10 minutes.

## Configure

Edit `MAINTAINERS` in `data.py` when the team changes. Drafts by those people count as maintainer work in progress.
