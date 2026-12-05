import datetime as dt

import pytest

from repo_activity import company_stats, daily_series, local_date, parse_offset

TODAY = dt.date(2026, 12, 5)


def repo(name, created, stars=0, prs=0, issues=0, langs=(), has_branch=True):
    return {
        "name": name, "createdAt": created, "stargazerCount": stars,
        "pullRequests": {"totalCount": prs}, "issues": {"totalCount": issues},
        "languages": {"edges": [{"size": s, "node": {"name": n}} for n, s in langs]},
        "defaultBranchRef": {"name": "main"} if has_branch else None,
    }


def fake_gql(repos, history):
    """history: {repo name: [authoredDate, ...]}; returns one page per call."""
    def gql(query, variables):
        if "repositories(" in query:
            return {"user": {"repositories": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                              "nodes": repos}}}
        nodes = [{"authoredDate": d} for d in history.get(variables["name"], [])]
        return {"repository": {"defaultBranchRef": {"target": {"history": {
            "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}}}}}
    return gql


@pytest.mark.parametrize("text,expected", [
    ("+05:30", dt.timedelta(hours=5, minutes=30)),
    ("-04:00", dt.timedelta(hours=-4)),
    ("", dt.timedelta(0)),
    ("IST", dt.timedelta(0)),
])
def test_parse_offset(text, expected):
    assert parse_offset(text) == expected


def test_local_date_shifts_late_utc_commit_into_next_ist_day():
    assert local_date("2026-11-17T20:00:00Z", parse_offset("+05:30")) == "2026-11-18"


def test_daily_series_zero_fills_gaps():
    out = daily_series({"2026-01-02": 3}, dt.date(2026, 1, 1), dt.date(2026, 1, 3))
    assert out == [("2026-01-01", 0), ("2026-01-02", 3), ("2026-01-03", 0)]


def test_company_stats_aggregates_across_repos_regardless_of_author():
    repos = [
        repo("a", "2026-01-10T00:00:00Z", stars=2, prs=3, issues=1, langs=[("Python", 100), ("Shell", 5)]),
        repo("b", "2025-06-01T00:00:00Z", stars=1, prs=1, langs=[("Python", 50), ("Dart", 80)]),
        repo("empty", "2026-03-01T00:00:00Z", has_branch=False),
    ]
    history = {"a": ["2026-12-04T10:00:00Z", "2026-12-04T11:00:00Z"], "b": ["2026-12-05T01:00:00Z"]}

    stats = company_stats(fake_gql(repos, history), "acme", TODAY, "+05:30")

    assert stats["repos"] == 3
    assert stats["stars"] == 3 and stats["prs"] == 4 and stats["issues"] == 1
    assert stats["commits"] == 3
    assert stats["contributed"] == 2
    assert stats["languages"][0] == ("Python", 150)
    assert dict(stats["days"])["2026-12-04"] == 2
    assert dict(stats["days"])["2026-12-05"] == 1
    assert stats["created"] == dt.date(2025, 6, 1)
    assert stats["last_year_total"] == 3
    assert stats["last_year"][-1][0] == TODAY.isoformat()


def test_company_stats_fails_loudly_when_token_sees_no_repos():
    with pytest.raises(RuntimeError, match="no repos visible"):
        company_stats(fake_gql([], {}), "acme", TODAY)
