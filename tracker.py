#!/usr/bin/env python3
"""Daily tracker for Product / Technical Product / Program Manager openings in the US.

Fetches listings straight from each company's careers site, compares them with
data/seen.json to flag jobs first seen today as NEW, writes docs/index.html
(a tabbed page) and emails a digest of the new openings.

Usage:
    python3 tracker.py              # fetch, update state, write page, send email
    python3 tracker.py --no-email   # same, without sending email

Email settings come from environment variables:
    GMAIL_USER, GMAIL_APP_PASSWORD, EMAIL_TO (comma-separated), PAGE_URL (optional)
Only the Python standard library is used.
"""
import datetime as dt
import html
import http.client as http_client
import json
import os
import re
import smtplib
import ssl
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SEEN_FILE = ROOT / "data" / "seen.json"
JOBS_FILE = ROOT / "data" / "jobs.json"
PAGE_FILE = ROOT / "docs" / "index.html"
DESC_DIR = ROOT / "docs" / "desc"          # one JSON file of descriptions per company
OLD_DESC_FILE = ROOT / "docs" / "descriptions.json"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
PRUNE_DAYS = 30  # forget a job after it has been gone this long

# --------------------------------------------------------------------------- filters

TITLE_INCLUDE = re.compile(
    r"product\s+manag|product\s+lead|program\s+manag|\btpm\b|\bapm\b|head\s+of\s+product|"
    r"director\W[^|]{0,25}\bproduct\b|\bvp\W[^|]{0,15}\bproduct\b|\bmgr\b[^|]{0,15}\bproduct\b|"
    r"group\s+product",
    re.I)
TITLE_EXCLUDE = re.compile(
    r"\bintern(s|ship|ships)?\b|\bco-?op\b|\bstudent\b|product\s+marketing", re.I)

US_STATE_ABBR = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
    "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
US_STATE_NAMES = [
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas",
    "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota",
    "mississippi", "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
    "new mexico", "north carolina", "north dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
    "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "district of columbia"]
US_CITIES = re.compile(
    r"san francisco|new york|\bnyc\b|seattle|los angeles|mountain view|sunnyvale|cupertino|"
    r"palo alto|menlo park|redmond|bellevue|kirkland|austin|boston|chicago|atlanta|denver|"
    r"burbank|glendale|santa monica|san jose|san diego|reston|pittsburgh|fremont|orlando|"
    r"anaheim|bay area|cambridge, ma", re.I)
NON_US = re.compile(
    r"canada|india|united kingdom|\buk\b|ireland|germany|france|japan|china|singapore|"
    r"australia|korea|brazil|mexico|israel|netherlands|switzerland|spain|italy|poland|"
    r"sweden|london|dublin|toronto|vancouver|montreal|bengaluru|bangalore|hyderabad|tokyo|"
    r"seoul|sydney|paris|munich|zurich|zürich|tel aviv|amsterdam|berlin|warsaw|madrid|"
    r"são paulo|sao paulo|taipei|hong kong|beijing|shanghai|delhi|emea|apac", re.I)


def segment_is_us(seg):
    s = seg.strip()
    if not s:
        return False
    low = s.lower()
    if re.search(r"united states|\busa\b|\bu\.s\.|\bus\b", low):
        return True
    if US_CITIES.search(s):
        return True
    if NON_US.search(s):
        return False
    if any(re.search(r"\b%s\b" % n, low) for n in US_STATE_NAMES):
        return True
    return any(a in US_STATE_ABBR for a in re.findall(r"(?:^|[,\s])([A-Z]{2})\b", s))


def is_us(location):
    return any(segment_is_us(p) for p in re.split(r"[|;/•]| or ", location or ""))


ENGINEER_ROLE = re.compile(r"\b(engineer|developer|scientist|designer|researcher)s?\b", re.I)
MANAGER_WORDS = re.compile(r"manag|\bmgr\b|\bproduct\b|\bprogram\b|\blead\b|\bhead\b|director", re.I)


def title_matches(title):
    if not TITLE_INCLUDE.search(title) or TITLE_EXCLUDE.search(title):
        return False
    # Drop roles that are really engineering jobs, e.g. "Software Engineer (AI Solutions Product Manager)"
    head = re.split(r"[(,–—|]| - ", title)[0]
    if ENGINEER_ROLE.search(head) and not MANAGER_WORDS.search(head):
        return False
    return True


def html_to_text(raw, limit=6000):
    """Turn a job-description HTML fragment into readable plain text."""
    if not raw:
        return ""
    t = html.unescape(raw) if "&lt;" in raw else raw
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", t)
    t = re.sub(r"(?i)<li[^>]*>", "\n• ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|ul|ol|h[1-6]|tr)>", "\n", t)
    t = re.sub(r"(?i)<h[1-6][^>]*>", "\n\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", "", t)).replace("\xa0", " ")
    t = "\n".join(" ".join(line.split()) for line in t.splitlines())
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t if len(t) <= limit else t[:limit].rsplit(" ", 1)[0] + " …"


def role_type(title):
    low = title.lower()
    if "program manag" in low or re.search(r"\btpm\b", low):
        return "Technical Program" if ("technical" in low or re.search(r"\btech\b", low)) else "Program"
    if "technical" in low or re.search(r"\W-?\s*tech\b", low):
        return "Technical PM"
    return "Product"

