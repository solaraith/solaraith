#!/usr/bin/env python3
"""Render the animated SVG cards for the GitHub profile README.

    python profile/render.py            # animated cards
    STATIC=1 python profile/render.py   # final frame only, no animation

Reads GITHUB_TOKEN for the GraphQL API. Without it (or when a request fails)
every card that would show API data falls back to clearly labelled sample data.

Every card is self-contained for GitHub's image sandbox: no script, one inline
<style> block (CSS keyframes) plus SMIL, fonts subset to the exact characters
used and embedded as base64 WOFF, every image embedded as a data URI.
"""
import base64
import datetime as dt
import io
import json
import math
import os
import random
import re
import sys
import urllib.error
import urllib.request

from fontTools import subset as ftsubset
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter

from repo_activity import company_stats

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CARDS = os.path.join(HERE, "cards")
FONT_DIR = os.path.join(HERE, "fonts")
STATIC = os.environ.get("STATIC", "") == "1"
TOKEN = os.environ.get("PROFILE_TOKEN") or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
TODAY = dt.date.today()

# ----------------------------------------------------------------------------
# palette
# ----------------------------------------------------------------------------
BG, BORDER, TEXT, MUTED = "#0F1012", "#26292E", "#F3EEE6", "#A29C94"
TANG, BUTTER, SAGE, BLUSH = "#FF8A3D", "#FFD45C", "#8FD694", "#FF9EB1"
INK, PANEL, SAND = "#0F1012", "#16171A", "#E8C9A0"
HEAT = ["#1C1E22", "#2E4429", "#4C7A38", "#8FD694", "#FFD45C", "#FF8A3D"]
ACCENTS = [TANG, BLUSH, SAGE, BUTTER]
SLICE_COLORS = [TANG, BUTTER, SAGE, BLUSH, SAND, "#C7B8A6", "#6E6962"]
W, HALF = 1280, 630


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def f1(v):
    """Compact number formatting for coordinates."""
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def hexc(c):
    return "#%02X%02X%02X" % tuple(max(0, min(255, round(v))) for v in c)


def mix(a, b, t):
    a, b = rgb(a), rgb(b)
    return hexc(tuple(a[i] + (b[i] - a[i]) * t for i in range(3)))


def lum(h):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb(h)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def on_light(h):
    """Brand colour readable on a cream surface: darken very light colours."""
    h = "#" + h.lstrip("#")
    t = 0.0
    out = h
    while lum(out) > 0.32 and t < 0.9:
        t += 0.08
        out = mix(h, "#1A1714", t)
    return out


def on_dark(h):
    """Brand colour readable on charcoal: lift very dark colours."""
    h = "#" + h.lstrip("#")
    if lum(h) < 0.03:
        return TEXT
    t = 0.0
    out = h
    while lum(out) < 0.2 and t < 0.9:
        t += 0.1
        out = mix(h, TEXT, t)
    return out


def human(n):
    n = int(n)
    if n >= 1_000_000:
        return f"{n / 1e6:.1f}".rstrip("0").rstrip(".") + "M"
    if n >= 10_000:
        return f"{n / 1e3:.1f}".rstrip("0").rstrip(".") + "k"
    return f"{n:,}"


def pct(t, total):
    return f"{100 * t / total:.3f}".rstrip("0").rstrip(".") + "%"


# ----------------------------------------------------------------------------
# fonts: exact metrics from hmtx, subset per card, embedded as base64 WOFF
# ----------------------------------------------------------------------------
FONT_FILES = {
    "b5": ("bricolage-grotesque", "bricolage-grotesque-latin-500-normal.woff", "BG", 500),
    "b7": ("bricolage-grotesque", "bricolage-grotesque-latin-700-normal.woff", "BG", 700),
    "b8": ("bricolage-grotesque", "bricolage-grotesque-latin-800-normal.woff", "BG", 800),
    "m": ("fragment-mono", "fragment-mono-latin-400-normal.woff", "FM", 400),
}


