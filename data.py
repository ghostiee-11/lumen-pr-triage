"""GitHub fetch, triage rules and the shared store for the Lumen PR triage board."""
import asyncio
import datetime as dt
import json
import os
import pathlib
import shutil

import pandas as pd
import panel as pn

REPO = "holoviz/lumen"
# gh must be logged in; any account with read access to the repo works.
GH = os.environ.get("GH_BIN") or shutil.which("gh") or "gh"
# Drafts by these people are maintainer work in progress. Edit when the team changes.
MAINTAINERS = {"philippjfr", "ahuang11", "maximlt", "hoxbro", "droumis", "jbednar", "MarcSkovMadsen", "ghostiee-11"}
BOTS = ("codecov", "copilot", "github-actions", "pre-commit-ci", "dependabot")
STALE_DAYS = 14
FETCH_MIN = 3
HERE = pathlib.Path(__file__).parent
SNAPSHOT, EVENTS = HERE / "snapshot.json", HERE / "events.jsonl"

QUERY = """
query($endCursor: String) {
  repository(owner: "holoviz", name: "lumen") {
    pullRequests(states: OPEN, first: 20, after: $endCursor, orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title url body isDraft createdAt updatedAt reviewDecision mergeable
        additions deletions changedFiles
        author { login }
        labels(first: 10) { nodes { name color } }
        closingIssuesReferences(first: 5) { nodes { number title state url } }
        commits(last: 1) { nodes { commit { committedDate statusCheckRollup { state contexts(first: 60) { nodes {
          __typename ... on CheckRun { name conclusion status } ... on StatusContext { context state } } } } } } }
        reviews(last: 30) { nodes { author { login } state submittedAt } }
        reviewRequests(first: 10) { nodes { requestedReviewer { ... on User { login } ... on Team { name } } } }
        comments(last: 5) { totalCount nodes { author { login } createdAt bodyText } }
        files(first: 40) { nodes { path additions deletions } }
      }
    }
  }
}
"""

BUCKETS = {
    "Merge now": ("#2f8f5b", "Approved, CI green, no conflicts.", "Squash-merge it."),
    "Duplicate": ("#7a5cc7", "Another open PR fixes the same issue.", "Compare with the dupes, keep one, close the rest with a pointer."),
    "CI red": ("#d0453b", "Latest commit has failing checks.", "Check if the failure is the PR's fault; rerun flakes, else ask author to fix."),
    "Stalled": ("#c98a1a", "Changes requested, author silent for over 14 days.", "Ping once; close in 2 weeks if still silent."),
    "Re-review": ("#c2477e", "Changes requested, author has responded since.", "Review the new commits and approve or request more."),
    "Needs rebase": ("#d06a2a", "Merge conflicts with main.", "Ask the author to rebase on main."),
    "Review queue": ("#2f6fd0", "Waiting on a first or further review.", "Review, smallest first."),
    "Maintainer WIP": ("#8b94a3", "Drafts by maintainers.", "Leave alone."),
    "Contributor draft": ("#b3bac5", "Drafts by contributors.", "Leave until marked ready."),
}

STORE = pn.state.cache.setdefault("lumen_triage", {"df": None, "raw": {}, "events": [], "stamp": "-", "version": 0, "error": ""})


# ---------------------------------------------------------------- data

FLOW_DAYS = 90
FLOW_QUERY = """
query($q: String!, $endCursor: String) {
  search(query: $q, type: ISSUE, first: 100, after: $endCursor) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number createdAt closedAt mergedAt } }
  }
}
"""