FOCUS_MAPS = re.compile(
    r"\bmaps?\b|\bmapping\b|\bgeo\b|geospatial|\bgis\b|\bnavigation\b|\bplaces\b|"
    r"\blocations?\b(?!\s*-?\s*based\s+entertainment)|\bwaze\b|google\s+earth|street\s*view|"
    r"\bspatial\b", re.I)
FOCUS_DATA = re.compile(
    r"\bdata\b(?!\s*cent(er|re))|analytics|bigquery|database|\binsights?\b|measurement|"
    r"\bmetrics\b|warehouse|\betl\b|lakehouse|dataset|looker|telemetry|business\s+intelligence", re.I)


def focus_of(j):
    """'Maps' for map/location roles (any type), 'Data' for data-related product roles, else ''."""
    text = j["title"] + " | " + (j.get("team") or "")
    if FOCUS_MAPS.search(text):
        return "Maps"
    if j["type"] in ("Product", "Technical PM") and FOCUS_DATA.search(j["title"]):
        return "Data"
    return ""

# --------------------------------------------------------------------------- http


def http(url, data=None, headers=None, tries=4, backoff=6):
    hdrs = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    hdrs.update(headers or {})
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs)
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
        except (OSError, http_client.IncompleteRead) as e:  # URLError, timeouts, resets, cut-off reads
            last = e
        time.sleep(backoff * (attempt + 1))
    raise last


def job(jid, title, location, url, posted="", team=""):
    return {"id": str(jid), "title": " ".join(html.unescape(title).split()), "location": location or "",
            "url": url, "posted": posted or "", "team": team or ""}


def ts_to_date(ts):
    try:
        return dt.datetime.utcfromtimestamp(int(ts)).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")

# --------------------------------------------------------------------------- fetchers


def fetch_anthropic():
    d = json.loads(http("https://boards-api.greenhouse.io/v1/boards/anthropic/jobs?content=true"))
    out = []
    for j in d["jobs"]:
        rec = job(j["id"], j["title"], (j.get("location") or {}).get("name", ""),
                  j["absolute_url"], (j.get("first_published") or j.get("updated_at") or "")[:10])
        rec["desc"] = html_to_text(j.get("content"))
        out.append(rec)
    return out


def fetch_openai():
    d = json.loads(http("https://api.ashbyhq.com/posting-api/job-board/openai"))
    out = []
    for j in d["jobs"]:
        if j.get("isListed") is False or j.get("employmentType") == "Intern":
            continue
        locs = [j.get("location") or ""] + [s.get("location") or "" for s in j.get("secondaryLocations") or []]
        loc = " | ".join(dict.fromkeys(x for x in locs if x))
        country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or "")
        rec = job(j["id"], j["title"], loc, j.get("jobUrl") or j.get("applyUrl"),
                  (j.get("publishedAt") or "")[:10], j.get("department") or j.get("team"))
        rec["us"] = "united states" in country.lower() or is_us(loc)
        rec["desc"] = html_to_text(j.get("descriptionHtml")) or (j.get("descriptionPlain") or "")[:6000]
        out.append(rec)
    return out


def fetch_google():
    out = []
    for q in ['"product manager"', '"program manager"']:
        page = 1
        while page <= 40:
            url = ("https://www.google.com/about/careers/applications/jobs/results?"
                   + urllib.parse.urlencode({"q": q, "location": "United States", "page": page}))
            m = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.*?data:(.*?), sideChannel", http(url), re.S)
            if not m:
                raise RuntimeError("Google page format changed (ds:1 not found)")
            d = json.loads(m.group(1))
            rows = d[0] or []
            for j in rows:
                locs = [l[0] for l in (j[9] or []) if l]
                posted = ts_to_date((j[12] or [None])[0]) if len(j) > 12 else ""
                rec = job(j[0], j[1], " | ".join(locs),
                          "https://www.google.com/about/careers/applications/jobs/results/%s-%s"
                          % (j[0], slugify(j[1])), posted, j[7] if len(j) > 7 else "")
                rec["us"] = True

                def part(i, heading=""):
                    v = j[i][1] if len(j) > i and isinstance(j[i], list) and len(j[i]) > 1 else ""
                    return (heading + "\n" + html_to_text(v)) if v else ""
                rec["desc"] = "\n\n".join(x for x in (part(10, "About the job"), part(3, "Responsibilities"),
                                                        part(4)) if x)
                out.append(rec)
            total, size = d[2] or 0, d[3] or 20
            if not rows or page * size >= total:
                break
            page += 1
            time.sleep(1)
    return out


def fetch_eightfold(base, domain, queries, url_prefix, path="/api/apply/v2/jobs", key="positions"):
    out = []
    for q in queries:
        start = 0
        for _ in range(150):
            url = base + path + "?" + urllib.parse.urlencode(
                {"domain": domain, "query": q, "location": "United States", "start": start})
            d = json.loads(http(url, headers={"Accept": "application/json"}))
            d = d.get("data", d)
            ps = d.get(key) or []
            for p in ps:
                locs = p.get("locations") or [p.get("location") or ""]
                link = p.get("canonicalPositionUrl") or (url_prefix + str(p["id"]))
                if p.get("positionUrl") and not p.get("canonicalPositionUrl"):
                    link = base + p["positionUrl"]
                out.append(job(p["id"], p.get("name") or p.get("posting_name") or "", " | ".join(locs), link,
                               ts_to_date(p.get("postedTs") or p.get("t_create")),
                               p.get("department") or p.get("business_unit")))
            start += len(ps)
            if not ps or start >= (d.get("count") or 0):
                break
            time.sleep(1.5)
    return out