def http_get(url, headers=None, data=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "profile-cards/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Font:
    def __init__(self, key):
        pkg, fname, self.family, self.weight = FONT_FILES[key]
        self.path = os.path.join(FONT_DIR, fname)
        if not os.path.exists(self.path):  # pull from the @fontsource npm package via jsDelivr
            os.makedirs(FONT_DIR, exist_ok=True)
            data = http_get(f"https://cdn.jsdelivr.net/npm/@fontsource/{pkg}@5/files/{fname}")
            with open(self.path, "wb") as fh:
                fh.write(data)
        self.tt = TTFont(self.path)
        self.cmap = self.tt.getBestCmap()
        self.hmtx = self.tt["hmtx"].metrics
        self.upm = self.tt["head"].unitsPerEm
        self._cache = {}

    def adv(self, ch):
        g = self.cmap.get(ord(ch))
        if g is None:
            g = self.cmap.get(ord("?"))
        return self.hmtx[g][0]

    def width(self, s, size, ls=0.0):
        return sum(self.adv(c) for c in s) * size / self.upm + ls * len(s)

    def has(self, ch):
        return ord(ch) in self.cmap

    def data_uri(self, chars):
        key = "".join(sorted(chars))
        if key not in self._cache:
            opts = ftsubset.Options()
            opts.flavor = "woff"
            opts.layout_features = []  # no kerning / ligatures: browser layout == hmtx layout
            opts.hinting = False
            opts.desubroutinize = True
            opts.notdef_outline = True
            opts.name_IDs = [1, 2]
            f = TTFont(self.path)
            sub = ftsubset.Subsetter(opts)
            sub.populate(text=key + " ")
            sub.subset(f)
            f.flavor = "woff"
            buf = io.BytesIO()
            f.save(buf)
            self._cache[key] = "data:font/woff;base64," + base64.b64encode(buf.getvalue()).decode()
        return self._cache[key]


FONTS = {k: Font(k) for k in FONT_FILES}


def tw(s, f="b5", size=16, ls=0.0):
    return FONTS[f].width(s, size, ls)


def fit_size(s, f, size, max_w, ls=0.0):
    w = tw(s, f, size, ls)
    return size if w <= max_w else size * max_w / w


def wrap(s, f, size, max_w):
    lines, cur = [], ""
    for word in s.split():
        trial = (cur + " " + word).strip()
        if tw(trial, f, size) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def ellipsize(s, f, size, max_w):
    if tw(s, f, size) <= max_w:
        return s
    while s and tw(s + "…", f, size) > max_w:
        s = s[:-1]
    return s.rstrip() + "…"


# ----------------------------------------------------------------------------
# brand icons (simple-icons path data, 24x24 viewBox)
# ----------------------------------------------------------------------------
with open(os.path.join(HERE, "icons.json"), encoding="utf-8") as fh:
    ICONS = json.load(fh)["icons"]


def icon_path(slug, x, y, size, fill, extra=""):
    ic = ICONS.get(slug)
    if not ic:
        return ""
    s = size / 24
    return f'<path transform="translate({f1(x)} {f1(y)}) scale({f1(s)})" d="{ic["path"]}" fill="{fill}"{extra}/>'


def brand(slug):
    return "#" + ICONS.get(slug, {}).get("hex", "A29C94")


def title_of(slug):
    return ICONS.get(slug, {}).get("title", slug)


# ----------------------------------------------------------------------------
# card shell
# ----------------------------------------------------------------------------
BASE_CSS = (
    ".b5{font-family:BG;font-weight:500}.b7{font-family:BG;font-weight:700}"
    ".b8{font-family:BG;font-weight:800}.m{font-family:FM;font-weight:400}"
    "text{font-kerning:none;font-variant-ligatures:none;white-space:pre}"
    ".fb{transform-box:fill-box;transform-origin:center}"
    ".nosmil{display:none}"
)
REDUCED = ("@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}"
           ".smil{display:none}.nosmil{display:inline}}")


class Card:
    def __init__(self, name, w, h, label, bg=BG, border=BORDER, sample=False):
        self.name, self.w, self.h, self.label = name, w, h, label
        self.bg, self.border, self.sample = bg, border, sample
        self.defs, self.css, self.body = [], [], []
        self.chars = {k: set() for k in FONTS}
        self._id = 0

    def uid(self, p="i"):
        self._id += 1
        return f"{p}{self._id}"

    def text(self, x, y, s, f="b5", size=16, fill=TEXT, anchor="start", ls=0.0, cls="", attrs=""):
        s = str(s)
        self.chars[f].update(s)
        c = f"{f} {cls}".strip()
        a = f' text-anchor="{anchor}"' if anchor != "start" else ""
        l = f' letter-spacing="{f1(ls)}"' if ls else ""
        return (f'<text x="{f1(x)}" y="{f1(y)}" class="{c}" font-size="{f1(size)}" fill="{fill}"{a}{l}{attrs}>'
                f"{esc(s)}</text>")

    def use_chars(self, f, s):
        self.chars[f].update(s)

    def add(self, *parts):
        self.body.extend(p for p in parts if p)

    def sample_chip(self, x=None, y=24, dark=False):
        label = "SAMPLE DATA"
        wdt = tw(label, "m", 11, 1.2) + 22
        x = (self.w - wdt - 24) if x is None else x
        col = INK if dark else BUTTER
        self.add(f'<g><rect x="{f1(x)}" y="{y}" width="{f1(wdt)}" height="22" rx="11" fill="none" '
                 f'stroke="{col}" stroke-opacity=".7"/>'
                 + self.text(x + wdt / 2, y + 15, label, "m", 11, col, "middle", 1.2) + "</g>")

    def header(self, num, title, sub=None):
        self.add(self.text(40, 46, f"{num:02d} /", "m", 13, MUTED, ls=1),
                 self.text(40 + tw(f"{num:02d} /", "m", 13, 1) + 10, 47, title, "b7", 24, TEXT))
        if sub:
            self.add(self.text(40, 70, sub, "m", 13, MUTED))

    def render(self):
        faces = []
        for k, chars in self.chars.items():
            if chars:
                fnt = FONTS[k]
                faces.append(f"@font-face{{font-family:{fnt.family};font-weight:{fnt.weight};"
                             f"src:url({fnt.data_uri(chars)}) format('woff')}}")
        css = "".join(faces) + BASE_CSS + ("" if STATIC else "".join(self.css)) + REDUCED
        if STATIC:
            css += "*{animation:none!important}"
        r = 18
        shell = (f'<rect x=".5" y=".5" width="{self.w - 1}" height="{self.h - 1}" rx="{r}" fill="{self.bg}"'
                 + (f' stroke="{self.border}"' if self.border else "") + "/>")
        clip = (f'<clipPath id="cardclip"><rect x="1" y="1" width="{self.w - 2}" height="{self.h - 2}" '
                f'rx="{r - 1}"/></clipPath>')
        return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                f'width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" role="img" '
                f'aria-label="{esc(self.label)}"><title>{esc(self.label)}</title>'
                f"<style>{css}</style><defs>{clip}{''.join(self.defs)}</defs>{shell}"
                f'<g clip-path="url(#cardclip)">{"".join(self.body)}</g></svg>')

    def save(self):
        os.makedirs(CARDS, exist_ok=True)
        out = self.render()
        path = os.path.join(CARDS, self.name + ".svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(out)
        print(f"  {self.name + '.svg':<22} {len(out) / 1024:7.1f} KB")
        return path


def kf(name, frames):
    """frames: list of (percent, css). Returns an @keyframes rule."""
    return f"@keyframes {name}{{" + "".join(f"{f1(p)}%{{{c}}}" for p, c in frames) + "}"


def smil(el):
    return "" if STATIC else el


# ----------------------------------------------------------------------------
# data: GitHub GraphQL + achievements page + avatar, with labelled samples
# ----------------------------------------------------------------------------
def gql(query, variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    raw = http_get("https://api.github.com/graphql", data=body, headers={
        "Authorization": f"bearer {TOKEN}", "Content-Type": "application/json"})
    out = json.loads(raw)
    if out.get("errors"):
        raise RuntimeError(out["errors"][0].get("message", "GraphQL error"))
    return out["data"]


CAL = "contributionCalendar{totalContributions weeks{contributionDays{date contributionCount}}}"


def fetch_github(login):
    base = gql("""query($login:String!){user(login:$login){
      login name createdAt avatarUrl(size:320)
      followers{totalCount} pullRequests{totalCount} issues{totalCount}
      repositoriesContributedTo(contributionTypes:[COMMIT,PULL_REQUEST,ISSUE,REPOSITORY]){totalCount}
      repositories(ownerAffiliations:OWNER){totalCount}
      last:contributionsCollection{%s}}}""" % CAL, {"login": login})["user"]
    if not base:
        raise RuntimeError(f"user {login} not found")
    created = dt.datetime.fromisoformat(base["createdAt"].replace("Z", "+00:00")).date()

    # every year since the account was created: commits + full calendar for streaks
    parts = []
    for y in range(created.year, TODAY.year + 1):
        frm = f"{y}-01-01T00:00:00Z"
        to = f"{y}-12-31T23:59:59Z" if y < TODAY.year else dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        parts.append(f'y{y}:contributionsCollection(from:"{frm}",to:"{to}"){{totalCommitContributions '
                     f"restrictedContributionsCount {CAL}}}")
    years = gql("query($login:String!){user(login:$login){%s}}" % " ".join(parts), {"login": login})["user"]
    days, commits = {}, 0
    for v in years.values():
        commits += v["totalCommitContributions"] + v["restrictedContributionsCount"]
        for wk in v["contributionCalendar"]["weeks"]:
            for d in wk["contributionDays"]:
                days[d["date"]] = d["contributionCount"]

    # owned non-fork repos: stars + languages by bytes
    stars, langs, cursor, owned = 0, {}, None, 0
    for _ in range(10):
        page = gql("""query($login:String!,$after:String){user(login:$login){repositories(
          ownerAffiliations:OWNER,isFork:false,first:100,after:$after){pageInfo{hasNextPage endCursor}
          nodes{stargazerCount languages(first:12,orderBy:{field:SIZE,direction:DESC}){edges{size node{name}}}}}}}""",
                   {"login": login, "after": cursor})["user"]["repositories"]
        for n in page["nodes"]:
            owned += 1
            stars += n["stargazerCount"]
            for e in n["languages"]["edges"]:
                langs[e["node"]["name"]] = langs.get(e["node"]["name"], 0) + e["size"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    last = [(d["date"], d["contributionCount"]) for wk in base["last"]["contributionCalendar"]["weeks"]
            for d in wk["contributionDays"]]
    return {
        "login": base["login"], "name": base["name"] or base["login"], "created": created,
        "avatar_url": base["avatarUrl"], "followers": base["followers"]["totalCount"],
        "prs": base["pullRequests"]["totalCount"], "issues": base["issues"]["totalCount"],
        "contributed": base["repositoriesContributedTo"]["totalCount"],
        "repos": base["repositories"]["totalCount"], "stars": stars, "commits": commits,
        "languages": sorted(langs.items(), key=lambda kv: -kv[1]),
        "days": sorted(days.items()), "last_year": last,
        "last_year_total": base["last"]["contributionCalendar"]["totalContributions"],
        "sample": False,
    }


def sample_github(login):
    rnd = random.Random(7)
    created = TODAY.replace(year=TODAY.year - 3, month=8, day=14)
    days, d = [], created
    while d <= TODAY:
        wk = d.weekday() >= 5
        season = 0.55 + 0.45 * math.sin(d.toordinal() / 58.0)
        p = (0.42 if wk else 0.78) * (0.55 + 0.45 * season)
        c = 0 if rnd.random() > p else max(1, int(rnd.expovariate(1 / (2.5 + 6 * season))))
        if TODAY - d < dt.timedelta(days=23) or dt.timedelta(days=160) < TODAY - d < dt.timedelta(days=208):
            c = max(c, 1 + rnd.randint(0, 6))
        days.append((d.isoformat(), c))
        d += dt.timedelta(days=1)
    start = TODAY - dt.timedelta(days=364 + (TODAY.weekday() + 1) % 7)
    last = [(k, v) for k, v in days if k >= start.isoformat()]
    return {
        "login": login, "name": None, "created": created, "avatar_url": None,
        "followers": 128, "prs": 164, "issues": 57, "contributed": 23, "repos": 42, "stars": 316,
        "commits": 1873,
        "languages": [("TypeScript", 1_420_000), ("Python", 1_130_000), ("Java", 640_000),
                      ("C++", 410_000), ("JavaScript", 260_000), ("Go", 120_000), ("Shell", 60_000)],
        "days": days, "last_year": last, "last_year_total": sum(v for _, v in last), "sample": True,
    }


ACH_NAMES = ["Pull Shark", "Quickdraw", "YOLO", "Starstruck", "Pair Extraordinaire", "Galaxy Brain",
             "Pull Shark", "Open Sourcerer", "Heart On Your Sleeve", "Public Sponsor",
             "Arctic Code Vault Contributor", "Mars 2020 Contributor"]


def fetch_achievements(login):
    raw = http_get(f"https://github.com/{login}?tab=achievements",
                   headers={"Accept": "text/html", "Accept-Language": "en"}).decode("utf-8", "replace")
    found, seen = [], set()
    for m in re.finditer(r'alt="Achievement: ([^"]+)"', raw):
        name = re.sub(r"\s+", " ", m.group(1)).strip()
        if name in seen:
            continue
        seen.add(name)
        tail = raw[m.end():m.end() + 1500]
        nxt = tail.find('alt="Achievement:')
        tail = tail if nxt < 0 else tail[:nxt]
        t = re.search(r"achievement-tier-label[^>]*>\s*(x\d)\s*<", tail)
        found.append((name, t.group(1) if t else ""))
    if not found:
        raise RuntimeError("no achievements parsed")
    return found


SAMPLE_ACH = [("Pull Shark", "x3"), ("Pair Extraordinaire", "x2"), ("Quickdraw", ""), ("YOLO", ""),
              ("Starstruck", "x2"), ("Galaxy Brain", ""), ("Open Sourcerer", "")]


def sample_avatar():
    """A warm abstract placeholder portrait (used when the real avatar cannot be fetched)."""
    s = 320
    im = Image.new("RGB", (s, s), "#2A2420")
    dr = ImageDraw.Draw(im)
    for i in range(s):
        dr.line([(0, i), (s, i)], fill=mix("#FF8A3D", "#3B2A22", i / s))
    dr.ellipse([88, 60, 232, 214], fill="#F1C7A0")
    dr.ellipse([60, 196, 260, 420], fill="#1F2A24")
    dr.pieslice([80, 40, 240, 170], 180, 360, fill="#2B1D16")
    dr.ellipse([128, 128, 142, 140], fill="#2B1D16")
    dr.ellipse([178, 128, 192, 140], fill="#2B1D16")
    dr.arc([136, 150, 184, 186], 20, 160, fill="#8A4B2A", width=4)
    return im.filter(ImageFilter.GaussianBlur(1.2))


def load_avatar(data):
    url = data.get("avatar_url") or f"https://github.com/{data['login']}.png?size=320"
    try:
        im = Image.open(io.BytesIO(http_get(url))).convert("RGB")
        return im, False
    except Exception as e:  # noqa: BLE001
        print(f"  avatar: falling back to sample ({e})")
        return sample_avatar(), True


def img_uri(im, size, q=82):
    im = im.copy()
    im.thumbnail((size, size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=q, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def streaks(days):
    """Returns total, current (len, start, end), longest (len, start, end) from sorted (date, count)."""
    total = sum(c for _, c in days)
    dd = [(dt.date.fromisoformat(d), c) for d, c in days if dt.date.fromisoformat(d) <= TODAY]
    best, run, run_start = (0, None, None), 0, None
    for d, c in dd:
        if c > 0:
            run += 1
            run_start = run_start or d
            if run > best[0]:
                best = (run, run_start, d)
        else:
            run, run_start = 0, None
    cur, end, i = 0, None, len(dd) - 1
    if i >= 0 and dd[i][1] == 0:  # today without contributions yet does not break the streak
        i -= 1
    start = None
    while i >= 0 and dd[i][1] > 0:
        cur += 1
        end = end or dd[i][0]
        start = dd[i][0]
        i -= 1
    return total, (cur, start, end), best


def gh_rank(d):
    """github-readme-stats style percentile, clamped to S .. B."""
    def exp_cdf(x):
        return 1 - 2 ** -x

    def log_cdf(x):
        return x / (1 + x)
    parts = [(2, exp_cdf(d["commits"] / 250)), (3, exp_cdf(d["prs"] / 50)), (1, exp_cdf(d["issues"] / 25)),
             (4, log_cdf(d["stars"] / 50)), (1, log_cdf(d["followers"] / 10))]
    tw_ = sum(w for w, _ in parts)
    percentile = (1 - sum(w * v for w, v in parts) / tw_) * 100
    for cut, lvl in [(1, "S"), (12.5, "A+"), (25, "A"), (37.5, "A-"), (50, "B+")]:
        if percentile <= cut:
            return lvl, percentile
    return "B", percentile


def load_data(cfg):
    login = (os.environ.get("GH_USER") or os.environ.get("GITHUB_REPOSITORY_OWNER") or cfg["username"]).strip()
    data = None
    if TOKEN:
        try:
            data = fetch_github(login)
        except Exception as e:  # noqa: BLE001
            print(f"  GraphQL failed, using sample data: {e}")
        if data and cfg.get("stats_source") == "repos":
            try:
                data = {**data, **company_stats(gql, login, TODAY, cfg.get("utc_offset", ""))}
                print(f"  company stats: {data['repos']} repos, {data['commits']} commits")
            except Exception as e:  # noqa: BLE001
                print(f"  company stats failed, keeping account stats: {e}")
    else:
        print("  no GITHUB_TOKEN: using sample data")
    data = data or sample_github(login)
    data["name"] = cfg.get("name") if cfg.get("name") and "Your Name" not in cfg["name"] else (
        data["name"] or cfg.get("name") or login)
    try:
        data["achievements"], data["ach_sample"] = fetch_achievements(login), False
    except Exception as e:  # noqa: BLE001
        print(f"  achievements: falling back to sample ({e})")
        data["achievements"], data["ach_sample"] = SAMPLE_ACH, True
    data["avatar"], data["avatar_sample"] = load_avatar(data)
    data["years"] = max(1, (TODAY - data["created"]).days // 365)
    data["rank"], data["percentile"] = gh_rank(data)
    return data


# ----------------------------------------------------------------------------
# shared drawing helpers
# ----------------------------------------------------------------------------
def rrect(x, y, w, h, tl, tr, br, bl):
    return (f"M{f1(x + tl)} {f1(y)}H{f1(x + w - tr)}Q{f1(x + w)} {f1(y)} {f1(x + w)} {f1(y + tr)}"
            f"V{f1(y + h - br)}Q{f1(x + w)} {f1(y + h)} {f1(x + w - br)} {f1(y + h)}H{f1(x + bl)}"
            f"Q{f1(x)} {f1(y + h)} {f1(x)} {f1(y + h - bl)}V{f1(y + tl)}Q{f1(x)} {f1(y)} {f1(x + tl)} {f1(y)}Z")


def poly(pts):
    return " ".join(f"{f1(x)},{f1(y)}" for x, y in pts)


def spans(card, x, y, parts, f="m", size=16, anchor="start"):
    """One <text> with coloured tspans: parts = [(text, colour), ...]."""
    out = []
    for s, col in parts:
        card.use_chars(f, s)
        out.append(f'<tspan fill="{col}">{esc(s)}</tspan>')
    a = f' text-anchor="{anchor}"' if anchor != "start" else ""
    return f'<text x="{f1(x)}" y="{f1(y)}" class="{f}" font-size="{f1(size)}"{a}>{"".join(out)}</text>'


GLYPH_ICONS = {
    "pin": '<path d="M9 1.6a6 6 0 0 1 6 6c0 4.4-6 9.9-6 9.9s-6-5.5-6-9.9a6 6 0 0 1 6-6z" fill="none" '
           'stroke-width="1.8"/><circle cx="9" cy="7.6" r="2.1" fill="none" stroke-width="1.8"/>',
    "cap": '<path d="M1 6.6 9 3l8 3.6-8 3.6z M4.4 8.3v4.1c1.6 1.7 7.6 1.7 9.2 0V8.3 M17 6.6v4.6" fill="none" '
           'stroke-width="1.7" stroke-linejoin="round"/>',
    "spark": '<path d="M9 1.4 10.9 7.1 16.6 9 10.9 10.9 9 16.6 7.1 10.9 1.4 9 7.1 7.1Z" fill="none" '
             'stroke-width="1.7" stroke-linejoin="round"/>',
}


def glyph_icon(name, x, y, col):
    return f'<g transform="translate({f1(x)} {f1(y)})" stroke="{col}" stroke-linecap="round">{GLYPH_ICONS[name]}</g>'


def heat_levels(values):
    """Map counts to heat indices 0..5 using quantiles of the non-zero values."""
    nz = sorted(v for v in values if v > 0)
    if not nz:
        return lambda v: 0
    qs = [nz[min(len(nz) - 1, int(len(nz) * q))] for q in (0.25, 0.5, 0.75, 0.92)]

    def lvl(v):
        if v <= 0:
            return 0
        return 1 + sum(v > q for q in qs)
    return lvl


# ----------------------------------------------------------------------------
# (1) header
# ----------------------------------------------------------------------------
def card_header(cfg, d):
    H = 430
    c = Card("header", W, H, f"{d['name']}: GitHub profile header", sample=d["sample"])
    cx, cy, R = 215, 215, 100

    # --- halo: 52 weekly contribution bars ------------------------------------
    last = [v for _, v in d["last_year"]]
    weeks = [sum(last[i:i + 7]) for i in range(0, len(last), 7)][-52:]
    weeks = [0] * (52 - len(weeks)) + weeks
    lvl, mx = heat_levels(weeks), max(weeks) or 1
    halo = []
    for i, v in enumerate(weeks):
        ln = 5 + 30 * (v / mx) ** 0.75
        col = HEAT[max(1, lvl(v))] if v else "#2A2D33"
        halo.append(f'<g transform="rotate({f1(i * 360 / 52)} {cx} {cy})"><rect class="hb" x="{f1(cx - 2.4)}" '
                    f'y="{f1(cy - 121 - ln)}" width="4.8" height="{f1(ln)}" rx="2.4" fill="{col}" '
                    f'style="animation-delay:{f1(i * 0.025)}s,{f1(1.6 + i * 4 / 52)}s"/></g>')
    c.css.append(".hb{transform-box:fill-box;transform-origin:50% 100%;"
                 "animation:hgrow .9s cubic-bezier(.2,.8,.2,1.2) both,hwave 4s ease-in-out infinite}"
                 + kf("hgrow", [(0, "transform:scaleY(0)"), (100, "transform:scaleY(1)")])
                 + kf("hwave", [(0, "transform:scaleY(1)"), (12, "transform:scaleY(1.28)"),
                                (26, "transform:scaleY(1)"), (100, "transform:scaleY(1)")]))
    c.add(f'<g>{"".join(halo)}</g>')

    # --- orbit of tech logos on a dashed circle -------------------------------
    orb_r = 186
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{orb_r}" fill="none" stroke="#3A3D44" stroke-width="1.2" '
          'stroke-dasharray="2 7"/>')
    items = []
    orbit = cfg.get("orbit", [])[:8]
    for i, slug in enumerate(orbit):
        a = -math.pi / 2 + i * 2 * math.pi / len(orbit)
        x, y = cx + orb_r * math.cos(a), cy + orb_r * math.sin(a)
        items.append(f'<g transform="translate({f1(x)} {f1(y)})"><g class="cr">'
                     f'<circle r="18" fill="{PANEL}" stroke="{BORDER}" stroke-width="1.2"/>'
                     + icon_path(slug, -9.5, -9.5, 19, on_dark(brand(slug))) + "</g></g>")
    c.css.append(f".orb{{transform-origin:{cx}px {cy}px;animation:spin 46s linear infinite}}"
                 ".cr{transform-box:fill-box;transform-origin:center;animation:spin 46s linear infinite reverse}"
                 + kf("spin", [(0, "transform:rotate(0deg)"), (100, "transform:rotate(360deg)")]))
    c.add(f'<g class="orb">{"".join(items)}</g>')

    # --- spinning gradient ring ----------------------------------------------
    c.defs.append(f'<linearGradient id="ring" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{TANG}"/>'
                  f'<stop offset=".5" stop-color="{BUTTER}"/><stop offset="1" stop-color="{SAGE}"/></linearGradient>')
    c.css.append(f".ring{{transform-origin:{cx}px {cy}px;animation:spin 9s linear infinite}}")
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{R + 9}" fill="{BG}"/>',
          f'<g class="ring"><circle cx="{cx}" cy="{cy}" r="{R + 8}" fill="none" stroke="url(#ring)" '
          f'stroke-width="5" stroke-dasharray="520 160" stroke-linecap="round"/>'
          f'<circle cx="{cx}" cy="{cy}" r="{R + 8}" fill="none" stroke="url(#ring)" stroke-opacity=".25" '
          'stroke-width="5"/></g>')

    # --- mosaic avatar: ~450 tiles sampled from the photo -----------------------
    im = d["avatar"]
    side = min(im.size)
    im = im.crop(((im.width - side) // 2, (im.height - side) // 2,
                  (im.width + side) // 2, (im.height + side) // 2))
    n = 24
    step = 2 * R / n
    small = im.resize((n, n), Image.BOX)
    rnd = random.Random(42)
    tiles = []
    for gy in range(n):
        for gx in range(n):
            tx, ty = cx - R + gx * step, cy - R + gy * step
            dx, dy = tx + step / 2 - cx, ty + step / 2 - cy
            dist = math.hypot(dx, dy)
            if dist > R - step * 0.15:
                continue
            col = hexc(small.getpixel((gx, gy)))
            ang = math.atan2(dy, dx) + rnd.uniform(-0.9, 0.9)
            fly = rnd.uniform(90, 260)
            st = (f"--dx:{f1(math.cos(ang) * fly)}px;--dy:{f1(math.sin(ang) * fly)}px;"
                  f"--r:{rnd.randint(-200, 200)}deg;animation-delay:{f1(dist / R * 0.9 + rnd.uniform(0, .25))}s")
            tiles.append(f'<rect class="tl" x="{f1(tx + .35)}" y="{f1(ty + .35)}" width="{f1(step - .7)}" '
                         f'height="{f1(step - .7)}" rx="1.3" fill="{col}" style="{st}"/>')
    hid = "transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.2);opacity:0"
    c.css.append(".tl{transform-box:fill-box;transform-origin:center;"
                 "animation:asm 14s cubic-bezier(.25,.8,.25,1) infinite both}"
                 + kf("asm", [(0, hid), (17, "transform:none;opacity:1"), (79, "transform:none;opacity:1"),
                              (92, hid), (100, hid)])
                 + ".ph{animation:ph 14s ease-in-out infinite both}"
                 + kf("ph", [(0, "opacity:0"), (25, "opacity:0"), (33, "opacity:1"), (74, "opacity:1"),
                             (80, "opacity:0"), (100, "opacity:0")])
                 + ".scan{animation:scan 14s ease-in-out infinite both}"
                 + kf("scan", [(0, "transform:translateY(-150px);opacity:0"), (37, "transform:translateY(-150px);opacity:0"),
                               (39, "opacity:1"), (53, "transform:translateY(150px);opacity:1"),
                               (55, "transform:translateY(150px);opacity:0"), (100, "transform:translateY(150px);opacity:0")]))
    c.defs.append(f'<clipPath id="av"><circle cx="{cx}" cy="{cy}" r="{R}"/></clipPath>'
                  '<linearGradient id="scang" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFF" stop-opacity="0"/>'
                  f'<stop offset=".5" stop-color="{BUTTER}" stop-opacity=".55"/>'
                  '<stop offset=".56" stop-color="#FFF" stop-opacity=".9"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/>'
                  "</linearGradient>")
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{R}" fill="#16171A"/>',
          f'<g>{"".join(tiles)}</g>',
          f'<circle cx="{cx}" cy="{cy}" r="{R + 2.6}" fill="none" stroke="{BG}" stroke-width="5.2"/>',
          f'<g clip-path="url(#av)"><image class="ph" href="{img_uri(im, 240)}" x="{cx - R}" y="{cy - R}" '
          f'width="{2 * R}" height="{2 * R}" preserveAspectRatio="xMidYMid slice"/>'
          f'<rect class="scan" x="{cx - R}" y="{cy - 30}" width="{2 * R}" height="60" fill="url(#scang)" opacity="0"/></g>')

    # --- status bubble -----------------------------------------------------------
    status = cfg.get("status", "")
    if status:
        bw = tw(status, "m", 13) + 42
        bx, by = cx + 34, cy + 92
        c.css.append(".pulse{transform-box:fill-box;transform-origin:center;animation:pulse 2s ease-out infinite}"
                     + kf("pulse", [(0, "transform:scale(1);opacity:.8"), (100, "transform:scale(2.6);opacity:0")]))
        c.add(f'<g><rect x="{f1(bx)}" y="{by}" width="{f1(bw)}" height="30" rx="15" fill="{PANEL}" stroke="{BORDER}"/>'
              f'<circle class="pulse" cx="{f1(bx + 17)}" cy="{by + 15}" r="5" fill="{SAGE}"/>'
              f'<circle cx="{f1(bx + 17)}" cy="{by + 15}" r="5" fill="{SAGE}"/>'
              + c.text(bx + 30, by + 19.5, status, "m", 13, TEXT) + "</g>")

    # --- right column -----------------------------------------------------------
    x0 = 470
    c.css.append(".up{animation:up .8s cubic-bezier(.2,.8,.2,1) both}"
                 + kf("up", [(0, "transform:translateY(14px);opacity:0"), (100, "transform:none;opacity:1")]))
    c.add(f'<g class="up">' + spans(c, x0, 74, [(cfg.get("prompt_path", "~/github"), SAGE), (" $ ", MUTED),
                             (cfg.get("prompt_cmd", "whoami"), TEXT)], "m", 17)
          + "</g>")
    nsize = fit_size(d["name"], "b8", 70, W - x0 - 40)
    c.add(f'<g class="up" style="animation-delay:.12s">' + c.text(x0 - 3, 150, d["name"], "b8", nsize, TEXT) + "</g>")

    # typewriter: 4 roles, 16 s loop, tangerine block cursor
    roles = cfg.get("roles", [])[:4] or ["Developer"]
    fs = 22
    cw = tw("M", "m", fs)
    c.add(c.text(x0, 200, ">", "m", fs, TANG))
    tx = x0 + cw * 2
    per = 16 / len(roles)
    for i, role in enumerate(roles):
        nchar = len(role)
        wpx = nchar * cw
        sfx = f"t{i}"
        a = per / 16 * 100
        frames = [(0, f"transform:translateX(0);opacity:1;animation-timing-function:steps({nchar},end)"),
                  (a * .56, f"transform:translateX({f1(wpx)}px);opacity:1;animation-timing-function:linear"),
                  (a * .76, f"transform:translateX({f1(wpx)}px);opacity:1;animation-timing-function:steps({nchar},end)"),
                  (a * .94, "transform:translateX(0);opacity:1"), (a * .995, "transform:translateX(0);opacity:1"),
                  (a, "transform:translateX(0);opacity:0"), (100, "transform:translateX(0);opacity:0")]
        c.css.append(f".{sfx}{{animation:{sfx} 16s infinite both;animation-delay:{f1(i * per - 16 if i else 0)}s}}"
                     + kf(sfx, frames))
        base = f"transform:translateX({f1(wpx)}px)" if i == 0 else "opacity:0"
        grp_op = "" if i == 0 else ' style="opacity:0"'
        # the text is hidden by an opaque cover that slides right one character at a time
        c.add(f'<g{grp_op} class="{sfx}g">'
              + c.text(tx, 200, role, "m", fs, TEXT)
              + f'<g class="{sfx}" style="{base}"><rect class="blink" x="{f1(tx)}" y="181" width="{f1(cw)}" height="25" '
              f'rx="2" fill="{TANG}"/><rect x="{f1(tx + cw)}" y="176" width="{f1(max(len(r) for r in roles) * cw + 20)}" '
              f'height="34" fill="{BG}"/></g></g>')
        if True:
            c.css.append(f".{sfx}g{{animation:{sfx}g 16s infinite both;animation-delay:{f1(i * per - 16 if i else 0)}s}}"
                         + kf(f"{sfx}g", [(0, "opacity:1"), (a * .995, "opacity:1"), (a, "opacity:0"),
                                          (100, "opacity:0")]))
    c.css.append(".blink{animation:blink 1s steps(2,jump-none) infinite}"
                 + kf("blink", [(0, "opacity:1"), (100, "opacity:0")]))

    lines = [("pin", TANG, cfg.get("location", "")), ("cap", BUTTER, cfg.get("college", "")),
             ("spark", SAGE, cfg.get("learning", ""))]
    for k, (ic, col, s) in enumerate(lines):
        y = 248 + k * 32
        s = ellipsize(s, "b5", 18, W - x0 - 70)
        c.add(f'<g class="up" style="animation-delay:{f1(.3 + k * .1)}s">' + glyph_icon(ic, x0, y - 14, col)
              + c.text(x0 + 30, y, s, "b5", 18, TEXT) + "</g>")

    stats = [("FOLLOWERS", d["followers"], TANG), ("STARS EARNED", d["stars"], BUTTER),
             ("REPOS" if cfg.get("stats_source") == "repos" else "PUBLIC REPOS", d["repos"], SAGE), ("CONTRIB · 1Y", d["last_year_total"], BLUSH)]
    bw = (W - 40 - x0 - 3 * 12) / 4
    for k, (lab, val, col) in enumerate(stats):
        bx = x0 + k * (bw + 12)
        c.add(f'<g class="up" style="animation-delay:{f1(.6 + k * .08)}s">'
              f'<rect x="{f1(bx)}" y="340" width="{f1(bw)}" height="62" rx="12" fill="{PANEL}" stroke="{BORDER}"/>'
              f'<rect x="{f1(bx + 14)}" y="352" width="18" height="3" rx="1.5" fill="{col}"/>'
              + c.text(bx + 14, 391, human(val), "b8", 26, TEXT)
              + c.text(bx + bw - 14, 360, lab, "m", 10.5, MUTED, "end", 0.6) + "</g>")
    if d["sample"]:
        c.sample_chip()
    return c


# ----------------------------------------------------------------------------
# (2) about: a chat app
# ----------------------------------------------------------------------------
def card_about(cfg, d):
    pairs = cfg.get("about", [])[:4]
    msgs = [(q, False) for q, _ in pairs]
    msgs = [m for qa in pairs for m in ((qa[0], False), (qa[1], True))]
    fs, lh, maxw = 18, 26, 620
    lay, y = [], 124
    for s, right in msgs:
        lines = wrap(s, "b5", fs, maxw)
        bw = max(tw(ln, "b5", fs) for ln in lines) + 36
        bh = len(lines) * lh + 22
        lay.append((s, right, lines, bw, bh, y))
        y += bh + 14
    H = int(y + 26)
    c = Card("about", W, H, f"About {d['name']}, as a chat")

    # header bar
    c.defs.append('<clipPath id="mini"><circle cx="64" cy="50" r="24"/></clipPath>')
    c.add(f'<rect x="1" y="1" width="{W - 2}" height="96" fill="{PANEL}"/>',
          f'<line x1="0" y1="96.5" x2="{W}" y2="96.5" stroke="{BORDER}"/>',
          f'<image href="{img_uri(d["avatar"], 96)}" x="40" y="26" width="48" height="48" clip-path="url(#mini)" '
          'preserveAspectRatio="xMidYMid slice"/>',
          f'<circle cx="82" cy="68" r="8" fill="{PANEL}"/><circle cx="82" cy="68" r="5.5" fill="{SAGE}"/>',
          c.text(104, 46, d["name"], "b7", 20, TEXT),
          c.text(104, 70, cfg.get("chat_status", "online · usually replies in a commit"), "m", 13, MUTED),
          c.text(W - 40, 46, "02 / about", "m", 13, MUTED, "end", 1))
    for k in range(3):
        c.add(f'<circle cx="{W - 48 - k * 14}" cy="66" r="3" fill="#3A3D44"/>')

    loop, step, t0 = 22.0, 2.15, 1.1
    css = []
    for i, (s, right, lines, bw, bh, by) in enumerate(lay):
        bx = W - 40 - bw if right else 40
        fill, ink = (TANG, INK) if right else ("#24262B", TEXT)
        r = 18
        path = rrect(bx, by, bw, bh, r, 5, r, r) if right else rrect(bx, by, bw, bh, 5, r, r, r)
        txt = "".join(c.text(bx + 18, by + 11 + (j + 1) * lh - 7, ln, "b5", fs, ink) for j, ln in enumerate(lines))
        T = t0 + i * step
        p_on, p_vis = T / loop * 100, (T + .35) / loop * 100
        css.append(kf(f"m{i}", [(0, "opacity:0;transform:translateY(12px) scale(.96)"),
                                (p_on, "opacity:0;transform:translateY(12px) scale(.96)"),
                                (p_vis, "opacity:1;transform:none"), (93, "opacity:1;transform:none"),
                                (97, "opacity:0;transform:none"), (100, "opacity:0;transform:none")])
                   + f".m{i}{{transform-box:fill-box;transform-origin:{'100%' if right else '0'} 0;"
                     f"animation:m{i} {loop}s cubic-bezier(.2,.8,.3,1.2) infinite both}}")
        c.add(f'<g class="m{i}"><path d="{path}" fill="{fill}"/>{txt}</g>')
        # typing indicator where the bubble will appear
        tx = W - 40 - 74 if right else 40
        p_t0, p_t1 = max(0.01, (T - 1.0) / loop * 100), T / loop * 100
        css.append(kf(f"ty{i}", [(0, "opacity:0"), (p_t0, "opacity:0"), (p_t0 + .8, "opacity:1"),
                                 (p_t1 - .4, "opacity:1"), (p_t1, "opacity:0"), (100, "opacity:0")])
                   + f".ty{i}{{animation:ty{i} {loop}s linear infinite both}}")
        dots = "".join(f'<circle class="dot" cx="{tx + 22 + k * 15}" cy="{by + 20}" r="4.2" '
                       f'fill="{INK if right else MUTED}" style="animation-delay:{f1(k * .15)}s"/>' for k in range(3))
        c.add(f'<g class="ty{i}" opacity="0"><path d="{rrect(tx, by, 74, 40, 5 if not right else 18, 18 if not right else 5, 18, 18)}" '
              f'fill="{fill}" fill-opacity="{".55" if right else "1"}"/>{dots}</g>')
    css.append(".dot{transform-box:fill-box;transform-origin:center;animation:dot .9s ease-in-out infinite}"
               + kf("dot", [(0, "transform:translateY(0)"), (30, "transform:translateY(-6px)"),
                            (60, "transform:translateY(0)"), (100, "transform:translateY(0)")]))
    c.css.extend(css)
    return c


# ----------------------------------------------------------------------------
# (3) tech stack: three tilted 3D rings of glossy balls
# ----------------------------------------------------------------------------
def card_stack(cfg, d):
    H = 440
    c = Card("stack", W, H, "Tech stack")
    c.header(3, "Tech Stack", None)
    rings = cfg.get("stack", [])[:3]
    total = sum(len(r["items"]) for r in rings)
    c.add(c.text(W - 40, 46, f"{total} tools · 3 orbits", "m", 13, MUTED, "end", 1))
    c.defs.append(
        '<radialGradient id="ball" cx=".36" cy=".3" r=".78"><stop offset="0" stop-color="#FFFFFF"/>'
        '<stop offset=".38" stop-color="#F3EEE6"/><stop offset=".78" stop-color="#D3C9BA"/>'
        '<stop offset="1" stop-color="#B7AD9E"/></radialGradient>'
        '<radialGradient id="rim" cx=".5" cy=".46" r=".55"><stop offset=".74" stop-color="#3B2F22" stop-opacity="0"/>'
        '<stop offset="1" stop-color="#3B2F22" stop-opacity=".38"/></radialGradient>'
        '<radialGradient id="spec" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="#FFF" stop-opacity=".95"/>'
        '<stop offset="1" stop-color="#FFF" stop-opacity="0"/></radialGradient>'
        '<radialGradient id="shd" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="#000" stop-opacity=".55"/>'
        '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>')
    used = sorted({s for r in rings for s in r["items"]})
    for s in used:
        c.defs.append(f'<g id="b-{s}"><ellipse cx="0" cy="31" rx="22" ry="6" fill="url(#shd)"/>'
                      '<circle r="25" fill="url(#ball)"/><circle r="25" fill="url(#rim)"/>'
                      + icon_path(s, -12.5, -12.5, 25, on_light(brand(s)))
                      + '<ellipse cx="-9" cy="-12" rx="9" ry="5.5" fill="url(#spec)" transform="rotate(-32 -9 -12)"/></g>')

    cols = [220, 640, 1060]
    cy, rx, ry, T, K = 270, 160, 62, 30.0, 40
    ring_cols = [TANG, BUTTER, SAGE]
    for k, ring in enumerate(rings):
        cx, tilt, dirn, col = cols[k], [-10, 9, -10][k], [1, -1, 1][k], ring_cols[k]
        items = ring["items"][:12]
        n = len(items)
        ph = math.radians(tilt)

        def pos(theta):
            lx, ly = rx * math.cos(theta), ry * math.sin(theta)
            z = math.sin(theta)
            return (cx + lx * math.cos(ph) - ly * math.sin(ph), cy + lx * math.sin(ph) + ly * math.cos(ph),
                    .58 + .42 * (z + 1) / 2, .5 + .5 * (z + 1) / 2)

        # ring title
        lab = ring["title"]
        lw = tw(lab, "m", 12.5, 1.6)
        c.add(f'<circle cx="{f1(cx - lw / 2 - 12)}" cy="{122 - 4.5}" r="3.5" fill="{col}"/>',
              c.text(cx + 6, 122, lab, "m", 12.5, col, "middle", 1.6),
              c.text(cx, 142, f"{n:02d} items", "m", 11, MUTED, "middle", 1))
        # back / front half-planes in the ring's tilted frame
        c.defs.append(f'<clipPath id="bk{k}"><rect x="{cx - 400}" y="{cy - 300}" width="800" height="300" '
                      f'transform="rotate({tilt} {cx} {cy})"/></clipPath>'
                      f'<clipPath id="fr{k}"><rect x="{cx - 400}" y="{cy}" width="800" height="300" '
                      f'transform="rotate({tilt} {cx} {cy})"/></clipPath>'
                      f'<radialGradient id="core{k}" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="{col}" '
                      f'stop-opacity=".55"/><stop offset="1" stop-color="{col}" stop-opacity="0"/></radialGradient>')

        def layer():
            stat, anim = [], []
            for j, s in enumerate(items):
                th0 = dirn * j * 2 * math.pi / n
                x, y, sc, op = pos(th0)
                stat.append(f'<g transform="translate({f1(x)} {f1(y)}) scale({f1(sc)})" opacity="{f1(op)}">'
                            f'<use href="#b-{s}"/></g>')
                if STATIC:
                    continue
                # same path for every item; the negative begin spreads them around the ring
                pts = [pos(dirn * 2 * math.pi * q / K) for q in range(K + 1)]
                begin = f"{f1(-j / n * T)}s"
                common = f'dur="{f1(T)}s" begin="{begin}" repeatCount="indefinite"'
                anim.append(
                    "<g>"
                    f'<animateTransform attributeName="transform" type="translate" {common} '
                    f'values="{";".join(f"{f1(p[0])} {f1(p[1])}" for p in pts)}"/>'
                    f'<animateTransform attributeName="transform" type="scale" additive="sum" {common} '
                    f'values="{";".join(f1(p[2]) for p in pts)}"/>'
                    f'<animate attributeName="opacity" {common} values="{";".join(f1(p[3]) for p in pts)}"/>'
                    f'<use href="#b-{s}"/></g>')
            if STATIC:
                return "".join(stat)
            return f'<g class="smil">{"".join(anim)}</g><g class="nosmil">{"".join(stat)}</g>'

        lay_html = layer()
        c.add(f'<g clip-path="url(#bk{k})">{lay_html}</g>')
        # ring itself sits between the back and the front halves
        c.add(f'<g transform="rotate({tilt} {cx} {cy})">'
              f'<ellipse cx="{cx}" cy="{cy}" rx="{rx}" ry="{ry}" fill="none" stroke="{col}" stroke-opacity=".16" stroke-width="9"/>'
              f'<ellipse cx="{cx}" cy="{cy}" rx="{rx}" ry="{ry}" fill="none" stroke="{col}" stroke-opacity=".75" '
              f'stroke-width="1.4" stroke-dasharray="3 6"/></g>'
              f'<circle cx="{cx}" cy="{cy}" r="34" fill="url(#core{k})"/>'
              f'<circle class="core" cx="{cx}" cy="{cy}" r="7" fill="{col}"/>')
        c.add(f'<g clip-path="url(#fr{k})">{lay_html}</g>')
    c.css.append(".core{transform-box:fill-box;transform-origin:center;animation:core 3s ease-in-out infinite}"
                 + kf("core", [(0, "transform:scale(1)"), (50, "transform:scale(1.5)"), (100, "transform:scale(1)")]))
    return c


# ----------------------------------------------------------------------------
# (4a) GitHub stats: isometric bars + rank coin
# ----------------------------------------------------------------------------
def card_stats(cfg, d):
    H = 360
    c = Card("stats", HALF, H, "GitHub stats", sample=d["sample"])
    c.header(4, "GitHub Stats")
    metrics = [("COMMITS", d["commits"]), ("PRS", d["prs"]), ("ISSUES", d["issues"]), ("STARS", d["stars"]),
               ("CONTRIB", d["contributed"]), ("FOLLOW", d["followers"])]
    floor, bw, dx, dy, pitch, x0 = 292, 30, 13, -8, 56, 46
    mx = max(v for _, v in metrics) or 1
    # isometric floor slab
    fx0, fx1 = x0 - 16, x0 + pitch * 5 + bw + dx + 14
    c.add(f'<polygon points="{poly([(fx0, floor + 6), (fx1, floor + 6), (fx1 + 20, floor - 12), (fx0 + 20, floor - 12)])}" '
          f'fill="#16171A" stroke="{BORDER}"/>')
    for g in range(1, 4):
        gx = fx0 + (fx1 - fx0) * g / 4
        c.add(f'<line x1="{f1(gx)}" y1="{floor + 6}" x2="{f1(gx + 20)}" y2="{floor - 12}" stroke="{BORDER}"/>')
    css = [".bar{transform-box:fill-box;transform-origin:50% 100%;animation:bar 1.1s cubic-bezier(.2,.9,.25,1.15) both}"
           + kf("bar", [(0, "transform:scaleY(0)"), (100, "transform:scaleY(1)")])
           + ".pop{transform-box:fill-box;transform-origin:50% 100%;animation:pop .5s cubic-bezier(.3,1.6,.5,1) both}"
           + kf("pop", [(0, "transform:scale(0);opacity:0"), (100, "transform:scale(1);opacity:1")])]
    for i, (lab, v) in enumerate(metrics):
        x = x0 + i * pitch
        h = 22 + 150 * math.log10(v + 1) / math.log10(mx + 1)
        top = floor - h
        col = ACCENTS[i % 4]
        front, side, roof = col, mix(col, "#000000", .38), mix(col, "#FFFFFF", .32)
        c.defs.append(f'<linearGradient id="bf{i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{front}"/>'
                      f'<stop offset="1" stop-color="{mix(col, BG, .45)}"/></linearGradient>')
        c.add(f'<g class="bar" style="animation-delay:{f1(.15 + i * .1)}s">'
              f'<polygon points="{poly([(x + bw, top), (x + bw + dx, top + dy), (x + bw + dx, floor + dy), (x + bw, floor)])}" fill="{side}"/>'
              f'<rect x="{x}" y="{f1(top)}" width="{bw}" height="{f1(h)}" fill="url(#bf{i})"/>'
              f'<polygon points="{poly([(x, top), (x + bw, top), (x + bw + dx, top + dy), (x + dx, top + dy)])}" fill="{roof}"/></g>',
              f'<g class="pop" style="animation-delay:{f1(1 + i * .1)}s">'
              + c.text(x + (bw + dx) / 2, top + dy - 9, human(v), "b7", 15, TEXT, "middle") + "</g>",
              c.text(x + (bw + dx) / 2, floor + 26, lab, "m", 10, MUTED, "middle", .6))
    c.css.extend(css)

    # gold rank coin, flips every 6 s
    ccx, ccy, r = 512, 186, 62
    c.defs.append('<radialGradient id="gold" cx=".38" cy=".32" r=".8"><stop offset="0" stop-color="#FFF1B8"/>'
                  '<stop offset=".45" stop-color="#F6C443"/><stop offset=".85" stop-color="#C98A17"/>'
                  '<stop offset="1" stop-color="#9A6410"/></radialGradient>'
                  '<linearGradient id="edge" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#8A5A0E"/>'
                  '<stop offset=".5" stop-color="#E9B43A"/><stop offset="1" stop-color="#8A5A0E"/></linearGradient>')
    c.css.append(".coin{transform-box:fill-box;transform-origin:center;animation:flip 6s ease-in-out infinite}"
                 + kf("flip", [(0, "transform:scaleX(1)"), (72, "transform:scaleX(1)"), (80, "transform:scaleX(.06)"),
                               (88, "transform:scaleX(1)"), (100, "transform:scaleX(1)")])
                 + ".edge{transform-box:fill-box;transform-origin:center;animation:edge 6s ease-in-out infinite}"
                 + kf("edge", [(0, "opacity:0"), (74, "opacity:0"), (80, "opacity:1"), (86, "opacity:0"), (100, "opacity:0")])
                 + ".tw{transform-box:fill-box;transform-origin:center;animation:tw 2.4s ease-in-out infinite}"
                 + kf("tw", [(0, "transform:scale(0)"), (50, "transform:scale(1)"), (100, "transform:scale(0)")]))
    lvl = d["rank"]
    c.add(f'<ellipse cx="{ccx}" cy="{ccy + r + 20}" rx="48" ry="8" fill="#000" fill-opacity=".45"/>',
          f'<rect class="edge" x="{ccx - 6}" y="{ccy - r}" width="12" height="{2 * r}" rx="6" fill="url(#edge)" opacity="0"/>',
          f'<g class="coin"><circle cx="{ccx}" cy="{ccy + 5}" r="{r}" fill="#8A5A0E"/>'
          f'<circle cx="{ccx}" cy="{ccy}" r="{r}" fill="url(#gold)"/>'
          f'<circle cx="{ccx}" cy="{ccy}" r="{r - 9}" fill="none" stroke="#9A6410" stroke-opacity=".55" stroke-width="2"/>'
          f'<circle cx="{ccx}" cy="{ccy}" r="{r - 14}" fill="none" stroke="#FFF1B8" stroke-opacity=".5" '
          'stroke-width="1.2" stroke-dasharray="1.5 4"/>'
          + c.text(ccx, ccy + 19 + 1.5, lvl, "b8", 50 if len(lvl) == 1 else 42, "#FFF6D2", "middle", attrs=' opacity=".7"')
          + c.text(ccx, ccy + 19, lvl, "b8", 50 if len(lvl) == 1 else 42, "#7A4A08", "middle") + "</g>")
    for k, (sx, sy, ss) in enumerate([(ccx + 44, ccy - 52, 8), (ccx - 56, ccy - 30, 6), (ccx + 58, ccy + 30, 5)]):
        c.add(f'<path class="tw" style="animation-delay:{k * .8}s" d="M{sx} {sy - ss}L{sx + ss * .28} {sy - ss * .28} '
              f'{sx + ss} {sy} {sx + ss * .28} {sy + ss * .28} {sx} {sy + ss} {sx - ss * .28} {sy + ss * .28} '
              f'{sx - ss} {sy} {sx - ss * .28} {sy - ss * .28}Z" fill="{BUTTER}"/>')
    c.add(c.text(ccx, 300, "GITHUB RANK", "m", 11, MUTED, "middle", 1.4),
          c.text(ccx, 322, f"top {d['percentile']:.1f}%", "b7", 16, TEXT, "middle"))
    if d["sample"]:
        c.sample_chip()
    return c


# ----------------------------------------------------------------------------
# (4b) most used languages: tilted 3D donut
# ----------------------------------------------------------------------------
def card_langs(cfg, d):
    H = 360
    c = Card("languages", HALF, H, "Most used languages", sample=d["sample"])
    c.header(4, "Most Used Languages")
    langs = d["languages"]
    total = sum(b for _, b in langs) or 1
    top = langs[:6]
    rest = total - sum(b for _, b in top)
    if rest / total > 0.004:
        top.append(("Other", rest))
    cx, cy, rx, ry, ir, depth = 190, 200, 136, 76, .5, 26

    def pt(a, k=1.0, dz=0.0):
        return (cx + rx * k * math.cos(a), cy + ry * k * math.sin(a) + dz)

    def arc(a0, a1, k, dz=0.0):
        n = max(2, int(abs(a1 - a0) / math.radians(3)) + 1)
        return [pt(a0 + (a1 - a0) * i / n, k, dz) for i in range(n + 1)]

    def clip_iv(a0, a1, lo, hi):
        s, e = max(a0, lo), min(a1, hi)
        return (s, e) if e > s else None

    slices, a = [], -math.pi / 2
    for i, (name, b) in enumerate(top):
        span = 2 * math.pi * b / total
        slices.append((i, name, b, a, a + span, SLICE_COLORS[i % len(SLICE_COLORS)]))
        a += span
    order = sorted(slices, key=lambda s: math.sin((s[3] + s[4]) / 2))
    c.css.append(".sl{animation:drop .9s cubic-bezier(.3,1.3,.5,1) both}"
                 + kf("drop", [(0, "transform:translateY(-70px);opacity:0"), (60, "opacity:1"), (100, "transform:none;opacity:1")])
                 + ".lift{animation:lift 5s ease-in-out 2s infinite}"
                 + kf("lift", [(0, "transform:none"), (20, "transform:translateY(-12px)"), (55, "transform:translateY(-12px)"),
                               (75, "transform:none"), (100, "transform:none")]))
    c.add(f'<ellipse cx="{cx}" cy="{cy + depth + 14}" rx="{rx + 6}" ry="{ry * .5}" fill="#000" fill-opacity=".35"/>')
    for i, name, b, a0, a1, col in order:
        parts = []
        for lo, hi in [(-math.pi, 0), (math.pi, 2 * math.pi)]:  # inner wall, back half (seen through the hole)
            iv = clip_iv(a0, a1, lo, hi)
            if iv:
                top_e = arc(iv[0], iv[1], ir)
                parts.append(f'<polygon points="{poly(top_e + arc(iv[1], iv[0], ir, depth))}" fill="{mix(col, "#000", .55)}"/>')
        topface = arc(a0, a1, 1) + arc(a1, a0, ir)
        parts.append(f'<polygon points="{poly(topface)}" fill="{col}" stroke="{BG}" stroke-width="1.2" stroke-linejoin="round"/>')
        iv = clip_iv(a0, a1, 0, math.pi)  # outer wall, front half
        if iv:
            c.defs.append(f'<linearGradient id="w{i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" '
                          f'stop-color="{mix(col, "#000", .25)}"/><stop offset="1" stop-color="{mix(col, "#000", .55)}"/></linearGradient>')
            parts.append(f'<polygon points="{poly(arc(iv[0], iv[1], 1) + arc(iv[1], iv[0], 1, depth))}" fill="url(#w{i})"/>')
        inner = "".join(parts)
        if i == 0:
            inner = f'<g class="lift">{inner}</g>'
        c.add(f'<g class="sl" style="animation-delay:{f1(.1 + i * .12)}s">{inner}</g>')

    # legend
    lx, ly = 362, 106
    for i, name, b, a0, a1, col in slices:
        y = ly + i * 32
        p = 100 * b / total
        c.add(f'<g class="sl" style="animation-delay:{f1(.3 + i * .08)}s">'
              f'<rect x="{lx}" y="{y - 11}" width="12" height="12" rx="3" fill="{col}"/>'
              + c.text(lx + 22, y, ellipsize(name, "b7", 15, 140), "b7", 15, TEXT)
              + c.text(HALF - 40, y, f"{p:.1f}%", "m", 13, MUTED, "end")
              + f'<rect x="{lx + 22}" y="{y + 7}" width="{f1(HALF - 40 - lx - 22)}" height="3" rx="1.5" fill="#1F2125"/>'
              f'<rect x="{lx + 22}" y="{y + 7}" width="{f1(max(2, (HALF - 40 - lx - 22) * p / 100))}" height="3" rx="1.5" fill="{col}"/></g>')
    c.add(c.text(cx, 336, "by bytes across owned repositories", "m", 11, MUTED, "middle"))
    if d["sample"]:
        c.sample_chip()
    return c


# ----------------------------------------------------------------------------
# (5) streak
# ----------------------------------------------------------------------------
def fmt_d(x, year=True):
    return x.strftime("%b %-d, %Y") if year else x.strftime("%b %-d")


def card_streak(cfg, d):
    H = 300
    c = Card("streak", W, H, "Contribution streak", sample=d["sample"])
    total, (cur, cs, ce), (lon, ls_, le) = streaks(d["days"])
    first = dt.date.fromisoformat(d["days"][0][0]) if d["days"] else d["created"]
    col_w = W / 3
    c.add(c.text(40, 46, "05 / streak", "m", 13, MUTED, ls=1))
    for k in (1, 2):
        c.add(f'<line x1="{f1(col_w * k)}" y1="70" x2="{f1(col_w * k)}" y2="250" stroke="{BORDER}"/>')
    c.css.append(".up{animation:up .8s cubic-bezier(.2,.8,.2,1) both}"
                 + kf("up", [(0, "transform:translateY(14px);opacity:0"), (100, "transform:none;opacity:1")]))

    def rng(a, b):
        if not a:
            return "no active streak"
        return f"{fmt_d(a, a.year != b.year)} – {fmt_d(b)}" if a != b else fmt_d(a)

    # total
    x = col_w / 2
    c.add(f'<g class="up">' + c.text(x, 150, human(total), "b8", 56, TEXT, "middle")
          + c.text(x, 196, "Total Contributions", "b7", 19, BUTTER, "middle")
          + c.text(x, 224, f"{fmt_d(first)} – Present", "m", 13, MUTED, "middle") + "</g>")
    # current streak with progress ring + flame
    x, ry_, rr = W / 2, 122, 58
    prog = min(1, cur / max(lon, 1))
    circ = 2 * math.pi * rr
    c.defs.append(f'<linearGradient id="fl" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="{TANG}"/>'
                  f'<stop offset="1" stop-color="{BUTTER}"/></linearGradient>')
    c.css.append(f".prog{{animation:prog 1.6s cubic-bezier(.3,.8,.3,1) .3s both}}"
                 + kf("prog", [(0, f"stroke-dashoffset:{f1(circ)}"), (100, f"stroke-dashoffset:{f1(circ * (1 - prog))}")])
                 + ".flame{transform-box:fill-box;transform-origin:50% 100%;animation:flick 1.3s ease-in-out infinite}"
                 + kf("flick", [(0, "transform:scale(1,1) skewX(0)"), (25, "transform:scale(.94,1.08) skewX(-3deg)"),
                                (50, "transform:scale(1.04,.95) skewX(2deg)"), (75, "transform:scale(.97,1.05) skewX(-1deg)"),
                                (100, "transform:scale(1,1) skewX(0)")])
                 + ".inner{transform-box:fill-box;transform-origin:50% 100%;animation:flick 0.9s ease-in-out infinite reverse}")
    c.add(f'<circle cx="{x}" cy="{ry_}" r="{rr}" fill="none" stroke="#1F2125" stroke-width="8"/>',
          f'<circle class="prog" cx="{x}" cy="{ry_}" r="{rr}" fill="none" stroke="{TANG}" stroke-width="8" '
          f'stroke-linecap="round" stroke-dasharray="{f1(circ)}" stroke-dashoffset="{f1(circ * (1 - prog))}" '
          f'transform="rotate(-90 {x} {ry_})"/>',
          f'<circle cx="{x}" cy="{ry_ - rr}" r="17" fill="{BG}"/>',
          f'<g transform="translate({x} {ry_ - rr})"><path class="flame" d="M0 14C-8 14-12 8-11 2-10-4-5-6-5-13-1-10 2-7 2-3 4-5 5-7 5-10 9-6 12-1 11 4 10 10 6 14 0 14Z" fill="url(#fl)"/>'
          f'<path class="inner" d="M0 13C-4 13-6 10-5 6-4 3-2 1-1-3 2 0 4 3 4 7 4 10 3 13 0 13Z" fill="#FFF3C4"/></g>',
          c.text(x, ry_ + 16, str(cur), "b8", 46, TEXT, "middle"),
          f'<g class="up" style="animation-delay:.2s">' + c.text(x, 222, "Current Streak", "b7", 19, TANG, "middle")
          + c.text(x, 248, rng(cs, ce), "m", 13, MUTED, "middle") + "</g>")
    # longest
    x = col_w * 2.5
    c.add(f'<g class="up" style="animation-delay:.4s">' + c.text(x, 150, str(lon), "b8", 56, TEXT, "middle")
          + c.text(x, 196, "Longest Streak", "b7", 19, SAGE, "middle")
          + c.text(x, 224, rng(ls_, le), "m", 13, MUTED, "middle") + "</g>")
    if d["sample"]:
        c.sample_chip()
    return c


# ----------------------------------------------------------------------------
# (6) contribution tetris
# ----------------------------------------------------------------------------
def card_tetris(cfg, d):
    H = 404
    c = Card("tetris", W, H, "Contribution Tetris: the last year of contributions", sample=d["sample"])
    c.header(6, "Contribution Tetris")
    days = [(dt.date.fromisoformat(k), v) for k, v in d["last_year"]]
    days = [(k, v) for k, v in days if k <= TODAY]
    start = days[0][0] - dt.timedelta(days=(days[0][0].weekday() + 1) % 7)
    ncol = (days[-1][0] - start).days // 7 + 1
    cell, pitch = 16, 20
    gx0 = round((W - (ncol * pitch - 4)) / 2) + 14
    gy0 = 198
    lvl = heat_levels([v for _, v in days])
    T = 16.0
    tcol = [0.5 + i * 0.13 for i in range(ncol)]
    t_last = tcol[-1]

    # gantry: rail, legs, trolley + cable + claw
    rail_y, gxe = 118, gx0 + ncol * pitch - 4
    lx0, lx1 = 52, W - 52
    c.add(f'<rect x="{lx0 - 8}" y="{rail_y - 5}" width="{lx1 - lx0 + 16}" height="8" rx="2" fill="#2A2D33"/>')
    for k in range(int((lx1 - lx0) / 24)):
        xx = lx0 + k * 24
        c.add(f'<path d="M{xx} {rail_y + 3}l12 7 12-7" fill="none" stroke="#2A2D33" stroke-width="1.5"/>')
    c.add(f'<line x1="{lx0 - 4}" y1="{rail_y + 10}" x2="{lx1 + 4}" y2="{rail_y + 10}" stroke="#2A2D33" stroke-width="1.5"/>')
    for x in (lx0, lx1):
        c.add(f'<rect x="{x - 4}" y="{rail_y}" width="8" height="{gy0 + 7 * pitch + 8 - rail_y}" rx="2" fill="#24262B"/>'
              f'<rect x="{x - 14}" y="{gy0 + 7 * pitch + 4}" width="28" height="6" rx="2" fill="#2A2D33"/>')
    x_first = gx0 + cell / 2
    p = lambda t: t / T * 100  # noqa: E731
    c.css.append(".trol{animation:trol 16s linear infinite both}"
                 + kf("trol", [(0, "transform:translateX(0)"), (p(tcol[0]), "transform:translateX(0)"),
                               (p(t_last), f"transform:translateX({(ncol - 1) * pitch}px)"),
                               (85, f"transform:translateX({(ncol - 1) * pitch}px);animation-timing-function:ease-in-out"),
                               (97.5, "transform:translateX(0)"), (100, "transform:translateX(0)")])
                 + ".held{animation:held 16s linear infinite both}"
                 + kf("held", [(0, "opacity:1"), (p(t_last + .1), "opacity:1"), (p(t_last + .12), "opacity:0"),
                               (97.5, "opacity:0"), (98, "opacity:1"), (100, "opacity:1")])
                 + ".claw{transform-box:fill-box;transform-origin:50% 0;animation:claw .13s ease-in-out infinite alternate}"
                 + kf("claw", [(0, "transform:scaleY(1)"), (100, "transform:scaleY(1.12)")]))
    trolley_x = x_first if not STATIC else gx0 + (ncol - 1) * pitch + cell / 2
    c.add(f'<g class="trol" style="transform:translateX({(ncol - 1) * pitch if STATIC else 0}px)">'
          f'<g transform="translate({f1(x_first)} 0)">'
          f'<rect x="-17" y="{rail_y - 14}" width="34" height="16" rx="4" fill="{BUTTER}"/>'
          f'<rect x="-11" y="{rail_y - 10}" width="22" height="4" rx="2" fill="{INK}" fill-opacity=".35"/>'
          f'<circle cx="-9" cy="{rail_y + 3}" r="3.5" fill="{INK}" stroke="{BUTTER}" stroke-width="1.5"/>'
          f'<circle cx="9" cy="{rail_y + 3}" r="3.5" fill="{INK}" stroke="{BUTTER}" stroke-width="1.5"/>'
          f'<line x1="0" y1="{rail_y + 2}" x2="0" y2="{rail_y + 34}" stroke="{MUTED}" stroke-width="1.5"/>'
          f'<g class="claw"><path d="M-12 {rail_y + 34}h24 M-11 {rail_y + 34}l-3 9 4 6 M11 {rail_y + 34}l3 9-4 6" '
          f'fill="none" stroke="{BUTTER}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></g>'
          f'<rect class="held" x="-8" y="{rail_y + 38}" width="16" height="16" rx="3.5" fill="{TANG}" opacity="{0 if STATIC else 1}"/>'
          "</g></g>")
    _ = trolley_x

    # month + weekday labels
    seen = set()
    for i in range(ncol):
        dday = start + dt.timedelta(days=i * 7)
        m = (dday + dt.timedelta(days=6)).month if i == 0 else dday.month
        key = (dday.year, dday.month)
        if dday.day <= 7 and key not in seen and i < ncol - 2:
            seen.add(key)
            c.add(c.text(gx0 + i * pitch, gy0 - 12, dday.strftime("%b"), "m", 11.5, MUTED))
        _ = m
    for r, lab in [(1, "Mon"), (3, "Wed"), (5, "Fri")]:
        c.add(c.text(gx0 - 10, gy0 + r * pitch + 12, lab, "m", 11, MUTED, "end"))

    # cells: one keyframe rule per column (drop + bounce, hold, swell + vanish)
    cells, clip = [], []
    for i in range(ncol):
        a = p(tcol[i])
        up = "transform:translateY(-118px);opacity:0"
        c.css.append(f".k{i}{{animation:k{i} 16s infinite both}}" + kf(f"k{i}", [
            (0, up), (a, up + ";animation-timing-function:cubic-bezier(.55,0,1,.45)"),
            (a + .3, "opacity:1;transform:translateY(-100px)"),
            (a + 2.1, "transform:translateY(0);opacity:1;animation-timing-function:ease-out"),
            (a + 2.8, "transform:translateY(-7px);opacity:1;animation-timing-function:ease-in"),
            (a + 3.5, "transform:translateY(0);opacity:1"),
            (min(80.5, 78 + i * .05), "transform:translateY(0) scale(1);opacity:1"),
            (min(82.5, 80.5 + i * .03), "transform:translateY(0) scale(1.32);opacity:1"),
            (86.5, "transform:translateY(0) scale(0);opacity:0"), (100, "transform:translateY(0) scale(0);opacity:0")]))
    busiest = max(days, key=lambda kv: (kv[1], kv[0]))
    for day, v in days:
        i, r = (day - start).days // 7, (day.weekday() + 1) % 7
        x, y = gx0 + i * pitch, gy0 + r * pitch
        cells.append(f'<rect class="k{i} fb" x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3.5" fill="{HEAT[lvl(v)]}"/>')
        clip.append(f"M{x} {y}h{cell}v{cell}h-{cell}z")
    c.css.append(".fb{transform-box:fill-box;transform-origin:center}")
    c.add(f'<g>{"".join(cells)}</g>')

    # light sweep through the squares (masked by the cell geometry)
    c.defs.append(f'<clipPath id="cells"><path d="{"".join(clip)}"/></clipPath>'
                  '<linearGradient id="sw" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#FFF" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#FFF8E6" stop-opacity=".55"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/></linearGradient>')
    c.css.append(".sweep{animation:sweep 16s ease-in-out infinite both}"
                 + kf("sweep", [(0, "transform:translateX(0);opacity:0"), (p(t_last + .8), "transform:translateX(0);opacity:0"),
                                (p(t_last + 1), "opacity:1"), (p(t_last + 3.4), f"transform:translateX({gxe - gx0 + 260}px);opacity:1"),
                                (p(t_last + 3.5), f"transform:translateX({gxe - gx0 + 260}px);opacity:0"), (100, "opacity:0")]))
    c.add(f'<g clip-path="url(#cells)"><g transform="translate({gx0 - 150} 0) skewX(-18) translate({-(gx0 - 150)} 0)">'
          f'<rect class="sweep" x="{gx0 - 200}" y="{gy0 - 10}" width="140" height="{7 * pitch + 20}" '
          f'fill="url(#sw)" opacity="0"/></g></g>')

    # today pulses
    today = days[-1][0]
    ti, trw = (today - start).days // 7, (today.weekday() + 1) % 7
    tx, ty = gx0 + ti * pitch, gy0 + trw * pitch
    c.css.append(".today{transform-box:fill-box;transform-origin:center;animation:today 1.6s ease-out infinite}"
                 + kf("today", [(0, "transform:scale(1);opacity:.9"), (100, "transform:scale(1.9);opacity:0")]))
    c.add(f'<rect class="today" x="{tx}" y="{ty}" width="{cell}" height="{cell}" rx="4" fill="none" stroke="{BUTTER}" stroke-width="2"/>')

    # busiest-day tooltip
    bd, bv = busiest
    bi, br = (bd - start).days // 7, (bd.weekday() + 1) % 7
    bx, by = gx0 + bi * pitch + cell / 2, gy0 + br * pitch
    label = f"{bv} contributions · {bd.strftime('%a, %b %-d')}"
    lw = tw(label, "m", 12) + 22
    lx = min(max(bx - lw / 2, gx0), gxe - lw)
    c.css.append(".tip{animation:tip 16s ease-out infinite both}"
                 + kf("tip", [(0, "opacity:0;transform:translateY(6px)"), (p(t_last + 1.2), "opacity:0;transform:translateY(6px)"),
                              (p(t_last + 1.6), "opacity:1;transform:none"), (77, "opacity:1;transform:none"),
                              (79, "opacity:0;transform:none"), (100, "opacity:0")]))
    below = br < 3  # top rows: flip under the cell so month labels stay readable
    ry = by + cell + 11 if below else by - 38
    arrow = (f"M{f1(bx - 6)} {by + cell + 12}l6-7 6 7z" if below else f"M{f1(bx - 6)} {by - 12}l6 7 6-7z")
    c.add(f'<g class="tip"><rect x="{f1(lx)}" y="{ry}" width="{f1(lw)}" height="27" rx="7" fill="{TEXT}"/>'
          f'<path d="{arrow}" fill="{TEXT}"/>'
          + c.text(lx + 11, ry + 18, label, "m", 12, INK)
          + f'<rect x="{bx - cell / 2 - 2}" y="{by - 2}" width="{cell + 4}" height="{cell + 4}" rx="5" fill="none" stroke="{TEXT}" stroke-width="1.6"/></g>')

    # footer: total + legend
    fy = gy0 + 7 * pitch + 38
    c.add(c.text(gx0, fy, f"{d['last_year_total']:,} contributions in the last year", "m", 12.5, MUTED))
    lgx = gxe - (6 * 18) - tw("More", "m", 12) - 10
    c.add(c.text(lgx - 10, fy, "Less", "m", 12, MUTED, "end"))
    for k, col in enumerate(HEAT):
        c.add(f'<rect x="{lgx + k * 18}" y="{fy - 12}" width="14" height="14" rx="3" fill="{col}"/>')
    c.add(c.text(lgx + 6 * 18 + 6, fy, "More", "m", 12, MUTED))
    if d["sample"]:
        c.sample_chip()
    return c


# ----------------------------------------------------------------------------
# (7) contribution activity: 60-day 3D ribbon
# ----------------------------------------------------------------------------
def card_activity(cfg, d):
    H = 390
    c = Card("activity", W, H, "Contribution activity, last 60 days", sample=d["sample"])
    c.header(7, "Contribution Activity", None)
    days = [(dt.date.fromisoformat(k), v) for k, v in d["days"] if dt.date.fromisoformat(k) <= TODAY][-60:]
    vals = [v for _, v in days]
    mx = max(vals) or 1
    n = len(days)
    x0, x1, floor, hmax, dx, dy = 76, 1150, 318, 176, 24, -18
    xs = [x0 + (x1 - x0) * i / (n - 1) for i in range(n)]
    hs = [6 + hmax * v / mx for v in vals]
    P = [(xs[i], floor - hs[i]) for i in range(n)]
    Q = [(x + dx, y + dy) for x, y in P]
    tot = sum(vals)
    c.add(c.text(W - 40, 46, f"{tot:,} contributions · {tot / n:.1f}/day", "m", 13, MUTED, "end", .5))

    # isometric floor grid
    g = []
    for k in range(-1, 4):
        g.append(f'<line x1="{f1(x0 - 30 + k * dx)}" y1="{f1(floor + k * dy)}" x2="{f1(x1 + 30 + k * dx)}" y2="{f1(floor + k * dy)}"/>')
    for i in range(0, n, 3):
        g.append(f'<line x1="{f1(xs[i] - dx)}" y1="{f1(floor - dy)}" x2="{f1(xs[i] + 3 * dx)}" y2="{f1(floor + 3 * dy)}"/>')
    c.add(f'<g stroke="#1F2226" stroke-width="1">{"".join(g)}</g>')
    for i in range(0, n, 10):
        c.add(c.text(xs[i], floor + 38, days[i][0].strftime("%b %-d"), "m", 11, MUTED, "middle"))
    c.add(c.text(xs[-1], floor + 38, "today", "m", 11, BUTTER, "middle"))

    c.defs.append(f'<linearGradient id="front" gradientUnits="userSpaceOnUse" x1="0" y1="{floor - hmax}" x2="0" y2="{floor}">'
                  f'<stop offset="0" stop-color="{TANG}"/><stop offset=".55" stop-color="{mix(TANG, BG, .45)}"/>'
                  f'<stop offset="1" stop-color="{mix(TANG, BG, .82)}"/></linearGradient>')
    roof = []
    for i in range(n - 1):
        t = ((hs[i] + hs[i + 1]) / 2 - 6) / hmax
        col = mix(BUTTER, TANG, min(1, t * 1.15)) if t > .02 else "#3A3020"
        shade = mix(col, "#000", .18 if P[i + 1][1] < P[i][1] else 0)
        roof.append(f'<polygon points="{poly([P[i], P[i + 1], Q[i + 1], Q[i]])}" fill="{shade}" stroke="{shade}" stroke-width=".6"/>')
    frontface = [(x0, floor)] + P + [(x1, floor)]
    cap = [P[-1], Q[-1], (x1 + dx, floor + dy), (x1, floor)]
    c.css.append(f".rise{{transform-origin:0 {floor}px;animation:rise 1.5s cubic-bezier(.2,.9,.25,1.05) both}}"
                 + kf("rise", [(0, "transform:scaleY(0)"), (100, "transform:scaleY(1)")]))
    c.add(f'<g class="rise">{"".join(roof)}'
          f'<polygon points="{poly(cap)}" fill="{mix(TANG, BG, .55)}"/>'
          f'<polygon points="{poly(frontface)}" fill="url(#front)"/>'
          f'<polyline points="{poly(P)}" fill="none" stroke="#FFE7B0" stroke-width="1.4" stroke-linejoin="round"/></g>')

    # peak tag
    pi = max(range(n), key=lambda i: (vals[i], i))
    px, py = P[pi][0] + dx / 2, P[pi][1] + dy / 2
    lab = f"peak · {vals[pi]} on {days[pi][0].strftime('%b %-d')}"
    lw = tw(lab, "m", 12) + 22
    lx = min(max(px - lw / 2, 40), W - 40 - lw)
    ty = max(76, py - 52)
    c.css.append(".tag{animation:up .6s cubic-bezier(.2,.8,.2,1) 1.4s both}"
                 + kf("up", [(0, "transform:translateY(10px);opacity:0"), (100, "transform:none;opacity:1")]))
    c.add(f'<g class="tag"><line x1="{f1(px)}" y1="{f1(ty + 26)}" x2="{f1(px)}" y2="{f1(py - 4)}" stroke="{BUTTER}" '
          f'stroke-width="1.4" stroke-dasharray="2 3"/><rect x="{f1(lx)}" y="{f1(ty)}" width="{f1(lw)}" height="26" rx="13" '
          f'fill="{BUTTER}"/>' + c.text(lx + 11, ty + 17.5, lab, "m", 12, INK) + "</g>")

    # dot riding the ridge
    ridge = [(x + dx / 2, y + dy / 2) for x, y in P]
    dot = (f'<circle r="11" fill="{BUTTER}" fill-opacity=".25"/><circle r="5.5" fill="#FFF8E6" stroke="{TANG}" stroke-width="2.4"/>')
    still = f'<g transform="translate({f1(px)} {f1(py)})">{dot}</g>'
    if STATIC:
        c.add(still)
    else:
        path = "M" + " L".join(f"{f1(x)} {f1(y)}" for x, y in ridge)
        c.css.append(".rider{animation:fadein .4s 1.5s both}" + kf("fadein", [(0, "opacity:0"), (100, "opacity:1")]))
        c.add(f'<g class="smil rider"><g>{dot}<animateMotion dur="11s" repeatCount="indefinite" path="{path}" '
              'calcMode="paced"/></g></g>', f'<g class="nosmil">{still}</g>')
    if d["sample"]:
        c.sample_chip(x=W - 40 - tw(f"{tot:,} contributions · {tot / n:.1f}/day", "m", 13, .5) - 140, y=29)
    return c


# ----------------------------------------------------------------------------
# (8) trophy cabinet
# ----------------------------------------------------------------------------
METALS = {
    3: ("GOLD", "S", ["#7A5410", "#E8B53A", "#FFF1B8", "#F2C14B", "#A8760F", "#6E4A0B"], "#5C3D06"),
    2: ("SILVER", "A", ["#4E535B", "#B9BEC6", "#FFFFFF", "#D3D7DD", "#868C95", "#43474E"], "#3A3E45"),
    1: ("BRONZE", "B", ["#4E2A12", "#B8652C", "#FFD2AA", "#D68A4E", "#8E4C20", "#43230E"], "#3D200C"),
    0: ("UNRANKED", "C", ["#2B2D31", "#55585E", "#8C8F95", "#6A6D73", "#45484D", "#26282C"], "#1B1C1F"),
}


def card_trophies(cfg, d):
    H = 404
    c = Card("trophies", W, H, "Trophy cabinet", sample=d["sample"])
    c.header(8, "Trophy Cabinet")
    specs = [("Commits", d["commits"], (50, 300, 1000), "commits"),
             ("Stars", d["stars"], (5, 30, 100), "stars"),
             ("Pull Requests", d["prs"], (5, 30, 100), "PRs"),
             ("Repositories", d["repos"], (5, 15, 30), "repos"),
             ("Followers", d["followers"], (10, 30, 100), "followers"),
             ("Issues", d["issues"], (5, 20, 50), "issues"),
             ("Experience", d["years"], (1, 3, 5), "years")]
    rows = []
    for name, v, th, unit in specs:
        tier = sum(v >= t for t in th)
        nxt = th[tier] if tier < 3 else None
        prog = 1.0 if nxt is None else v / nxt
        rows.append((tier, prog, name, v, nxt, unit))
    rows.sort(key=lambda r: (-r[0], -r[1]))
    c.add(c.text(W - 40, 46, "auto-ranked · gold / silver / bronze", "m", 13, MUTED, "end", .5))
    for t, (_, _, stops, _) in METALS.items():
        offs = [0, .22, .42, .55, .8, 1]
        c.defs.append(f'<linearGradient id="mt{t}" x1="0" y1="0" x2="1" y2="0">'
                      + "".join(f'<stop offset="{o}" stop-color="{s}"/>' for o, s in zip(offs, stops))
                      + "</linearGradient>")
    c.defs.append('<linearGradient id="spot" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFF6E0" stop-opacity=".22"/>'
                  '<stop offset="1" stop-color="#FFF6E0" stop-opacity="0"/></linearGradient>'
                  '<linearGradient id="ped" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#17181B"/>'
                  '<stop offset=".45" stop-color="#2C2F35"/><stop offset="1" stop-color="#141518"/></linearGradient>'
                  '<linearGradient id="hl" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#FFF" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#FFF" stop-opacity=".75"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/></linearGradient>')
    c.css.append(".flt{animation:flt 3.6s ease-in-out infinite alternate}"
                 + kf("flt", [(0, "transform:translateY(0)"), (100, "transform:translateY(-9px)")])
                 + ".shd{transform-box:fill-box;transform-origin:center;animation:shd 3.6s ease-in-out infinite alternate}"
                 + kf("shd", [(0, "transform:scale(1);opacity:.6"), (100, "transform:scale(.78);opacity:.35")])
                 + ".turn{animation:turn 4.2s ease-in-out infinite}"
                 + kf("turn", [(0, "transform:translateX(-60px)"), (55, "transform:translateX(60px)"), (100, "transform:translateX(60px)")])
                 + ".bar2{transform-box:fill-box;transform-origin:0 50%;animation:bar2 1.2s cubic-bezier(.2,.8,.2,1) .4s both}"
                 + kf("bar2", [(0, "transform:scaleX(0)"), (100, "transform:scaleX(1)")]))
    pitch = 170
    left = (W - pitch * 7) / 2
    for k, (tier, prog, name, v, nxt, unit) in enumerate(rows):
        cx = left + pitch * k + pitch / 2
        mname, letter, _, deep = METALS[tier]
        m = f"url(#mt{tier})"
        # spotlight + fixture
        c.add(f'<polygon points="{poly([(cx - 12, 82), (cx + 12, 82), (cx + 66, 296), (cx - 66, 296)])}" fill="url(#spot)"/>',
              f'<rect x="{cx - 16}" y="74" width="32" height="9" rx="3" fill="#2A2D33"/>'
              f'<rect x="{cx - 9}" y="82" width="18" height="2.5" rx="1" fill="{BUTTER if tier else MUTED}" fill-opacity=".8"/>')
        # pedestal
        c.add(f'<ellipse class="shd" cx="{cx}" cy="262" rx="30" ry="5" fill="#000"/>',
              f'<path d="M{cx - 48} 266v26a48 9 0 0 0 96 0v-26z" fill="url(#ped)"/>'
              f'<ellipse cx="{cx}" cy="266" rx="48" ry="9" fill="#33363C"/>'
              f'<ellipse cx="{cx}" cy="266" rx="48" ry="9" fill="none" stroke="#44474E" stroke-width="1"/>')
        c.add(f'<ellipse cx="{cx}" cy="266" rx="30" ry="5" fill="#000" fill-opacity=".45"/>')
        bowl = (f"M{cx - 34} 120H{cx + 34}C{cx + 34} 166 {cx + 20} 184 {cx} 187C{cx - 20} 184 {cx - 34} 166 {cx - 34} 120Z")
        base = (f"M{cx - 5} 186h10v16h-10z M{cx - 19} 220l5-14h28l5 14z M{cx - 27} 220h54v11h-54z")
        cid = f"tr{k}"
        c.defs.append(f'<clipPath id="{cid}"><path d="{bowl} {base}"/></clipPath>')
        trophy = (f'<path d="M{cx - 32} 130C{cx - 58} 128 {cx - 56} 164 {cx - 24} 168" fill="none" stroke="{m}" stroke-width="6" stroke-linecap="round"/>'
                  f'<path d="M{cx + 32} 130C{cx + 58} 128 {cx + 56} 164 {cx + 24} 168" fill="none" stroke="{m}" stroke-width="6" stroke-linecap="round"/>'
                  f'<path d="{base}" fill="{m}"/><ellipse cx="{cx}" cy="204" rx="13" ry="4" fill="{m}"/>'
                  f'<path d="{bowl}" fill="{m}"/>'
                  f'<ellipse cx="{cx}" cy="120" rx="34" ry="7" fill="{deep}"/>'
                  f'<ellipse cx="{cx}" cy="121.5" rx="30" ry="5" fill="#000" fill-opacity=".35"/>'
                  + c.text(cx + .8, 163.5, letter, "b8", 30, "#FFFFFF", "middle", attrs=' opacity=".35"')
                  + c.text(cx, 162, letter, "b8", 30, deep, "middle")
                  + f'<g clip-path="url(#{cid})"><rect class="turn" style="animation-delay:{f1(k * .5)}s" x="{cx - 10}" y="110" '
                  f'width="20" height="125" fill="url(#hl)"/></g>')
        c.add(f'<g class="flt" style="animation-delay:{f1(-k * .5)}s">{trophy}</g>')
        # label + progress
        col = {3: BUTTER, 2: "#D3D7DD", 1: "#E39A62", 0: MUTED}[tier]
        c.add(c.text(cx, 322, name, "b7", 16, TEXT, "middle"),
              c.text(cx, 342, f"{human(v)} {unit} · {mname}", "m", 11, col, "middle", .4),
              f'<rect x="{cx - 60}" y="354" width="120" height="5" rx="2.5" fill="#1F2125"/>'
              f'<rect class="bar2" x="{cx - 60}" y="354" width="{f1(max(3, 120 * min(1, prog)))}" height="5" rx="2.5" fill="{col}"/>',
              c.text(cx, 378, "max tier" if nxt is None else f"next tier at {human(nxt)}", "m", 10.5, MUTED, "middle"))
    if d["sample"]:
        c.sample_chip(x=W - 40 - tw("auto-ranked · gold / silver / bronze", "m", 13, .5) - 140, y=29)
    return c


# ----------------------------------------------------------------------------
# (9) achievements: hexagon badges with original glyphs
# ----------------------------------------------------------------------------
def ach_glyph(name):
    n = name.lower()
    S = f'fill="none" stroke="{INK}" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"'
    F = f'fill="{INK}"'
    if "shark" in n:
        return f'<path d="M-17 9C-8 7 0 0 4-17 8-5 12 4 18 9Z" {F}/><path d="M-20 16q5-4 10 0t10 0 10 0 10 0" {S}/>'
    if "quickdraw" in n:
        return f'<path d="M5-20-12 3h11l-4 17 17-24H1z" {F}/>'
    if "yolo" in n:
        return (f'<rect x="-15" y="-15" width="30" height="30" rx="7" {S}/>'
                + "".join(f'<circle cx="{x}" cy="{y}" r="3.2" {F}/>' for x, y in [(-7, -7), (0, 0), (7, 7)]))
    if "star" in n:
        pts = []
        for i in range(10):
            r = 19 if i % 2 == 0 else 8
            a = -math.pi / 2 + i * math.pi / 5
            pts.append((r * math.cos(a), r * math.sin(a)))
        return f'<polygon points="{poly(pts)}" {F} stroke="{INK}" stroke-width="2" stroke-linejoin="round"/>'
    if "pair" in n:
        return (f'<circle cx="-7" cy="-8" r="6" {S}/><circle cx="8" cy="-8" r="6" {S}/>'
                f'<path d="M-18 14a11 9 0 0 1 22 0M-3 14a11 9 0 0 1 22 0" {S}/>')
    if "brain" in n:
        return f'<path d="M0-18a12 12 0 0 1 7 21.7V8h-14V3.7A12 12 0 0 1 0-18z" {S}/><path d="M-6 13h12M-4 18h8" {S}/>'
    if "sourcerer" in n:
        return (f'<circle cx="-9" cy="-13" r="4" {S}/><circle cx="-9" cy="14" r="4" {S}/><circle cx="9" cy="-5" r="4" {S}/>'
                f'<path d="M-9-9v19M9-1c0 8-18 5-18 11" {S}/>')
    if "heart" in n or "sponsor" in n:
        d_ = "M0 15C-14 6-19-1-17-8-15-15-6-17 0-9 6-17 15-15 17-8 19-1 14 6 0 15Z"
        return f'<path d="{d_}" {F if "heart" in n else S}/>'
    if "arctic" in n or "vault" in n:
        arms = "".join(f'<g transform="rotate({a})"><path d="M0-18V18M-5-13 0-8 5-13M-5 13 0 8 5 13" {S}/></g>'
                       for a in (0, 60, 120))
        return arms
    if "mars" in n:
        return (f'<circle r="10" {F}/><ellipse rx="20" ry="6" transform="rotate(-20)" {S}/>')
    return f'<path d="M0-18 5-5 18 0 5 5 0 18-5 5-18 0-5-5Z" {F}/>'


def card_achievements(cfg, d):
    achs = d["achievements"][:8]
    H = 318
    c = Card("achievements", W, H, "GitHub achievements", sample=d["ach_sample"])
    c.header(9, "GitHub Achievements")
    c.add(c.text(W - 40, 46, f"{len(achs)} unlocked", "m", 13, MUTED, "end", .5))
    pitch = 150
    left = (W - pitch * len(achs)) / 2
    cy, r = 158, 52
    c.css.append(".si{transform-box:fill-box;transform-origin:center;animation:si 1s cubic-bezier(.3,1.4,.5,1) both}"
                 + kf("si", [(0, "transform:rotate(-200deg) scale(0);opacity:0"), (100, "transform:none;opacity:1")])
                 + ".flp{transform-box:fill-box;transform-origin:center;animation:flp 12s ease-in-out infinite}"
                 + kf("flp", [(0, "transform:scaleX(1)"), (86, "transform:scaleX(1)"), (90, "transform:scaleX(.04)"),
                              (94, "transform:scaleX(1)"), (100, "transform:scaleX(1)")]))
    for i, (name, tier) in enumerate(achs):
        cx = left + pitch * i + pitch / 2
        col = ACCENTS[i % 4]

        def hexpts(rr):
            return [(cx + rr * math.cos(math.pi / 6 + k * math.pi / 3), cy + rr * math.sin(math.pi / 6 + k * math.pi / 3))
                    for k in range(6)]
        c.defs.append(f'<linearGradient id="hx{i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{mix(col, "#FFF", .35)}"/>'
                      f'<stop offset="1" stop-color="{mix(col, "#000", .12)}"/></linearGradient>')
        badge = (f'<polygon points="{poly([(x, y + 6) for x, y in hexpts(r)])}" fill="{mix(col, "#000", .55)}"/>'
                 f'<polygon points="{poly(hexpts(r))}" fill="url(#hx{i})" stroke-linejoin="round"/>'
                 f'<polygon points="{poly(hexpts(r - 8))}" fill="none" stroke="{INK}" stroke-opacity=".22" stroke-width="2"/>'
                 f'<g transform="translate({f1(cx)} {cy})">{ach_glyph(name)}</g>')
        inner = f'<g class="flp" style="animation-delay:{f1(i * 1.5)}s">{badge}</g>'
        if tier:
            tw_ = tw(tier, "m", 12) + 16
            inner += (f'<rect x="{f1(cx + 22)}" y="{cy - r - 4}" width="{f1(tw_)}" height="22" rx="11" fill="{TEXT}" stroke="{BG}" stroke-width="3"/>'
                      + c.text(cx + 22 + tw_ / 2, cy - r + 11.5, tier, "m", 12, INK, "middle"))
        c.add(f'<g class="si" style="animation-delay:{f1(.1 + i * .12)}s">{inner}</g>')
        lines = wrap(name, "b7", 15, pitch - 14)[:2]
        for j, ln in enumerate(lines):
            c.add(c.text(cx, cy + r + 34 + j * 19, ln, "b7", 15, TEXT, "middle"))
    if d["ach_sample"]:
        c.sample_chip(x=W - 40 - tw(f"{len(achs)} unlocked", "m", 13, .5) - 140, y=29)
    return c


# ----------------------------------------------------------------------------
# (10) competitive programming
# ----------------------------------------------------------------------------
def card_coding(cfg, d):
    H = 326
    c = Card("coding", W, H, "Competitive programming")
    c.header(10, "Competitive Programming")
    plats = cfg.get("coding", [])[:4]
    gap = 16
    tw_ = (W - 80 - gap * 3) / 4
    ty, th = 88, 206
    c.css.append(".float{animation:float 4.5s ease-in-out infinite alternate}"
                 + kf("float", [(0, "transform:translateY(0)"), (100, "transform:translateY(-6px)")])
                 + ".shine{animation:shine 7s ease-in-out infinite}"
                 + kf("shine", [(0, "transform:translateX(-160px)"), (30, "transform:translateX(460px)"), (100, "transform:translateX(460px)")])
                 + ".bar2{transform-box:fill-box;transform-origin:0 50%;animation:bar2 1.4s cubic-bezier(.2,.8,.2,1) .5s both}"
                 + kf("bar2", [(0, "transform:scaleX(0)"), (100, "transform:scaleX(1)")]))
    c.defs.append('<linearGradient id="sh" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#FFF" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#FFF" stop-opacity=".45"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/></linearGradient>')
    for i, pl in enumerate(plats):
        x = 40 + i * (tw_ + gap)
        col = ACCENTS[i % 4]
        c.defs.append(f'<clipPath id="tc{i}"><rect x="{f1(x)}" y="{ty}" width="{f1(tw_)}" height="{th}" rx="16"/></clipPath>')
        ink = INK
        body = (f'<rect x="{f1(x)}" y="{ty}" width="{f1(tw_)}" height="{th}" rx="16" fill="{col}"/>'
                f'<g clip-path="url(#tc{i})">'
                + icon_path(pl["icon"], x + tw_ - 112, ty + 52, 150, ink, ' fill-opacity=".1"')
                + f'<g transform="translate({f1(x)} 0) skewX(-20)"><rect class="shine" style="animation-delay:{f1(i * 1.1)}s" '
                f'x="-80" y="{ty}" width="70" height="{th}" fill="url(#sh)"/></g></g>'
                + icon_path(pl["icon"], x + 20, ty + 20, 26, ink)
                + c.text(x + 56, ty + 41, pl["platform"], "b8", fit_size(pl["platform"], "b8", 21, tw_ - 76), ink)
                + c.text(x + 20, ty + 70, "@" + ellipsize(pl.get("handle", ""), "m", 12, tw_ - 50), "m", 12, ink, attrs=' fill-opacity=".72"')
                + c.text(x + 20, ty + 124, pl["value"], "b8", 46, ink)
                + c.text(x + 20, ty + 148, ellipsize(pl["label"], "b7", 15, tw_ - 40), "b7", 15, ink)
                + c.text(x + 20, ty + 172, ellipsize(pl.get("detail", ""), "m", 11.5, tw_ * .55), "m", 11.5, ink, attrs=' fill-opacity=".75"')
                + c.text(x + tw_ - 20, ty + 172, ellipsize(pl.get("progress_label", ""), "m", 11.5, tw_ * .4), "m", 11.5, ink, "end", attrs=' fill-opacity=".75"')
                + f'<rect x="{f1(x + 20)}" y="{ty + 182}" width="{f1(tw_ - 40)}" height="6" rx="3" fill="{ink}" fill-opacity=".14"/>'
                f'<rect class="bar2" x="{f1(x + 20)}" y="{ty + 182}" width="{f1(max(4, (tw_ - 40) * min(1, pl.get("progress", 0))))}" '
                f'height="6" rx="3" fill="{ink}"/>')
        c.add(f'<g class="float" style="animation-delay:{f1(-i * 1.1)}s">{body}</g>')
    return c


# ----------------------------------------------------------------------------
# (11) projects: pinned-repo style cards (one SVG each, wrapped in links)
# ----------------------------------------------------------------------------
def card_project(i, pr):
    H = 220
    col = ACCENTS[i % 4]
    c = Card(f"project_{i + 1}", HALF, H, f"Project: {pr['name']}", bg=col, border=None)
    c.defs.append('<linearGradient id="sh" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#FFF" stop-opacity="0"/>'
                  '<stop offset=".5" stop-color="#FFF" stop-opacity=".4"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/></linearGradient>')
    c.css.append(".shine{animation:shine 8s ease-in-out infinite}"
                 + kf("shine", [(0, "transform:translateX(-200px)"), (28, "transform:translateX(900px)"), (100, "transform:translateX(900px)")])
                 + ".up{animation:up .8s cubic-bezier(.2,.8,.2,1) both}"
                 + kf("up", [(0, "transform:translateY(12px);opacity:0"), (100, "transform:none;opacity:1")]))
    tech = pr.get("tech", [])[:5]
    if tech:
        c.add(icon_path(tech[0], HALF - 150, 40, 170, INK, ' fill-opacity=".08"'))
    c.add(f'<g transform="skewX(-20)"><rect class="shine" style="animation-delay:{f1(i * 1.3)}s" x="-120" y="0" width="90" '
          f'height="{H}" fill="url(#sh)"/></g>')
    # repo glyph
    c.add(f'<g transform="translate(32 30)" fill="none" stroke="{INK}" stroke-width="2" stroke-linejoin="round">'
          '<path d="M3 3.5a2 2 0 0 1 2-2h12v17H5a2 2 0 0 0-2 2z"/><path d="M3 20.5a2 2 0 0 0 2 2h12v-4"/>'
          '<path d="M7.5 1.5v7l2.2-1.6 2.2 1.6v-7" fill="'+INK+'"/></g>')
    name = ellipsize(pr["name"], "b8", 26, HALF - 220)
    nw = tw(name, "b8", 26)
    c.add(c.text(64, 52, name, "b8", 26, INK))
    chip_x = 64 + nw + 12
    vis = pr.get("visibility", "Public")
    c.add(f'<rect x="{f1(chip_x)}" y="33" width="{f1(tw(vis, "m", 12) + 18)}" height="24" rx="12" fill="none" '
          f'stroke="{INK}" stroke-opacity=".55" stroke-width="1.3"/>' + c.text(chip_x + 9, 49.5, vis, "m", 12, INK))
    c.add(f'<g transform="translate({HALF - 54} 32)" fill="none" stroke="{INK}" stroke-width="2.4" stroke-linecap="round" '
          'stroke-linejoin="round"><path d="M4 18 18 4M8 4h10v10"/></g>')
    lines = wrap(pr.get("description", ""), "b5", 17, HALF - 64)
    if len(lines) > 2:
        lines = [lines[0], ellipsize(" ".join(lines[1:]), "b5", 17, HALF - 64)]
    for j, ln in enumerate(lines):
        c.add(f'<g class="up" style="animation-delay:{f1(.1 + j * .08)}s">'
              + c.text(32, 96 + j * 25, ln, "b5", 17, INK, attrs=' fill-opacity=".84"') + "</g>")
    lang = pr.get("language", "")
    lw = tw(lang, "b7", 14) + 40
    c.add(f'<g class="up" style="animation-delay:.3s"><rect x="32" y="160" width="{f1(lw)}" height="34" rx="17" fill="{INK}" fill-opacity=".1"/>'
          f'<circle cx="50" cy="177" r="5.5" fill="{INK}"/>' + c.text(62, 182, lang, "b7", 14, INK) + "</g>")
    for k, s in enumerate(tech):
        x = 32 + lw + 12 + k * 42
        c.add(f'<g class="up" style="animation-delay:{f1(.36 + k * .06)}s"><rect x="{f1(x)}" y="160" width="34" height="34" rx="10" fill="{INK}"/>'
              + icon_path(s, x + 8, 168, 18, on_dark(brand(s))) + "</g>")
    return c


# ----------------------------------------------------------------------------
# (12) link buttons + footer
# ----------------------------------------------------------------------------
def card_button(i, ln):
    w, h = 200, 64
    c = Card(f"button_{re.sub(r'[^a-z0-9]+', '', ln['label'].lower())}", w, h, ln["label"])
    c.defs.append(f'<linearGradient id="ul" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="{TANG}"/>'
                  f'<stop offset="1" stop-color="{BUTTER}"/></linearGradient>'
                  '<filter id="glow" x="-20%" y="-300%" width="140%" height="700%"><feGaussianBlur stdDeviation="3.2"/></filter>')
    c.css.append(".gl{transform-box:fill-box;transform-origin:center;animation:gl 2.8s ease-in-out infinite}"
                 + kf("gl", [(0, "transform:scaleX(.55);opacity:.45"), (50, "transform:scaleX(1);opacity:1"),
                             (100, "transform:scaleX(.55);opacity:.45")]))
    label = ln["label"]
    size = 18
    lw = tw(label, "b7", size)
    gap = 24 + 10 if ln["icon"] in ICONS else 0
    total = gap + lw
    x = (w - total) / 2
    col = on_dark(brand(ln["icon"]))
    c.add(icon_path(ln["icon"], x, 18, 24, col),
          c.text(x + gap, 36.5, label, "b7", size, TEXT),
          f'<g class="gl" style="animation-delay:{f1(i * .3)}s"><rect x="40" y="51" width="120" height="3" rx="1.5" fill="url(#ul)" filter="url(#glow)"/>'
          '<rect x="40" y="51" width="120" height="3" rx="1.5" fill="url(#ul)"/></g>')
    return c


def card_footer(cfg, d):
    H = 96
    c = Card("footer", W, H, cfg.get("footer", ""))
    msg = cfg.get("footer", "")
    fs = 21
    cw = tw("M", "m", fs)
    width = len(msg) * cw
    x = (W - width - cw) / 2
    n = len(msg)
    c.add(c.text(x, 56, msg, "m", fs, TEXT))
    c.css.append(".typ{animation:typ 14s infinite both}"
                 + kf("typ", [(0, f"transform:translateX(0);animation-timing-function:steps({n},end)"),
                              (38, f"transform:translateX({f1(width)}px)"), (92, f"transform:translateX({f1(width)}px)"),
                              (96, f"transform:translateX({f1(width)}px);opacity:1"), (98, "opacity:0;transform:translateX(0)"),
                              (100, "opacity:1;transform:translateX(0)")])
                 + ".blink{animation:blink 1s steps(2,jump-none) infinite}"
                 + kf("blink", [(0, "opacity:1"), (100, "opacity:0")])
                 + ".fade{animation:fade 14s infinite both}"
                 + kf("fade", [(0, "opacity:1"), (92, "opacity:1"), (97, "opacity:0"), (100, "opacity:0")]))
    # NB the cover is opaque card colour; it slides right one character per step
    c.add(f'<g class="typ" style="transform:translateX({f1(width)}px)"><rect class="blink" x="{f1(x)}" y="36" width="{f1(cw)}" '
          f'height="26" rx="2" fill="{TANG}"/><rect x="{f1(x + cw)}" y="30" width="{f1(width + 40)}" height="40" fill="{BG}"/></g>')
    return c


# ----------------------------------------------------------------------------
# README + main
# ----------------------------------------------------------------------------
def img(src, alt, width):
    return f'<img src="profile/cards/{src}.svg" width="{width}" alt="{esc(alt)}"/>'


def link(url, inner):
    return f'<a href="{esc(url)}">{inner}</a>'


def write_readme(cfg, d, projects, buttons):
    u = d["login"]
    views = (f"https://komarev.com/ghpvc/?username={u}&color=FF8A3D&style=flat-square&label=PROFILE+VIEWS")
    out = ["<!-- Generated by profile/render.py. Edit profile/config.json, not this file. -->", ""]

    def p(*items):
        out.extend(['<p align="center">', "  " + "\n  ".join(items), "</p>", ""])
    p(img("header", f"{d['name']}: profile header", "100%"))
    p(link(f"https://github.com/{u}", f'<img src="{esc(views)}" alt="Profile views"/>'))
    p(img("about", f"About {d['name']}", "100%"))
    p(img("stack", "Tech stack", "100%"))
    p(img("stats", "GitHub stats", "49%"), img("languages", "Most used languages", "49%"))
    p(img("streak", "Contribution streak", "100%"))
    p(img("tetris", "Contribution Tetris", "100%"))
    p(img("activity", "Contribution activity", "100%"))
    p(img("trophies", "Trophy cabinet", "100%"))
    if not d["ach_sample"]:
        p(img("achievements", "GitHub achievements", "100%"))
    if cfg.get("coding"):
        p(img("coding", "Competitive programming", "100%"))
    for k in range(0, len(projects), 2):
        p(*[link(pr["url"], img(f"project_{j + 1}", pr["name"], "49%"))
            for j, pr in list(enumerate(projects))[k:k + 2]])
    p(*[link(ln["url"], img(name, ln["label"], "13.4%")) for name, ln in buttons])
    p(img("footer", cfg.get("footer", ""), "100%"))
    with open(os.path.join(ROOT, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))


def main():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as fh:
        cfg = json.load(fh)
    print("fetching data…")
    d = load_data(cfg)
    print(f"rendering cards for @{d['login']} ({'sample' if d['sample'] else 'live'} data, "
          f"{'static' if STATIC else 'animated'})")
    for name in os.listdir(CARDS) if os.path.isdir(CARDS) else []:
        if name.startswith(("project_", "button_")) and name.endswith(".svg"):
            os.remove(os.path.join(CARDS, name))
    cards = [card_header(cfg, d), card_about(cfg, d), card_stack(cfg, d), card_stats(cfg, d), card_langs(cfg, d),
             card_streak(cfg, d), card_tetris(cfg, d), card_activity(cfg, d), card_trophies(cfg, d)]
    if not d["ach_sample"]:
        cards.append(card_achievements(cfg, d))
    elif os.path.exists(os.path.join(CARDS, "achievements.svg")):
        os.remove(os.path.join(CARDS, "achievements.svg"))
    if cfg.get("coding"):
        cards.append(card_coding(cfg, d))
    elif os.path.exists(os.path.join(CARDS, "coding.svg")):
        os.remove(os.path.join(CARDS, "coding.svg"))
    projects = cfg.get("projects", [])[:4]
    cards += [card_project(i, pr) for i, pr in enumerate(projects)]
    links = cfg.get("links", [])[:7]
    btns = [card_button(i, ln) for i, ln in enumerate(links)]
    cards += btns + [card_footer(cfg, d)]
    for c in cards:
        c.save()
    write_readme(cfg, d, projects, [(b.name, ln) for b, ln in zip(btns, links)])
    print("README.md written")


if __name__ == "__main__":
    sys.exit(main())
