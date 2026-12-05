"""Company-wide stats: activity across every repo the account owns, whoever authored it.

GitHub's contribution calendar only credits commits to the account that authored them.
When a company account owns the repos but people commit from personal accounts, the
calendar stays empty. This module rebuilds the same numbers from the repos themselves:
commits per day on each default branch, pull requests, issues, stars and languages.

Private repos are only visible when the token can read them (a fine-grained token with
read-only Contents + Metadata on all repos, passed as PROFILE_TOKEN in CI).
"""
import datetime as dt
import re

REPO_PAGE = """query($login:String!,$after:String){user(login:$login){repositories(
  ownerAffiliations:OWNER,isFork:false,first:50,after:$after){pageInfo{hasNextPage endCursor}
  nodes{name createdAt stargazerCount pullRequests{totalCount} issues{totalCount}
    languages(first:12,orderBy:{field:SIZE,direction:DESC}){edges{size node{name}}}
    defaultBranchRef{name}}}}}"""

HISTORY_PAGE = """query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){
  defaultBranchRef{target{... on Commit{history(first:100,after:$after){
    pageInfo{hasNextPage endCursor} nodes{authoredDate}}}}}}}"""

MAX_PAGES = 50  # per listing; caps runtime at 5,000 commits per repo


def parse_offset(text: str) -> dt.timedelta:
    """'+05:30' -> timedelta(hours=5, minutes=30). Empty or invalid -> UTC."""
    m = re.fullmatch(r"([+-])(\d{2}):(\d{2})", (text or "").strip())
    if not m:
        return dt.timedelta(0)
    sign = 1 if m.group(1) == "+" else -1
    return sign * dt.timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))


def local_date(stamp: str, offset: dt.timedelta) -> str:
    return (dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")) + offset).date().isoformat()


def list_repos(gql, login: str) -> list:
    repos, cursor = [], None
    for _ in range(MAX_PAGES):
        page = gql(REPO_PAGE, {"login": login, "after": cursor})["user"]["repositories"]
        repos.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    return repos


def commit_dates(gql, owner: str, name: str) -> list:
    dates, cursor = [], None
    for _ in range(MAX_PAGES):
        repo = gql(HISTORY_PAGE, {"owner": owner, "name": name, "after": cursor})["repository"]
        ref = (repo or {}).get("defaultBranchRef")
        if not ref or not ref.get("target"):
            return dates  # empty repo
        hist = ref["target"]["history"]
        dates.extend(n["authoredDate"] for n in hist["nodes"])
        if not hist["pageInfo"]["hasNextPage"]:
            break
        cursor = hist["pageInfo"]["endCursor"]
    return dates


def daily_series(counts: dict, start: dt.date, end: dt.date) -> list:
    """Every day from start to end inclusive as (iso date, count), zero-filled."""
    out, d = [], start
    while d <= end:
        out.append((d.isoformat(), counts.get(d.isoformat(), 0)))
        d += dt.timedelta(days=1)
    return out


def company_stats(gql, login: str, today: dt.date, utc_offset: str = "") -> dict:
    """Stats fields that replace the per-user ones from fetch_github."""
    offset = parse_offset(utc_offset)
    repos = list_repos(gql, login)
    if not repos:
        raise RuntimeError(f"no repos visible for {login}")

    counts, langs, active = {}, {}, 0
    for r in repos:
        dates = commit_dates(gql, login, r["name"]) if r.get("defaultBranchRef") else []
        active += 1 if dates else 0
        for stamp in dates:
            day = local_date(stamp, offset)
            counts[day] = counts.get(day, 0) + 1
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]] = langs.get(e["node"]["name"], 0) + e["size"]

    created = min(dt.datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00")).date() for r in repos)
    first = min([created] + [dt.date.fromisoformat(k) for k in counts])
    days = daily_series(counts, first, today)
    year_start = today - dt.timedelta(days=364 + (today.weekday() + 1) % 7)
    last = [(k, v) for k, v in days if k >= year_start.isoformat()]
    return {
        "created": first,
        "repos": len(repos),
        "stars": sum(r["stargazerCount"] for r in repos),
        "prs": sum(r["pullRequests"]["totalCount"] for r in repos),
        "issues": sum(r["issues"]["totalCount"] for r in repos),
        "contributed": active,
        "commits": sum(counts.values()),
        "languages": sorted(langs.items(), key=lambda kv: -kv[1]),
        "days": days,
        "last_year": last,
        "last_year_total": sum(v for _, v in last),
    }