MSFT_MAX_PAGES = 12  # 10 jobs per page


def fetch_microsoft(since=None):
    """Microsoft allows roughly one request per 30 s, so read newest-first and stop
    once a page holds nothing posted after `since` (the last successful run)."""
    base = "https://apply.careers.microsoft.com"
    out = []
    for q in ["product manager", "program manager"]:
        for page in range(MSFT_MAX_PAGES):
            url = base + "/api/pcsx/search?" + urllib.parse.urlencode(
                {"domain": "microsoft.com", "query": q, "location": "United States",
                 "start": page * 10, "sort_by": "timestamp"})
            try:
                d = json.loads(http(url, headers={"Accept": "application/json"}, tries=6, backoff=40))["data"]
            except urllib.error.HTTPError:
                if not out:
                    raise
                print("  Microsoft rate limit hit; keeping the %d jobs fetched so far" % len(out))
                return out
            ps = d.get("positions") or []
            dates = []
            for p in ps:
                posted = ts_to_date(p.get("postedTs"))
                dates.append(posted)
                out.append(job(p["id"], p.get("name", ""), " | ".join(p.get("locations") or []),
                               base + (p.get("positionUrl") or "/careers/job/%s" % p["id"]),
                               posted, p.get("department")))
            time.sleep(30)
            if not ps or (page + 1) * 10 >= (d.get("count") or 0):
                break
            if since and dates and max(dates) < since:
                break
    return out


def fetch_netflix():
    return fetch_eightfold("https://explore.jobs.netflix.net", "netflix.com",
                           ["product manager", "program manager"],
                           "https://explore.jobs.netflix.net/careers/job/")


def fetch_apple():
    out = []
    for q in ['"product manager"', '"program manager"', '"product management"']:
        page = 1
        while page <= 40:
            url = ("https://jobs.apple.com/en-us/search?" + urllib.parse.urlencode(
                {"search": q, "sort": "newest", "location": "united-states-USA", "page": page}))
            m = re.search(r'window\.__staticRouterHydrationData\s*=\s*JSON\.parse\((".*?")\);', http(url), re.S)
            if not m:
                raise RuntimeError("Apple page format changed (hydration data not found)")
            v = json.loads(json.loads(m.group(1)))["loaderData"]["search"]
            rows = v.get("searchResults") or []
            for r in rows:
                loc = " | ".join(l.get("name", "") for l in r.get("locations") or [])
                rec = job(r["positionId"], r["postingTitle"], loc,
                          "https://jobs.apple.com/en-us/details/%s/%s"
                          % (r["positionId"], r.get("transformedPostingTitle", "")),
                          (r.get("postDateInGMT") or "")[:10], (r.get("team") or {}).get("teamName"))
                rec["us"] = True
                rec["desc"] = (r.get("jobSummary") or "").strip()
                out.append(rec)
            if not rows or page * 20 >= (v.get("totalRecords") or 0):
                break
            page += 1
            time.sleep(1)
    return out


def fetch_disney():
    out = []
    for q in ["product manager", "program manager", "product management"]:
        page = 1
        while page <= 20:
            params = {
                "ActiveFacetID": 0, "CurrentPage": page, "RecordsPerPage": 100, "Distance": 50,
                "RadiusUnitType": 0, "Keywords": q, "Location": "United States", "ShowRadius": "False",
                "IsPagination": "True" if page > 1 else "False",
                "FacetFilters[0].ID": 6252001, "FacetFilters[0].FacetType": 2,
                "FacetFilters[0].Count": 0, "FacetFilters[0].Display": "United States",
                "FacetFilters[0].IsApplied": "true", "SearchResultsModuleName": "Search Results",
                "SearchFiltersModuleName": "Search Filters", "SortCriteria": 0, "SortDirection": 0,
                "SearchType": 5}
            url = "https://www.disneycareers.com/en/search-jobs/results?" + urllib.parse.urlencode(params)
            res = json.loads(http(url, headers={"X-Requested-With": "XMLHttpRequest"})).get("results", "")
            items = re.findall(r'<a href="(/en/job/[^"]+)"\s+data-job-id="(\d+)"[^>]*>(.*?)</a>', res, re.S)
            for href, jid, inner in items:
                def grab(cls):
                    m = re.search(r'class="%s">(.*?)<' % cls, inner, re.S)
                    return html.unescape(m.group(1)).strip() if m else ""
                t = re.search(r"<h2>(.*?)</h2>", inner, re.S)
                posted = grab("job-date-posted")
                try:
                    posted = dt.datetime.strptime(posted.replace(".", ""), "%b %d, %Y").strftime("%Y-%m-%d")
                except ValueError:
                    pass
                rec = job(jid, html.unescape(t.group(1)) if t else "", re.sub(r"\s+", " ", grab("job-location")),
                          "https://www.disneycareers.com" + href, posted, grab("job-brand"))
                rec["us"] = True
                out.append(rec)
            pages = re.search(r'data-total-pages="(\d+)"', res)
            if not items or not pages or page >= int(pages.group(1)):
                break
            page += 1
            time.sleep(1)
    return out


