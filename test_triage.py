import pandas as pd

from data import build, diff, size_label

NOW = pd.Timestamp.now(tz="UTC")


def ago(days):
    return (NOW - pd.Timedelta(days=days)).isoformat()


def pr(n, author="someone", draft=False, review=None, ci="SUCCESS", mergeable="MERGEABLE", issues=(), idle=1, reviews=()):
    return {
        "number": n, "title": f"PR {n}", "author": {"login": author}, "isDraft": draft,
        "reviewDecision": review, "mergeable": mergeable, "additions": 10, "deletions": 2, "changedFiles": 1,
        "createdAt": ago(idle + 5), "updatedAt": ago(idle),
        "labels": {"nodes": []},
        "closingIssuesReferences": {"nodes": [{"number": i} for i in issues]},
        "commits": {"nodes": [{"commit": {"committedDate": ago(idle + 3),
                                          "statusCheckRollup": {"state": ci, "contexts": {"nodes": []}}}}]},
        "reviews": {"nodes": [{"author": {"login": who}, "state": st, "submittedAt": ago(idle)} for who, st in reviews]},
        "comments": {"totalCount": 0, "nodes": []},
    }


def buckets(*prs):
    return dict(zip(build(list(prs)).number, build(list(prs)).bucket))


def test_buckets():
    got = buckets(
        pr(1, review="APPROVED"),
        pr(2, issues=[9]), pr(3, issues=[9]),
        pr(4, ci="FAILURE"),
        pr(5, draft=True, author="philippjfr"),
        pr(6, draft=True),
        pr(7, review="CHANGES_REQUESTED", idle=30, reviews=[("philippjfr", "CHANGES_REQUESTED")]),
        pr(8, review="CHANGES_REQUESTED", idle=2, reviews=[("philippjfr", "CHANGES_REQUESTED")]),
        pr(10, mergeable="CONFLICTING"),
        pr(11),
    )
    assert got == {
        1: "Merge now", 2: "Duplicate", 3: "Duplicate", 4: "CI red", 5: "Maintainer WIP", 6: "Contributor draft",
        7: "Stalled", 8: "Re-review", 10: "Needs rebase", 11: "Review queue",
    }


def test_diff():
    assert diff({"1": ["A", "x"]}, {"1": ["B", "x"], "2": ["A", "y"]}) == ["#1 A -> B: x", "New #2 in A: y"]
    assert diff({"1": ["A", "x"]}, {}) == ["#1 closed or merged (was A): x"]


def test_size_label():
    assert [size_label(n) for n in (5, 40, 200, 900, 5000)] == ["XS", "S", "M", "L", "XL"]