async def gh_graphql(query, jq, *fields):
    proc = await asyncio.create_subprocess_exec(
        GH, "api", "graphql", "--paginate", "-f", f"query={query}", *fields, "--jq", jq,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode:
        raise RuntimeError(err.decode()[:300])
    return [json.loads(line) for line in out.decode().splitlines() if line]


async def fetch():
    return await gh_graphql(QUERY, ".data.repository.pullRequests.nodes[]")


async def fetch_flow():
    """PRs closed or merged in the last FLOW_DAYS days, for the history charts."""
    since = (dt.date.today() - dt.timedelta(days=FLOW_DAYS)).isoformat()
    return await gh_graphql(FLOW_QUERY, ".data.search.nodes[]", "-f", f"q=repo:{REPO} is:pr closed:>={since}")


def flow_frames(closed):
    """Daily open-queue size and weekly opened / merged / closed counts over the last FLOW_DAYS days."""
    today = pd.Timestamp.now(tz="UTC").normalize()
    days = pd.date_range(today - pd.Timedelta(days=FLOW_DAYS), today, freq="D", tz="UTC")
    opened_now = pd.to_datetime(pd.Series([p["createdAt"] for p in STORE["raw"].values()]), utc=True)
    c = pd.DataFrame(closed)
    c_created, c_closed = pd.to_datetime(c.createdAt, utc=True), pd.to_datetime(c.closedAt, utc=True)
    open_count = [int((opened_now <= d + pd.Timedelta(days=1)).sum() + ((c_created <= d + pd.Timedelta(days=1)) & (c_closed > d + pd.Timedelta(days=1))).sum())
                  for d in days]
    daily = pd.DataFrame({"day": days.tz_localize(None), "open": open_count})
    events = pd.concat([
        pd.DataFrame({"ts": pd.concat([opened_now, c_created]), "kind": "opened"}),
        pd.DataFrame({"ts": pd.to_datetime(c[c.mergedAt.notna()].mergedAt, utc=True), "kind": "merged"}),
        pd.DataFrame({"ts": c_closed[c.mergedAt.isna()], "kind": "closed unmerged"}),
    ])
    events = events[events.ts >= days[0]]
    weekly = (events.assign(week=events.ts.dt.tz_localize(None).dt.to_period("W").dt.start_time)
              .groupby(["week", "kind"]).size().unstack(fill_value=0)
              .reindex(columns=["opened", "merged", "closed unmerged"], fill_value=0).reset_index())
    return daily, weekly


def login(node):
    return (node.get("author") or {}).get("login", "ghost")


def is_bot(name):
    return name.lower().startswith(BOTS)


def checks(pr):
    commit = (pr["commits"]["nodes"] or [{}])[0].get("commit", {})
    rollup = commit.get("statusCheckRollup") or {}
    failed = []
    for c in (rollup.get("contexts") or {}).get("nodes", []):
        name, state = (c.get("name"), c.get("conclusion")) if c["__typename"] == "CheckRun" else (c.get("context"), c.get("state"))
        if state in ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT"):
            failed.append(name)
    return rollup.get("state", "NONE"), sorted(set(failed)), commit.get("committedDate")


def waiting_on(pr):
    """Who has the ball: the author if a human other than them spoke last, else maintainers."""
    author = login(pr)
    acts = [(c["createdAt"], login(c)) for c in pr["comments"]["nodes"]]
    acts += [(r["submittedAt"], login(r)) for r in pr["reviews"]["nodes"] if r["submittedAt"]]
    _, _, committed = checks(pr)
    if committed:
        acts.append((committed, author))
    acts = sorted(a for a in acts if not is_bot(a[1]))
    if not acts:
        return "maintainers"
    return "maintainers" if acts[-1][1] == author else "author"


def size_label(n):
    return next(lbl for cap, lbl in ((10, "XS"), (50, "S"), (250, "M"), (1000, "L"), (10**12, "XL")) if n <= cap)


def build(prs):
    now = pd.Timestamp.now(tz="UTC")
    by_issue = {}
    for pr in prs:
        if not pr["isDraft"]:
            for i in pr["closingIssuesReferences"]["nodes"]:
                by_issue.setdefault(i["number"], []).append(pr["number"])
    dups = {i for i, ns in by_issue.items() if len(ns) > 1}

    rows = []
    for pr in prs:
        author, n = login(pr), pr["number"]
        ci, failed, _ = checks(pr)
        idle = (now - pd.Timestamp(pr["updatedAt"])).days
        issues = [i["number"] for i in pr["closingIssuesReferences"]["nodes"]]
        wait = waiting_on(pr)
        if pr["isDraft"]:
            bucket = "Maintainer WIP" if author in MAINTAINERS else "Contributor draft"
        elif set(issues) & dups:
            bucket = "Duplicate"
        elif pr["reviewDecision"] == "APPROVED" and ci == "SUCCESS" and pr["mergeable"] == "MERGEABLE":
            bucket = "Merge now"
        elif ci in ("FAILURE", "ERROR"):
            bucket = "CI red"
        elif pr["reviewDecision"] == "CHANGES_REQUESTED":
            bucket = "Re-review" if wait == "maintainers" else ("Stalled" if idle > STALE_DAYS else "Re-review")
        elif pr["mergeable"] == "CONFLICTING":
            bucket = "Needs rebase"
        else:
            bucket = "Review queue"
        rows.append({
            "number": n, "bucket": bucket, "author": author, "title": pr["title"],
            "labels": [lb["name"] for lb in pr["labels"]["nodes"]],
            "issues": issues,
            "dupes": sorted({m for i in issues if i in dups for m in by_issue[i] if m != n}),
            "review": pr["reviewDecision"] or "NONE", "ci": ci, "failed": failed,
            "merge": pr["mergeable"], "draft": pr["isDraft"], "wait": wait,
            "lines": pr["additions"] + pr["deletions"], "files": pr["changedFiles"],
            "idle": idle, "age": (now - pd.Timestamp(pr["createdAt"])).days,
            "comments": pr["comments"]["totalCount"],
        })
    return pd.DataFrame(rows)


def diff(old, new):
    """Readable events between two {number: [bucket, title]} snapshots."""
    events = []
    for n, (b, t) in new.items():
        if n not in old:
            events.append(f"New #{n} in {b}: {t}")
        elif old[n][0] != b:
            events.append(f"#{n} {old[n][0]} -> {b}: {t}")
    for n, (b, t) in old.items():
        if n not in new:
            events.append(f"#{n} closed or merged (was {b}): {t}")
    return events


async def refresh_store():
    try:
        prs, flow = await asyncio.gather(fetch(), fetch_flow())
    except Exception as e:  # keep the last good data
        STORE["error"] = f"{dt.datetime.now():%H:%M} {e}"
        STORE["version"] += 1
        return
    df = build(prs)
    snap = {str(r.number): [r.bucket, r.title] for r in df.itertuples()}
    old = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else None
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    new_events = [{"at": stamp, "event": e} for e in diff(old, snap)] if old is not None else []
    SNAPSHOT.write_text(json.dumps(snap))
    if new_events:
        with EVENTS.open("a") as f:
            f.writelines(json.dumps(e) + "\n" for e in new_events)
    STORE.update(
        df=df, raw={p["number"]: p for p in prs}, flow=flow, stamp=stamp, error="",
        events=[json.loads(x) for x in EVENTS.read_text().splitlines()][-200:] if EVENTS.exists() else [],
        fresh=len(new_events), version=STORE["version"] + 1,
    )