def fetch_amazon():
    out = []
    for q in ["product manager"]:  # Amazon: product roles only (its program-manager list is ~700 roles)
        offset = 0
        while offset < 3000:
            url = "https://www.amazon.jobs/en/search.json?" + urllib.parse.urlencode(
                {"base_query": q, "country": "USA", "result_limit": 100, "offset": offset, "sort": "recent"})
            d = json.loads(http(url, headers={"Accept": "application/json"}))
            rows = d.get("jobs") or []
            for j in rows:
                try:
                    posted = dt.datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").strftime("%Y-%m-%d")
                except ValueError:
                    posted = ""
                rec = job(j.get("id_icims") or j["id"], j["title"], j.get("normalized_location") or j.get("location"),
                          "https://www.amazon.jobs" + j["job_path"], posted, j.get("company_name"))
                rec["us"] = j.get("country_code") == "USA"
                if role_type(rec["title"]) not in ("Product", "Technical PM"):
                    continue
                parts = [("", j.get("description")), ("Basic qualifications", j.get("basic_qualifications")),
                         ("Preferred qualifications", j.get("preferred_qualifications"))]
                rec["desc"] = "\n\n".join((h + "\n" if h else "") + html_to_text(v) for h, v in parts if v)
                out.append(rec)
            offset += len(rows)
            if not rows or offset >= (d.get("hits") or 0):
                break
            time.sleep(1)
    return out


def detail_netflix(j):
    d = json.loads(http("https://explore.jobs.netflix.net/api/apply/v2/jobs/%s?domain=netflix.com" % j["id"],
                        headers={"Accept": "application/json"}))
    return html_to_text(d.get("job_description"))


def detail_disney(j):
    h = http(j["url"])
    m = re.search(r'class="ats-description__content"[^>]*>(.*?)<(?:div|section)[^>]*class="job-description__(?:btn|about)',
                  h, re.S)
    return html_to_text(m.group(1)) if m else ""


# Companies whose search results lack descriptions: fetch each new job's page once, then cache.
DETAIL_FETCHERS = {"netflix": detail_netflix, "disney": detail_disney}
MAX_DETAIL_FETCHES = 80  # per company per run


COMPANIES = [
    # key, name, fetcher, brand color, manual search link
    ("google", "Google", fetch_google, "#1a73e8",
     "https://www.google.com/about/careers/applications/jobs/results?q=%22product%20manager%22&location=United%20States"),
    ("openai", "OpenAI", fetch_openai, "#10a37f", "https://openai.com/careers/search/"),
    ("anthropic", "Anthropic", fetch_anthropic, "#d97757", "https://www.anthropic.com/jobs"),
    ("disney", "Disney", fetch_disney, "#113ccf",
     "https://www.disneycareers.com/en/search-jobs/product%20manager/United%20States/391/1/2/6252001/39x76/-98x5/50/2"),
    ("netflix", "Netflix", fetch_netflix, "#e50914",
     "https://explore.jobs.netflix.net/careers?query=product%20manager&location=United%20States"),
    ("microsoft", "Microsoft", fetch_microsoft, "#0078d4",
     "https://apply.careers.microsoft.com/careers?query=product%20manager&location=United%20States"),
    ("amazon", "Amazon", fetch_amazon, "#ff9900",
     "https://www.amazon.jobs/en/search?base_query=product+manager&country=USA"),
    ("apple", "Apple", fetch_apple, "#6e6e73",
     "https://jobs.apple.com/en-us/search?search=%22product%20manager%22&sort=newest&location=united-states-USA"),
]

# --------------------------------------------------------------------------- state


INCREMENTAL = {"microsoft"}  # companies whose list is built up over successive runs
DETAIL_KEYS = ("title", "location", "url", "posted", "team", "type")


def today_str():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo(os.environ.get("TRACKER_TZ", "Asia/Seoul"))).strftime("%Y-%m-%d")
    except Exception:
        return dt.datetime.utcnow().strftime("%Y-%m-%d")


def load_seen():
    if SEEN_FILE.exists():
        return json.loads(SEEN_FILE.read_text())
    return {"companies": {}}


def run():
    today = today_str()
    seen = load_seen()
    descs = {}
    if OLD_DESC_FILE.exists():
        descs.update(json.loads(OLD_DESC_FILE.read_text()))
    for f in DESC_DIR.glob("*.json") if DESC_DIR.exists() else []:
        descs.update(json.loads(f.read_text()))
    results = []
    for key, name, fetch, color, link in COMPANIES:
        entry = {"key": key, "name": name, "color": color, "link": link, "jobs": [], "error": None}
        print("Fetching %s ..." % name, flush=True)
        try:
            if key in INCREMENTAL:
                last = seen.get("last_run", {}).get(key)
                since = ((dt.date.fromisoformat(last) - dt.timedelta(days=1)).isoformat() if last else None)
                raw = fetch(since)
            else:
                raw = fetch()
            jobs, ids = [], set()
            for j in raw:
                if j["id"] in ids or not title_matches(j["title"]):
                    continue
                if not j.pop("us", None) and not is_us(j["location"]):
                    continue
                ids.add(j["id"])
                j["type"] = role_type(j["title"])
                jobs.append(j)
            baseline = key not in seen["companies"]
            known = seen["companies"].setdefault(key, {})
            for j in jobs:
                rec = known.setdefault(j["id"], {"first_seen": today})
                if baseline:
                    rec["baseline"] = True
                rec["last_seen"] = today
                j["first_seen"] = rec["first_seen"]
                j["new"] = rec["first_seen"] == today and not rec.get("baseline")
                if key in INCREMENTAL:
                    rec["job"] = {k: j[k] for k in DETAIL_KEYS}
            if key in INCREMENTAL:  # also list jobs collected on earlier runs
                for jid, rec in known.items():
                    if jid not in ids and "job" in rec:
                        jobs.append(dict(rec["job"], id=jid, first_seen=rec["first_seen"], new=False))
            seen.setdefault("last_run", {})[key] = today
            cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=PRUNE_DAYS)).isoformat()
            for jid in [i for i, r in known.items() if r.get("last_seen", "") < cutoff]:
                del known[jid]
            fetched = 0
            for j in jobs:
                j["focus"] = focus_of(j)
                dkey = key + ":" + j["id"]
                text = j.pop("desc", "")
                if text:
                    descs[dkey] = text
                elif dkey not in descs and key in DETAIL_FETCHERS and fetched < MAX_DETAIL_FETCHES:
                    fetched += 1
                    try:
                        descs[dkey] = DETAIL_FETCHERS[key](j)
                    except Exception as ex:
                        print("  description fetch failed for %s: %s" % (j["id"], ex))
                    time.sleep(1)
            if key in INCREMENTAL:  # stored jobs pass through today's filters too
                jobs = [j for j in jobs if title_matches(j["title"])]
            jobs.sort(key=lambda j: (j["new"], bool(j["focus"]), j["first_seen"], j["posted"]), reverse=True)
            entry["jobs"] = jobs
            entry["baseline"] = baseline
            print("  %d matching US jobs, %d new%s" % (len(jobs), sum(j["new"] for j in jobs),
                                                         " (first run: baseline)" if baseline else ""))
        except Exception as e:  # keep going; show the failure on the page
            entry["error"] = "%s: %s" % (type(e).__name__, e)
            print("  FAILED: %s" % entry["error"])
            traceback.print_exc(limit=1)
        results.append(entry)

    live = {c["key"] + ":" + j["id"] for c in results for j in c["jobs"]}
    failed = {c["key"] for c in results if c["error"]}
    descs = {k: v for k, v in descs.items() if v and (k in live or k.split(":")[0] in failed)}
    DESC_DIR.mkdir(parents=True, exist_ok=True)
    for c in results:
        part = {k: v for k, v in descs.items() if k.split(":")[0] == c["key"]}
        (DESC_DIR / (c["key"] + ".json")).write_text(json.dumps(part, ensure_ascii=False, sort_keys=True))
    if OLD_DESC_FILE.exists():
        OLD_DESC_FILE.unlink()
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(seen, indent=1, sort_keys=True))
    JOBS_FILE.write_text(json.dumps({"date": today, "companies": results}, indent=1))
    updated = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    PAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    PAGE_FILE.write_text(render_page(results, today))
    print("Wrote %s" % PAGE_FILE)
    return results, today, updated

# --------------------------------------------------------------------------- page

e = html.escape


def fmt_date(s):
    try:
        return dt.date.fromisoformat(s).strftime("%b %d")
    except ValueError:
        return s or "—"


def job_rows(jobs, show_company=None, ckey=None):
    rows = []
    for j in jobs:
        key = (ckey or j.get("company_key", "")) + ":" + j["id"]
        fold = ('<details class="dd" data-k="%s"><summary>Description</summary><div class="desc"></div></details>'
                % e(key))
        rows.append(
            '<tr class="%s" data-type="%s" data-focus="%s" data-text="%s">'
            '<td>%s<a href="%s" target="_blank" rel="noopener">%s</a>%s%s%s</td>'
            '<td><span class="tag t-%s">%s</span></td><td>%s</td><td>%s</td><td class="d">%s</td><td class="d">%s</td></tr>'
            % ("new" if j["new"] else "", slugify(j["type"]), (j.get("focus") or "").lower(),
               e((j["title"] + " " + j["location"] + " " + j["team"]).lower()),
               '<span class="pill">NEW</span>' if j["new"] else "",
               e(j["url"]), e(j["title"]),
               ' <span class="star s-%s">★ %s</span>' % (j["focus"].lower(), j["focus"]) if j.get("focus") else "",
               '<span class="co" style="color:%s">%s</span>' % show_company if show_company else "",
               fold,
               slugify(j["type"]), e(j["type"]), e(j["location"]), e(j["team"]),
               fmt_date(j["posted"]), fmt_date(j["first_seen"])))
    return "\n".join(rows)


TABLE_HEAD = ('<table><thead><tr><th>Role</th><th>Type</th><th>Location</th><th>Team</th>'
              '<th>Posted</th><th>First seen</th></tr></thead><tbody>%s</tbody></table>')


def render_page(results, today, *, snapshot_time=None, embedded_descriptions=None):
    new_all = [(c, j) for c in results for j in c["jobs"] if j["new"]]
    tabs, panels = [], []

    tabs.append('<button class="tab active sp sp-new" data-tab="new" style="--c:#d97706">New today <b>%d</b></button>' % len(new_all))
    if new_all:
        body = "\n".join(job_rows([j], (c["color"], c["name"]), c["key"]) for c, j in new_all)
        panels.append('<section id="p-new" class="panel active">%s</section>' % (TABLE_HEAD % body))
    else:
        panels.append('<section id="p-new" class="panel active"><p class="empty">No new openings since the last check.</p></section>')

    focus_all = [(c, j) for c in results for j in c["jobs"] if j.get("focus")]
    focus_all.sort(key=lambda cj: (cj[1]["new"], cj[1]["first_seen"], cj[1]["posted"]), reverse=True)
    n_focus_new = sum(j["new"] for _, j in focus_all)
    tabs.append('<button class="tab sp sp-focus" data-tab="focus" style="--c:#7c3aed">★ Maps &amp; Data <b>%d</b>%s</button>'
                % (len(focus_all), '<i>+%d</i>' % n_focus_new if n_focus_new else ""))
    sections = []
    for kind, heading, blurb in (
            ("Maps", "Maps &amp; location", "Roles that mention Maps, Geo, navigation, Places, location or geospatial work"),
            ("Data", "Data-related product management", "Product Manager / Technical PM roles on data, analytics, insights or measurement")):
        rows = [(c, j) for c, j in focus_all if j["focus"] == kind]
        body = ("\n".join(job_rows([j], (c["color"], c["name"]), c["key"]) for c, j in rows) if rows else "")
        sections.append('<div class="fhead"><h2>%s <span>%d</span></h2><p>%s</p></div>%s'
                        % (heading, len(rows), blurb,
                           TABLE_HEAD % body if rows else '<p class="empty">None open right now.</p>'))
    panels.append('<section id="p-focus" class="panel">%s</section>' % "".join(sections))

    for c in results:
        n_new = sum(j["new"] for j in c["jobs"])
        badge = '<i>+%d</i>' % n_new if n_new else ""
        count = "!" if c["error"] else str(len(c["jobs"]))
        tabs.append('<button class="tab" data-tab="%s" style="--c:%s">%s <b>%s</b>%s</button>'
                    % (c["key"], c["color"], e(c["name"]), count, badge))
        head = ('<div class="chead" style="border-color:%s"><h2>%s</h2><a href="%s" target="_blank" rel="noopener">'
                'Open %s careers search →</a></div>' % (c["color"], e(c["name"]), e(c["link"]), e(c["name"])))
        if c["error"]:
            inner = ('<p class="err">Couldn\'t fetch %s automatically today (%s). Use the search link above.</p>'
                     % (e(c["name"]), e(c["error"][:200])))
        elif not c["jobs"]:
            inner = '<p class="empty">No matching US openings right now.</p>'
        else:
            note = ('<p class="note">First run for this company: current openings are recorded as the baseline; '
                    'anything that appears from tomorrow on is marked NEW.</p>' if c.get("baseline") else "")
            inner = note + TABLE_HEAD % job_rows(c["jobs"], None, c["key"])
        panels.append('<section id="p-%s" class="panel">%s%s</section>' % (c["key"], head, inner))

    total = sum(len(c["jobs"]) for c in results)
    return PAGE_TEMPLATE % {
        "date": dt.date.fromisoformat(today).strftime("%A, %B %d, %Y"),
        "total": total, "new": len(new_all),
        "descriptions": json.dumps(embedded_descriptions or {}).replace("<", r"<"),
        "updated": (snapshot_time or dt.datetime.utcnow()).strftime("%Y-%m-%d %H:%M UTC"),
        "tabs": "\n".join(tabs), "panels": "\n".join(panels)}


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PM Job Tracker</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2129;--mute:#6b7280;--line:#e5e7eb;--new:#fff7e0;--newline:#f5b400}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
header{padding:24px 28px 8px}h1{margin:0;font-size:22px}header p{margin:4px 0 0;color:var(--mute)}
.stats b{color:var(--ink)}
.bar{position:sticky;top:0;z-index:2;background:var(--bg);padding:10px 28px 0;border-bottom:1px solid var(--line)}
.tabs{display:flex;gap:4px;flex-wrap:wrap}
.tab{border:0;background:none;padding:9px 12px 10px;font:inherit;color:var(--mute);cursor:pointer;border-bottom:3px solid transparent;border-radius:6px 6px 0 0}
.tab b{font-weight:600;color:var(--ink);margin-left:2px}.tab i{font-style:normal;font-size:11px;font-weight:700;background:var(--newline);color:#3b2a00;border-radius:9px;padding:1px 6px;margin-left:5px}
.tab:hover{background:#eceef2}.tab.active{color:var(--ink);border-bottom-color:var(--c);font-weight:600;background:var(--card)}
.tab.sp{font-weight:600;border-radius:8px 8px 0 0}
.sp-new{background:#fff4d6;color:#92400e}.sp-new:hover{background:#ffeab0}.sp-new.active{background:#ffe7a3;color:#78350f}
.sp-focus{background:#f1ecff;color:#6d28d9}.sp-focus:hover{background:#e6dcff}.sp-focus.active{background:#e2d6ff;color:#4c1d95}
.sp-new b,.sp-focus b{color:inherit}.sp-focus{margin-right:14px;position:relative}
.sp-focus:after{content:"";position:absolute;right:-9px;top:8px;bottom:10px;border-right:1px solid var(--line)}
.tools{display:flex;gap:14px;align-items:center;padding:10px 0}
.tools input[type=search]{flex:0 1 320px;padding:7px 10px;border:1px solid var(--line);border-radius:6px;font:inherit}
.tools select{padding:6px 8px;border:1px solid var(--line);border-radius:6px;font:inherit;background:#fff}
.tools label{color:var(--mute);user-select:none}
main{padding:16px 28px 40px}.panel{display:none}.panel.active{display:block}
.chead{display:flex;justify-content:space-between;align-items:baseline;border-left:5px solid;padding-left:10px;margin-bottom:12px}
.chead h2{margin:0;font-size:18px}.chead a{color:var(--mute);font-size:13px}
table{width:100%%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th{text-align:left;font-size:12px;font-weight:600;color:var(--mute);background:#fafbfc;padding:8px 10px;border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}tr:last-child td{border-bottom:0}
td a{color:var(--ink);text-decoration:none;font-weight:500}td a:hover{text-decoration:underline}
td.d{white-space:nowrap;color:var(--mute)}
tr.new td{background:var(--new)}tr.new td:first-child{box-shadow:inset 4px 0 0 var(--newline)}
.pill{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.04em;background:var(--newline);color:#3b2a00;border-radius:4px;padding:1px 5px;margin-right:7px;vertical-align:1px}
.co{display:block;font-size:12px;font-weight:600;margin-top:2px}
.tag{font-size:11px;padding:2px 7px;border-radius:10px;white-space:nowrap;background:#eef2ff;color:#3730a3}
.t-technical-pm{background:#ecfdf5;color:#065f46}.t-program,.t-technical-program{background:#fdf2f8;color:#9d174d}
.empty,.note{color:var(--mute)}.note{font-size:13px}.err{background:#fef2f2;color:#991b1b;padding:10px 12px;border-radius:6px}
.hide{display:none}
.dd{margin-top:3px}.dd summary{cursor:pointer;color:var(--mute);font-size:12px;width:max-content;user-select:none}
.dd summary:hover{color:var(--ink)}.dd[open] summary{color:var(--ink);font-weight:600}
.desc{white-space:pre-line;font-size:13px;line-height:1.5;color:#374151;background:#fafbfc;border:1px solid var(--line);
 border-radius:6px;padding:10px 12px;margin-top:6px;max-height:420px;overflow:auto;max-width:760px}
.star{display:inline-block;font-size:11px;font-weight:600;border-radius:4px;padding:0 5px;margin-left:6px;vertical-align:1px}
.s-maps{background:#e0f2fe;color:#075985}.s-data{background:#ede9fe;color:#5b21b6}
.fhead{margin:6px 0 10px;border-left:5px solid #7c3aed;padding-left:10px}.fhead+table{margin-bottom:28px}
.fhead h2{margin:0;font-size:18px}.fhead h2 span{color:var(--mute);font-weight:500}.fhead p{margin:2px 0 0;color:var(--mute);font-size:13px}
</style></head><body>
<header><h1>Product &amp; Program Manager openings, US</h1>
<p class="stats">%(date)s · <b>%(new)d new</b> today · %(total)d open roles tracked · updated %(updated)s</p></header>
<div class="bar"><nav class="tabs">%(tabs)s</nav>
<div class="tools"><input type="search" id="q" placeholder="Filter by title, location or team…">
<select id="rt"><option value="">All role types</option><option value="product">Product Manager</option>
<option value="technical-pm">Technical PM</option><option value="technical-program">Technical Program Manager</option>
<option value="program">Program Manager</option></select>
<select id="fx"><option value="">All roles</option><option value="maps">★ Maps only</option><option value="data">★ Data only</option></select>
<label><input type="checkbox" id="onlynew"> New only</label></div></div>
<main>%(panels)s</main>
<script>
const tabs=document.querySelectorAll('.tab'),q=document.getElementById('q'),onlyNew=document.getElementById('onlynew'),rt=document.getElementById('rt'),fx=document.getElementById('fx');
function apply(){const t=q.value.trim().toLowerCase();document.querySelectorAll('tbody tr').forEach(r=>{
 r.classList.toggle('hide',(t&&!r.dataset.text.includes(t))||(onlyNew.checked&&!r.classList.contains('new'))||(rt.value&&r.dataset.type!==rt.value)||(fx.value&&r.dataset.focus!==fx.value));});}
function show(k){tabs.forEach(b=>b.classList.toggle('active',b.dataset.tab===k));
 document.querySelectorAll('.panel').forEach(p=>p.classList.toggle('active',p.id==='p-'+k));history.replaceState(null,'','#'+k);}
tabs.forEach(b=>b.onclick=()=>show(b.dataset.tab));q.oninput=apply;onlyNew.onchange=apply;rt.onchange=apply;fx.onchange=apply;
if(location.hash&&document.getElementById('p-'+location.hash.slice(1)))show(location.hash.slice(1));
const descP={};
for(const [key, descriptions] of Object.entries(%(descriptions)s)){
 descP[key]=Promise.resolve(descriptions);
}
document.addEventListener('toggle',ev=>{const d=ev.target;if(!d.classList||!d.classList.contains('dd')||!d.open||d.dataset.done)return;
 const box=d.querySelector('.desc');box.textContent='Loading…';
 const co=d.dataset.k.split(':')[0];
 descP[co]=descP[co]||fetch('desc/'+co+'.json',{cache:'no-cache'}).then(r=>r.json()).catch(()=>({}));
 descP[co].then(all=>{const t=all[d.dataset.k];d.dataset.done=1;
  box.textContent=t||'No description available here. Open the posting for details.';});},true);
</script></body></html>
"""

# --------------------------------------------------------------------------- email


# Higher weights put direct place-data matches ahead of adjacent product work.
EMAIL_INTERESTS = [
    (12, "Place data & discovery", r"pois?|points? of interest|place[s]? data|local (?:search|discovery|flagships)|business (?:listings|profiles)|merchant data|local businesses"),
    (10, "Reviews & contributions", r"(?:customer|user|merchant|consumer) reviews|ratings (?:and|&) reviews|user.generated content|ugc"),
    (9, "Maps & location", r"maps|geospatial|geocoding|geolocation|location intelligence|location data|street view|waze"),
    (6, "Data quality & search", r"data quality|entity resolution|knowledge graphs?|search (?:quality|relevance|ranking)|recommendation systems?"),
    (4, "Data products", r"data (?:products?|platforms?|infrastructure|governance|analytics)|analytics platform"),
    (4, "Strategy & growth", r"monetization|pricing strategy|commercialization|marketplace strategy|business strategy|growth strategy"),
]


def email_matches(job, description):
    heading = job["title"] + " " + (job.get("team") or "")
    score, tags = 0, []
    for weight, label, pattern in EMAIL_INTERESTS:
        regex = r"\b(?:" + pattern + r")\b"
        if re.search(regex, heading, re.I):
            score += weight * 2
        elif re.search(regex, description, re.I):
            score += weight
        else:
            continue
        tags.append(label)
    # Generic strategy language is common in PM descriptions.
    if re.search(r"\bstrategy\b", heading, re.I) and "Strategy & growth" not in tags:
        score += 8
        tags.append("Strategy & growth")
    if job.get("focus") == "Data" and not tags:
        score, tags = 3, ["Data & analytics"]
    return score, tags


def render_email(results, today, page_url, updated, *, saved_descriptions=None):
    roles = []
    for company in results:
        if saved_descriptions is None:
            path = DESC_DIR / (company["key"] + ".json")
            descriptions = json.loads(path.read_text()) if path.exists() else {}
        else:
            descriptions = saved_descriptions[company["key"]]
        for job in company["jobs"]:
            if job["type"] not in ("Product", "Technical PM"):
                continue
            description = descriptions.get(company["key"] + ":" + job["id"], "")
            score, tags = email_matches(job, description)
            roles.append((score, tags, company["name"], job))
    roles.sort(key=lambda row: (row[0], row[3]["posted"] or "", row[3]["first_seen"]), reverse=True)
    new = [row for row in roles if row[3]["new"]]
    matches = [row for row in roles if row[0] and not row[3]["new"]]
    date = dt.date.fromisoformat(today).strftime("%a, %b %d")
    subject = "US PM jobs · %s · %d newly found · %d new matches" % (
        date, len(new), sum(bool(row[0]) for row in new))
    errors = [e(c["name"]) for c in results if c["error"]]
    failed = len(errors) == len(results)
    status = "Job refresh failed" if failed else "Jobs last updated"
    if errors:
        subject = ("Refresh failed" if failed else "Partial refresh") + " · " + subject
    parts = [
        '<div style="max-width:660px;font:15px/1.5 Arial,sans-serif;color:#182942">',
        '<h2 style="margin:0">US product management · %s</h2>' % date,
        '<div style="color:#475569">%s: <b>%s</b></div>' %
        (status, updated.strftime("%Y-%m-%d %H:%M:%S KST")),
    ]
    if errors:
        parts.append('<p style="color:#991b1b">Unavailable: %s</p>' % ", ".join(errors))
    if not failed:
        parts.append('<p><b>%d newly found</b> · %d product roles tracked</p>' % (len(new), len(roles)))
        if not new:
            parts.append('<p>No new product manager roles found in this refresh.</p>')
    for heading, rows in [
        ("New matches for you", [row for row in new if row[0]]),
        ("Other new PM roles", [row for row in new if not row[0]]),
        ("Best matches from earlier checks", matches[:5]),
    ]:
        if not rows:
            continue
        parts.append('<h3 style="margin:18px 0 2px;color:#5038a3">%s</h3>' % heading)
        for _, tags, company, job in rows:
            posted = "Posted " + job["posted"] if job["posted"] else "Posting date unavailable"
            parts.append('<div style="padding:10px 0;border-bottom:1px solid #dde3eb">'
                         '<b>%s · <a style="color:#1456a0" href="%s">%s</a></b>'
                         '<div style="font-size:13px;color:#475569">%s · %s · First seen %s</div>'
                         '<div style="font-size:13px;color:#067464">%s</div></div>' %
                         tuple(map(e, (company, job["url"], job["title"], job["location"] or "US",
                                       posted, job["first_seen"], " · ".join(tags[:3])))))
    parts.append('<p>All listings, including program management, are in the attached HTML.</p>')
    if page_url:
        parts.append('<a href="%s">Open the full tracker</a>' % e(page_url))
    return subject, "".join(parts) + "</div>"


def send_email(results, today, updated):
    user, pw, to = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD"), os.environ.get("EMAIL_TO")
    if not (user and pw and to):
        print("Email skipped: GMAIL_USER / GMAIL_APP_PASSWORD / EMAIL_TO not set.")
        return
    subject, body = render_email(results, today, os.environ.get("PAGE_URL", ""), updated)
    msg = MIMEMultipart("mixed")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.attach(MIMEText(body, "html", "utf-8"))
    page = MIMEApplication(PAGE_FILE.read_bytes(), _subtype="html")
    page.add_header("Content-Disposition", "attachment", filename="pm-jobs-%s.html" % today)
    msg.attach(page)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(user, pw)
        s.sendmail(user, [a.strip() for a in to.split(",") if a.strip()], msg.as_string())
    print("Email sent: %s" % subject)


def write_email_json(results, today, updated):
    """Publish the digest so a Google Apps Script trigger can send it (no SMTP password needed)."""
    subject, body = render_email(results, today, os.environ.get("PAGE_URL", ""), updated)
    (PAGE_FILE.parent / "email.json").write_text(json.dumps(
        {"date": today, "subject": subject, "html": body,
         "generated": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}))


if __name__ == "__main__":
    res, day, updated = run()
    write_email_json(res, day, updated)
    if "--no-email" not in sys.argv:
        send_email(res, day, updated)
    if all(c["error"] for c in res):
        sys.exit("All fetchers failed.")
