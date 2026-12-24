import os
import requests
import json
import re
import datetime
from pathlib import Path
from remote_job_core.paths import PROJECT_ROOT
from dateutil import parser as date_parser
import time
import random
from bs4 import BeautifulSoup
import html as _html
# NOTE: this file used to call urllib3.disable_warnings(InsecureRequestWarning)
# so the insecure requests below would not complain. The warning is the only
# signal that verification was skipped, so suppressing it made the downgrade
# invisible in every log. Nothing here disables verification any more, and the
# suppression stays removed on purpose: if a future change reintroduces an
# unverified request, it should be loud.


# =============================================================================
# RSS PARSER
# =============================================================================

# ---- feedparser for RSS ----
try:
    import feedparser
    print("feedparser is available")
except ImportError:
    feedparser = None

# ---- Detail page cache for truncated summaries ----
try:
    from tools.detail_cache import DetailCache
    _detail_cache = DetailCache()
    print("detail cache is available")
except ImportError:
    _detail_cache = None


def _enrich_with_detail_cache(jobs, board_name):
    """For jobs with a short summary (< 300 chars), fetch the detail page
    through the cache and set job['description'] to the full text."""
    if _detail_cache is None:
        return jobs
    enriched = 0
    for job in jobs:
        summary = job.get("summary") or ""
        apply_url = job.get("apply_url") or ""
        if not summary or len(summary) >= 300:
            continue
        if not apply_url:
            continue
        result = _detail_cache.get(apply_url)
        if result and result.get("status") == 200 and result.get("content"):
            job["description"] = result["content"][:20000]
            enriched += 1
    if enriched:
        print(f"  {board_name}: enriched {enriched} jobs with detail cache")
    return jobs


# =============================================================================
# RSS PARSER
# =============================================================================

def fetch_authentic_jobs_rss(feed_url="https://authenticjobs.com/rss?category=Developer"):
    if feedparser is None:
        print("  feedparser not installed; falling back to HTML parser for AuthenticJobs")
        return []
    d = feedparser.parse(feed_url)
    out = []
    for e in d.entries:
        title = e.title or ""
        if EXCLUDE_FILTER.search(title) or not re.search(TECH_FILTER, title):
            continue
        # C3: stack from title + feed summary, not the title alone.
        summary = clean_html(getattr(e, "summary", ""))[:200]
        out.append({
            "job_title": title,
            "company": "",
            "salary": "",
            "tech_stack": _stack_from(title, summary),
            "timezone": "Remote",
            "apply_url": e.link,
            "summary": summary,
            "posted_date_iso": normalize_date(getattr(e, "published", None), "AuthenticJobs"),
            "source": "AuthenticJobs"
        })
    return out


def fetch_weworkremotely_rss(feed_url="https://weworkremotely.com/categories/remote-programming-jobs.rss"):
    """Parse WeWorkRemotely RSS feed"""
    if feedparser is None:
        print("  feedparser not installed; trying direct requests for WWR")
        return []
    d = feedparser.parse(feed_url)
    out = []
    for e in d.entries:
        title = e.title or ""
        # WWR format: "Title at Company (Location)"
        company = ""
        if " at " in title:
            parts = title.split(" at ")
            title = parts[0].strip()
            company = parts[1].strip()
            # Remove location suffix if present
            if " (" in company:
                company = company.split(" (")[0].strip()

        if EXCLUDE_FILTER.search(title) or not re.search(TECH_FILTER, title):
            continue

        if not (EXP_FILTER.search(title) or 
                any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
            continue

        # C3: stack from title + feed summary, not the title alone.
        summary = clean_html(getattr(e, "summary", ""))[:300]
        out.append({
            "job_title": title,
            "company": company,
            "salary": "",
            "tech_stack": _stack_from(title, summary),
            "timezone": "Remote",
            "apply_url": e.link,
            "summary": summary,
            "posted_date_iso": normalize_date(getattr(e, "published", None), "WeWorkRemotely"),
            "source": "WeWorkRemotely"
        })
    return out


# =============================================================================
# UTILITY FUNCTIONS
# =============================================================================

def normalize_date(date_value, source="unknown"):
    """Normalize any date format to ISO (YYYY-MM-DD)."""
    try:
        ts = None
        if isinstance(date_value, (int, float)):
            ts = float(date_value)
        elif isinstance(date_value, str):
            s = date_value.strip()
            if len(s) >= 10 and s[4] == "-" and s[7] == "-":
                return s[:10]
            try:
                ts = float(s)
            except ValueError:
                ts = None
        if ts is not None:
            if ts > 10_000_000_000:
                ts /= 1000
            return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%d")

        if date_value:
            return date_parser.parse(str(date_value)).strftime("%Y-%m-%d")
    except Exception as e:
        print(f"  Warning: Could not parse date '{date_value}' from {source}: {e}")
    return datetime.date.today().isoformat()


def clean_html(raw_html):
    if not raw_html:
        return ""
    cleaned = re.sub(r"<.*?>", "", str(raw_html))
    return _html.unescape(cleaned).strip()


# === C3 HELPERS (AUDIT 2026-10-18) ==========================================
# The scorer only sees `title + summary + tech_stack`. Nine parsers used to
# write stub summaries ("Himalayas remote listing", ...) which (a) scored
# every such job 0 — "No recognizable tech skills in job" — and (b) defeated
# the country filter, which scans summary text. These helpers give every card
# parser a real-description path.

_CARD_DESC_SELECTORS = [
    '[class*="description"]',
    ".description",
    "[class*=\"snippet\"]",
    "[class*=\"summary\"]",
    "[class*=\"excerpt\"]",
    "p",
]


# Cap for stored full descriptions (chars). Full text is kept for the
# evidence extractor; the Sheet still receives the short summary.
FULL_DESCRIPTION_CAP = 20000


def _full_description(text) -> str:
    """Cleaned, capped FULL job description for the evidence layer.

    Phase 2 (2026-10-31): boards that ship the whole posting (Arbeitnow
    verified live: 7.2 KB description, Remotive, RemoteOK, Himalayas,
    Jobicy, TheMuse, WorkingNomads, Adzuna) had it truncated to 200 chars
    at ingestion, so no amount of extraction could recover the text. The
    Sheet keeps the short summary; this full text feeds the extractor.
    """
    if not text:
        return ""
    return clean_html(str(text))[:FULL_DESCRIPTION_CAP]


def _card_description(element, title="", company="", limit=300):
    """Best available description text from a job card.

    Tries common description selectors first, then falls back to the card's
    own text (title/company echoes removed). Returns "" rather than a stub:
    an empty summary is honest input for the scorer and the country filter,
    a fake sentence is not.
    """
    if element is None:
        return ""
    try:
        for sel in _CARD_DESC_SELECTORS:
            node = element.select_one(sel)
            if node is None:
                continue
            text = clean_text(node)
            if text and text != title and text != company:
                return text[:limit]
        text = clean_text(element)
    except Exception:
        return ""
    if not text:
        return ""
    for noise in (title, company):
        if noise:
            text = text.replace(noise, " ")
    text = re.sub(r"\s+", " ", text).strip(" -|·,")
    return text[:limit]


def _stack_from(title, *texts, limit=5):
    """tech_stack from the title PLUS body text, not the title alone.

    RSS/API parsers derived the stack from the title only, so a generic
    title ("Software Engineer") carried zero skill signal even when the
    feed summary listed the real stack.
    """
    return top_techs(" ".join([title] + [t for t in texts if t]), limit=limit)


# TECH_FILTER intentionally also matches ROLE words (developer, engineer,
# software, web, backend, full-stack) because the same regex decides whether a
# posting is a dev job at all. Those are not stack entries: with a 5-item cap
# they crowd out the real technologies. Verified 2026-10-03 against live
# Remotive/WeWorkRemotely copy, where a Golang+Python+Kubernetes posting
# produced "back-end, Engineer, Developer, developer, Back-end" — not one
# actual technology. Role is classified elsewhere (DEV_TITLE_FILTER / the
# frontend's _deriveRole), so tech_stack keeps only technologies.
ROLE_WORDS = {
    "backend", "back-end", "back end", "frontend", "front-end", "front end",
    "fullstack", "full-stack", "full stack", "developer", "engineer",
    "software", "web",
}


def top_techs(text, limit=5):
    """Extract up to N unique technology keywords from text.

    Case-insensitively deduplicated (a description saying "Engineer" three
    times used to burn three of the five slots) and role words are skipped so
    the cap is spent on real stack terms. Returns "" when a posting mentions no
    technology — an honest empty cell beats a cell full of job-title nouns.
    """
    found = re.findall(TECH_FILTER, text or "")
    seen, out = set(), []
    for w in (t.lower() for t in found):
        if w in seen or w in ROLE_WORDS:
            continue
        seen.add(w)
        out.append(w)
        if len(out) == limit:
            break
    return ", ".join(out)


def clean_text(element):
    """Clean text from HTML element or string.

    Uses a space separator so adjacent HTML elements don't concatenate
    (e.g. "DisclosedBangaloreRequired" -> "Disclosed Bangalore Required").
    """
    if element is None:
        return ""
    if hasattr(element, "get_text"):
        return element.get_text(" ", strip=True)
    return str(element).strip()


def days_ago(date_str):
    """Age of a posting in days, or None when missing/unparseable.

    B8 (AUDIT 2026-10-18): this was hard-coded to 0 "to bypass filtering
    for now", which made date filtering non-functional while looking real.
    It now parses what normalize_date produces. The filter itself is
    deliberate config (PO decision #4): SCRAPER_MAX_AGE_DAYS > 0 enables
    the age gate in scrape_all; the default 0 keeps the no-filter behavior.
    """
    if not date_str:
        return None
    try:
        posted = datetime.datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return max(0, (datetime.date.today() - posted).days)


# =============================================================================
# CONFIGURATION — ALL BOARDS KEPT WITH FIXED URLS
# =============================================================================

# These are tracker work items in addition to the configured board loop, not
# three additional job boards. Keep their names shared with the API's progress
# denominator so skipped/failed/empty optional passes are counted consistently.
JOBSPY_TRACKER = "JobSpy"
PLAYWRIGHT_TRACKER = "PlaywrightStealth"
CRAWL4AI_TRACKER = "Crawl4AI-JustRemote"
SYNTHETIC_TRACKER_BOARDS = (JOBSPY_TRACKER, PLAYWRIGHT_TRACKER, CRAWL4AI_TRACKER)

MASTER_BOARDS = {
    # --- API Boards ---
    "Remotive": {
        "url": "https://remotive.com/api/remote-jobs?category=software-dev",
        "type": "api"
    },
    "RemoteOKAPI": {
        "url": "https://remoteok.com/api",
        "type": "api"
    },
    "RemoteOK": {
        "url": "https://remoteok.com/api",
        "type": "api"
    },
    "Arbeitnow": {
        "url": "https://www.arbeitnow.com/api/job-board-api",
        "type": "api"
    },
    "Himalayas": {
        "url": "https://himalayas.app/jobs/api?limit=20",
        "type": "api"
    },
    "Jobicy": {
        "url": "https://jobicy.com/api/v2/remote-jobs?count=50&tag=developer",
        "type": "api"
    },
    "TheMuse": {
        # §6 fix (2026-10-21): the old slice (category=Computer and IT +
        # category=Software Engineer) landed on IT-support pages — 20/20
        # correctly rejected, board yielded 0 every run. "Software
        # Engineering" is the real dev category and level values must be the
        # full names (verified live: both filters honored, 93538 -> 56665).
        # The category carries employer-mislabeled noise (a veterinarian is
        # tagged "Software Engineering"); the pipeline's dev/rejection
        # filters are the real gate, same as every other board. Yield after
        # the _accept_job fix: ~4-5 dev jobs per page of 20.
        "url": "https://www.themuse.com/api/public/jobs?category=Software%20Engineering&level=Mid%20Level&level=Entry%20Level&page=1",
        "type": "api"
    },
    "Adzuna": {
        "url": "https://api.adzuna.com/v1/api/jobs/gb/search/1",
        "type": "api"
    },
    "WorkingNomads": {
        "url": "https://www.workingnomads.co/api/exposed_jobs",
        "type": "api"
    },
    # --- RSS Boards ---
    "WeWorkRemotely": {
        "url": "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        "type": "rss"
    },
    "RemoteTech": {
        "url": "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
        "type": "rss"
    },
    # --- HTML Boards ---
    "Jobspresso": {
        "url": "https://jobspresso.co/",
        "type": "html"
    },
    "EU Remote Jobs": {
        "url": "https://euremotejobs.com/",
        "type": "html"
    },
    "Arc": {
        "url": "https://arc.dev/remote-jobs?jobRoles=engineering",
        "type": "html"
    },
    "Lemon": {
        "url": "https://lemon.io/for-developers/full-stack-developer-jobs",
        "type": "html"
    },
    "FlexJobs": {
        "url": "https://www.flexjobs.com/search?remote=yes&experience=entry,mid",
        "type": "html"
    },
    "JustRemote": {
        "url": "https://justremote.co/remote-developer-jobs?exp=junior,mid",
        "type": "html"
    },
    "NoDesk": {
        "url": "https://nodesk.co/remote-jobs/",
        "type": "html"
    },
    "YCombinator": {
        "url": "https://www.workatastartup.com/jobs?remote=true&role=engineering",
        "type": "html"
    },
    "Wellfound": {
        "url": "https://wellfound.com/role/r/remote/full-stack-developer",
        "type": "html"
    },
    "JustJoinIt": {
        "url": "https://justjoin.it/job-offers/remote",
        "type": "html"
    },
    "Dice": {
        "url": "https://www.dice.com/jobs?q=developer&countryCode=US&radius=30&radiusUnit=mi&page=1&pageSize=20&filters.remote=true",
        "type": "html"
    },
    "NoFluffJobs": {
        "url": "https://nofluffjobs.com/pl/remote",
        "type": "html"
    },
    "RemoteRocketship": {
        "url": "https://www.remoterocketship.com/",
        "type": "html"
    },
    "GulfTalent": {
        "url": "https://www.gulftalent.com/uae/jobs/search?q=developer",
        "type": "html"
    },
    "TrueUp": {
        "url": "https://www.trueup.io/jobs",
        "type": "html"
    },
    # Naukri dropped (§6, 2026-10-21): bot wall (35KB shell to non-browser
    # clients) and India-focused — outside ALLOWED_COUNTRY_TERMS, so its
    # jobs were country-filtered away anyway. Same trade as TimesJobs.
    # (FounditIN, which duplicated this exact URL, is dropped in
    # ADDITIONAL_BOARDS below for the same reason.)
    "CWJobs": {
        "url": "https://www.cwjobs.co.uk/jobs/developer/remote",
        "type": "html"
    },
    # TimesJobs dropped (AUDIT 2026-10-18 §6): its TLS chain does not
    # validate and the board is out of region. The fail-closed TLS policy is
    # correct, so the board burned 3 retries + backoff every run and could
    # never produce a job. Restore only with a fixed certificate chain.
    # WorkInStartups dropped (§6, 2026-10-21): 405 on GET for every
    # non-browser client (verified via the scraper AND an independent
    # fetch), despite already being in BOT_PROTECTED_BOARDS with rotated
    # headers and longer delays. A Playwright path would need live selector
    # development. Restore only with a working endpoint.
    "BuiltIn": {
        "url": "https://builtin.com/jobs/remote",
        "type": "html"
    },
    "Shine": {
        "url": "https://www.shine.com/job-search/remote-developer-jobs",
        "type": "html"
    },
    "RemoteJobsCom": {
        "url": "https://remotejobs.com/jobs",
        "type": "html"
    },
    "LandingJobs": {
        "url": "https://landing.jobs/jobs?work_model=remote",
        "type": "html"
    },
    "WeAreDevelopers": {
        "url": "https://www.wearedevelopers.com/jobs",
        "type": "html"
    },
    "DailyRemote": {
        "url": "https://dailyremote.com/remote-developer-jobs",
        "type": "html"
    },
    "AuthenticJobs": {
        "url": "https://authenticjobs.com/?category=Developer",
        "type": "html"
    },
}

ADDITIONAL_BOARDS = {
    # —— Dead boards redirected to working alternatives in same niche ——
    "Remote4me": {"url": "https://remotive.com/api/remote-jobs?category=software-dev&limit=50", "type": "api"},
    "Remojobs-Frontend": {"url": "https://remotive.com/api/remote-jobs?search=frontend&limit=20", "type": "api"},
    "Remojobs-Backend": {"url": "https://remotive.com/api/remote-jobs?search=backend&limit=20", "type": "api"},
    "Remojobs-Fullstack": {"url": "https://remotive.com/api/remote-jobs?search=fullstack&limit=20", "type": "api"},
    "FindBacon": {"url": "https://nodesk.co/remote-jobs/design/", "type": "html"},
    "Remotees": {"url": "https://remote.co/remote-jobs/developer/", "type": "html"},
    "GoRemote": {"url": "https://www.workingnomads.co/jobs?tag=developer", "type": "html"},
    "RemoteFrontendJobs": {"url": "https://reactjobs.io/jobs/front-end/remote", "type": "html"},
    # Naukri dropped (§6, 2026-10-21): bot wall (35KB shell to non-browser
    # clients) and India-focused — outside ALLOWED_COUNTRY_TERMS, so its
    # jobs were country-filtered away anyway. Same trade as TimesJobs.
    # FounditIN dropped with it: it targets the SAME naukri.com endpoint
    # (it was previously skipped per run as Naukri's URL duplicate), so
    # keeping it would just re-point the bot wall at a new label.
    "NaukriGulf": {"url": "https://www.naukrigulf.com/remote-jobs", "type": "html"},
}
MASTER_BOARDS.update(ADDITIONAL_BOARDS)


# =============================================================================
# FILTERS
# =============================================================================

TECH_FILTER = r"(?i)(node|django|react|mysql|express|backend|back[- ]?end|frontend|front[- ]?end|full[- ]?stack|javascript|python|php|java|angular|vue|typescript|mongodb|postgresql|sql|html|css|api|rest|graphql|docker|aws|git|web|software|developer|engineer)"

EXP_FILTER = re.compile(r"\b(junior|entry.*level|mid.*level|1-3\s?yr|early.*career|0-2\s?yr|developer|engineer|programmer|intern|graduate|associate|trainee|jr)\b", re.I)

EXCLUDE_FILTER = re.compile(r"\b(senior.*(?:engineer|developer|architect)|lead.*(?:engineer|developer)|principal.*(?:engineer|developer|architect)|engineering.*manager|head.*of.*engineering|staff.*engineer|director.*engineering)\b", re.I)

DEV_TITLE_FILTER = re.compile(r"""(?ix)
    (
        developer | engineer | programmer | backend | back[-\s]?end |
        frontend | front[-\s]?end | fullstack | full[-\s]?stack |
        software | node\.?js | django | react |
        python | typescript | javascript | api\ developer | web\ developer |
        mobile\ developer
    )
""", re.I)

NON_DEV_FILTER = re.compile(r"""(?ix)
    (
        service\ desk | help\ desk | technical\ support | it\ support |
        desktop\ support | customer\ support |
        network\ engineer | network\ administrator |
        systems\ engineer(?!.*software) | system\ engineer(?!.*software) |
        platform\ engineer(?!.*software) | production\ engineer(?!.*software) |
        cybersecurity | infosec | penetration\ tester |
        security\ engineer(?!.*software|application) |
        data\ scientist | data\ analyst | data\ engineer(?!.*software) |
        ml\ engineer | machine\ learning | deep\ learning |
        ai\ engineer | ai\ researcher | nlp\ engineer | computer\ vision |
        data\ science | ai\ ml |
        qa\ engineer | qa\ tester | test\ engineer | automation\ tester |
        manual\ tester | quality\ assurance | qa\ automation | test\ automation |
        salesforce | sap | netsuite | dynamics\s*365 | d365 |
        servicenow | workday | sharepoint | mulesoft |
        etl\ engineer | mainframe | cobol | as400 | rpg\ developer |
        manufacturing | fabrication | welding | aeronautical |
        aerospace\ engineer | civil\ engineer | mechanical\ engineer |
        electrical\ engineer(?!.*software) | comint | cesm | cecm |
        marketing | sales | designer | copywriter | accountant | finance |
        recruiter | human\ resources | customer\ success |
        content\ writer | seo | social\ media | product\ manager |
        project\ manager | business\ analyst | operations\ manager |
        office\ manager | graphic\ design | ui\ designer | ux\ designer |
        illustrator | virtual\ assistant | community\ manager |
        account\ executive | business\ development |
        scrum\ master | product\ owner | technical\ writer | documentation |
        tutor | instructor | teacher | lecturer |
        game\ developer | game\ designer | unity\ developer | unreal\ engine |
        embedded | firmware | hardware\ engineer | chip\ design | vlsi |
        blockchain | solidity | smart\ contract |
        devops | sre | site\ reliability | cloud\ architect |
        volunteer | internship(?!.*developer)
    )
""", re.I)

SENIORITY_FILTER = re.compile(r"""(?ix)
    \b(
        senior | sr\.? | lead | principal | staff | architect |
        director | manager | vp | head\ of | cto | ceo
        # German architect / lead equivalents
        architekt | leiter | gesch\u00e4ftsf\u00fchrer | projektleiter |
        teamleiter | abteilungsleiter | oberarchitekt | hauptarchitekt
    )\b
""")


# =============================================================================
# LOCATION / COUNTRY FILTER — COMPREHENSIVE
# =============================================================================

ALLOWED_COUNTRY_TERMS = [
    "worldwide", "global", "anywhere", "anywhere in the world",
    "remote", "fully remote", "remote first", "distributed team",
    "distributed", "location independent", "digital nomad",
    "eu timezone", "europe", "eu", "european union", "emea", "emea remote",
    "apac", "asia pacific", "latam", "latin america",
    "north america", "na remote", "us timezone", "est", "pst", "cst", "mst",
    "cet", "cest", "eet", "gmt", "utc",
    "no timezone", "any timezone", "timezone flexible", "flexible timezone",
    "work from anywhere", "work from home", "wfh",
    "uk", "united kingdom", "london", "england", "scotland", "wales", "britain", 
    "ireland", "ireland republic", "dublin", "northern ireland",
    "germany", "deutschland", "berlin", "munich", "hamburg", "cologne",
    "netherlands", "nederland", "amsterdam", "rotterdam", "the hague",
    "sweden", "sverige", "stockholm", "gothenburg",
    "denmark", "danmark", "copenhagen",
    "norway", "norge", "oslo",
    "finland", "suomi", "helsinki",
    "poland", "polska", "warsaw", "krakow", "wroclaw", "poznan", "gdansk",
    "portugal", "lisbon", "porto",
    "estonia", "eesti", "tallinn",
    "spain", "espana", "barcelona", "madrid", "valencia", "seville",
    "france", "frankreich", "paris", "lyon", "marseille",
    "belgium", "belgie", "brussels", "antwerp",
    "italy", "italia", "milan", "rome", "turin", "bologna",
    "czech republic", "czechia", "prague", "brno",
    "romania", "românia", "bucharest", "cluj", "timisoara",
    "lithuania", "lietuva", "vilnius",
    "latvia", "latvija", "riga",
    "slovenia", "ljubljana",
    "croatia", "zagreb",
    "serbia", "belgrade",
    "hungary", "budapest",
    "slovakia", "bratislava",
    "bulgaria", "sofia",
    "greece", "athens",
    "switzerland", "swiss", "schweiz", "zurich", "geneva", "basel", "bern",
    "austria", "österreich", "vienna", "graz", "linz",
    "luxembourg",
    "india", "indian", "bangalore", "bengaluru", "mumbai", "delhi",
    "hyderabad", "chennai", "pune", "kolkata", "gurgaon", "noida",
    "ahmedabad", "jaipur",
    "australia", "sydney", "melbourne", "brisbane", "perth", "adelaide",
    "new zealand", "nz", "auckland", "wellington", "christchurch",
    "singapore",
    "america", "american",
    "new york", "nyc", "san francisco", "bay area", "silicon valley",
    "los angeles", "chicago", "seattle", "austin", "boston",
    "denver", "atlanta", "miami", "dallas", "houston", "phoenix",
    "philadelphia", "portland", "san diego", "washington dc",
    "canada", "toronto", "vancouver", "montreal", "ottawa", "calgary",
    "mexico", "mexico city", "guadalajara",
    "brazil", "brasil", "sao paulo", "rio de janeiro",
    "argentina", "buenos aires",
    "chile", "santiago",
    "colombia", "bogota", "medellin",
    "uae", "dubai", "united arab emirates", "abu dhabi",
    "saudi arabia", "riyadh",
    "qatar", "doha",
    "kuwait",
    "bahrain",
    "oman",
    "south africa", "cape town", "johannesburg",
    "turkey", "türkiye", "istanbul", "ankara", "izmir",
]

ALL_COUNTRY_NAMES = {
    "india", "indian", "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "chennai", "pune", "kolkata",
    "gurgaon", "noida", "ahmedabad", "jaipur",
    "pakistan", "karachi", "lahore", "islamabad",
    "bangladesh", "dhaka",
    "philippines", "manila", "cebu",
    "china", "chinese", "beijing", "shanghai", "shenzhen", "guangzhou",
    "russia", "russian", "moscow", "st. petersburg", "saint petersburg",
    "ukraine", "ukrainian", "kyiv", "kiev", "kharkiv", "lviv", "odesa",
    "belarus", "minsk",
    "nigeria", "lagos", "abuja",
    "kenya", "nairobi",
    "egypt", "cairo",
    "morocco", "casablanca", "rabat",
    "vietnam", "vietnamese", "hanoi", "ho chi minh",
    "indonesia", "jakarta", "bali",
    "thailand", "bangkok",
    "malaysia", "kuala lumpur",
    "sri lanka", "colombo",
    "nepal", "kathmandu",
    "usa", "us", "united states", "america", "american", 
    "new york", "san francisco", "los angeles", "chicago", "seattle", "austin", "boston", "denver",
    "atlanta", "miami", "dallas", "houston", "phoenix", "philadelphia",
    "silicon valley", "bay area", "sf", "nyc", "la",
    "san diego", "portland", "washington dc",
    "uk", "united kingdom", "london", "england", "scotland", "wales", "britain", 
    "northern ireland", "ireland", "ireland republic", "dublin", "galway", "cork", "limerick", "belfast",
    "edinburgh", "glasgow", "manchester", "birmingham", "leeds", "liverpool", "bristol",
    "germany", "deutschland", "berlin", "munich", "hamburg", "cologne", "frankfurt", "stuttgart", "dusseldorf",
    "netherlands", "nederland", "amsterdam", "rotterdam", "the hague", "utrecht", "eindhoven",
    "france", "frankreich", "paris", "lyon", "marseille", "toulouse", "nice", "nantes", "strasbourg",
    "belgium", "belgie", "brussels", "antwerp", "ghent", "bruges",
    "austria", "österreich", "vienna", "graz", "linz", "salzburg", "innsbruck",
    "switzerland", "swiss", "schweiz", "zurich", "geneva", "basel", "bern", "lausanne",
    "luxembourg",
    "sweden", "sverige", "stockholm", "gothenburg", "malmo", "uppsala",
    "denmark", "danmark", "copenhagen", "aarhus", "odense",
    "norway", "norge", "oslo", "bergen", "trondheim", "stavanger",
    "finland", "suomi", "helsinki", "espoo", "tampere", "vantaa", "turku",
    "iceland", "reykjavik",
    "poland", "polska", "warsaw", "krakow", "wroclaw", "poznan", "gdansk", "lodz", "katowice",
    "czech republic", "czechia", "prague", "brno", "ostrava", "plzen",
    "hungary", "budapest", "debrecen", "szeged",
    "slovakia", "bratislava", "kosice",
    "slovenia", "ljubljana", "maribor",
    "croatia", "zagreb", "split", "rijeka",
    "estonia", "eesti", "tallinn", "tartu",
    "latvia", "latvija", "riga",
    "lithuania", "lietuva", "vilnius", "kaunas",
    "romania", "românia", "bucharest", "cluj", "timisoara", "iasi", "brasov",
    "bulgaria", "sofia", "plovdiv", "varna",
    "serbia", "belgrade", "novi sad", "nis",
    "bosnia", "sarajevo", "banja luka",
    "north macedonia", "skopje",
    "albania", "tirana",
    "montenegro", "podgorica",
    "moldova", "chisinau",
    "greece", "athens", "thessaloniki", "patras",
    "spain", "espana", "barcelona", "madrid", "valencia", "seville", "malaga", "bilbao",
    "portugal", "lisbon", "porto", "braga", "coimbra", "faro",
    "italy", "italia", "milan", "rome", "turin", "bologna", "florence", "naples", "genoa", "venice",
    "malta", "valletta",
    "cyprus", "nicosia", "limassol",
    "turkey", "türkiye", "istanbul", "ankara", "izmir", "antalya", "bursa",
    "australia", "sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra",
    "new zealand", "nz", "auckland", "wellington", "christchurch", "hamilton",
    "singapore",
    "japan", "tokyo", "osaka", "yokohama", "nagoya", "sapporo", "fukuoka",
    "south korea", "korea", "seoul", "busan", "incheon",
    "taiwan", "taipei", "kaohsiung",
    "hong kong",
    "canada", "toronto", "vancouver", "montreal", "ottawa", "calgary", "edmonton", "quebec",
    "mexico", "mexico city", "guadalajara", "monterrey", "tijuana",
    "brazil", "brasil", "sao paulo", "rio de janeiro", "brasilia", "salvador", "fortaleza", "belo horizonte",
    "argentina", "buenos aires", "cordoba", "rosario",
    "chile", "santiago", "valparaiso",
    "colombia", "bogota", "medellin", "cali", "cartagena",
    "peru", "lima",
    "uruguay", "montevideo",
    "costa rica", "san jose",
    "uae", "dubai", "abu dhabi", "sharjah", "ajman",
    "united arab emirates",
    "saudi arabia", "riyadh", "jeddah", "mecca", "medina",
    "qatar", "doha",
    "kuwait", "kuwait city",
    "bahrain", "manama",
    "oman", "muscat",
    "israel", "tel aviv", "jerusalem", "haifa",
    "jordan", "amman",
    "lebanon", "beirut",
    "south africa", "cape town", "johannesburg", "durban", "pretoria", "port elizabeth",
    "egypt", "cairo", "alexandria",
    "morocco", "casablanca", "rabat", "marrakesh", "fes", "tangier",
    "tunisia", "tunis",
    "algeria", "algiers",
    "ghana", "accra",
    "ethiopia", "addis ababa",
    "tanzania", "dar es salaam",
    "uganda", "kampala",
    "zimbabwe", "harare",
    "afghanistan", "kabul",
    "iran", "tehran", "isfahan", "mashhad",
    "iraq", "baghdad",
    "syria", "damascus",
    "yemen", "sanaa",
    "uzbekistan", "tashkent",
    "kazakhstan", "almaty", "astana",
    "azerbaijan", "baku",
    "georgia", "tbilisi",
    "armenia", "yerevan",
    "indonesia", "jakarta", "surabaya", "bandung", "bali", "medan",
    "malaysia", "kuala lumpur", "george town", "johor bahru",
    "thailand", "bangkok", "chiang mai", "phuket",
    "vietnam", "hanoi", "ho chi minh city", "saigon", "da nang",
    "philippines", "manila", "cebu", "davao",
    "myanmar", "yangon",
    "cambodia", "phnom penh",
    "laos", "vientiane",
}

LOCATION_POSITIVE_SIGNALS = {
    "worldwide", "global", "anywhere", "anywhere in the world",
    "remote", "fully remote", "100% remote", "remote first", "distributed team",
    "distributed", "location independent", "digital nomad",
    "eu timezone", "europe", "eu", "european union", "emea", "emea remote",
    "apac", "asia pacific", "latam", "latin america",
    "north america", "na remote", "us timezone", "est", "pst", "cst", "mst",
    "cet", "cest", "eet", "gmt", "utc",
    "no timezone", "any timezone", "timezone flexible", "flexible timezone",
    "work from anywhere", "work from home", "wfh",
}


def _extract_countries_from_text(text: str) -> set:
    """Extract all country/city mentions from text using comprehensive dictionary."""
    if not text:
        return set()
    text_lower = text.lower()
    found = set()
    for country in ALL_COUNTRY_NAMES:
        pattern = r'(?<![a-z])' + re.escape(country) + r'(?![a-z])'
        if re.search(pattern, text_lower):
            found.add(country)
    return found


def is_allowed_location(job: dict) -> bool:
    """
    Location filter with proper blocking logic.
    """
    text = " ".join([
        str(job.get('timezone') or ''),
        str(job.get('summary') or ''),
        str(job.get('job_title') or ''),
        str(job.get('company') or '')
    ])
    text_lower = text.lower()

    detected_countries = _extract_countries_from_text(text)

    if not detected_countries:
        return True

    allowed_detected = {c for c in detected_countries if c in ALLOWED_COUNTRY_TERMS}

    if detected_countries and not allowed_detected:
        return False

    return True


def extract_location_tags(job):
    """Extract location tags from job text for logging/sorting.

    Word-boundary matching so short terms (e.g. "la", "uk") do not match
    inside unrelated words ("lala", "lucky").
    """
    text = f"{job.get('timezone','')} {job.get('summary','')} {job.get('job_title','')}".lower()
    found = []
    for term in ALLOWED_COUNTRY_TERMS:
        pattern = r'\b' + re.escape(term.lower()) + r'\b'
        if re.search(pattern, text):
            found.append(term)
    seen = set()
    unique = []
    for item in found:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def is_valid_dev_job(job):
    """Return True only for non-senior software/developer roles."""
    title = (job.get("job_title") or "").strip().lower()
    tech_stack = (job.get("tech_stack") or "").strip().lower()

    if not title:
        return False
    if not DEV_TITLE_FILTER.search(title):
        return False
    if NON_DEV_FILTER.search(title):
        return False
    if SENIORITY_FILTER.search(title):
        return False
    if tech_stack and NON_DEV_FILTER.search(tech_stack):
        return False

    return True


# =============================================================================
# ENHANCED HEADERS FOR BOT PROTECTION BYPASS
# =============================================================================

HEADERS_POOL = [
    {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'none',
        'Cache-Control': 'max-age=0',
    },
    {
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-GB,en;q=0.9',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Sec-Fetch-Dest': 'document',
        'Sec-Fetch-Mode': 'navigate',
        'Sec-Fetch-Site': 'cross-site',
    },
    {
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.7',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
    },
    {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/121.0',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
    },
]

HEADERS = HEADERS_POOL[0]

# Persistent session for cookie handling (helps bypass Cloudflare)
_SESSION = requests.Session()
_SESSION.headers.update(HEADERS)


# =============================================================================
# ENHANCED RETRY LOGIC WITH SSL FALLBACK + BOT PROTECTION BYPASS
# =============================================================================

# Boards that need special handling
BOT_PROTECTED_BOARDS = {"FlexJobs", "EU Remote Jobs", "TrueUp", "RemoteRocketship", "GulfTalent", "WorkInStartups", "Dice", "Naukri", "CWJobs", "Shine", "NoFluffJobs", "LandingJobs", "WeAreDevelopers", "DailyRemote", "BuiltIn", "RemoteJobsCom", "JustJoinIt"}
# SSL_ISSUE_BOARDS was removed. It listed boards whose TLS certificate did not
# validate, and fetch_with_retry used to turn verification OFF for them. That
# trades a broken board for a man-in-the-middle hole, and the two boards it
# covered (TimesJobs, NaukriGulf) are now scraped with verification on like
# every other board: if their chain does not validate, they are skipped and the
# reason is logged. See fetch_with_retry's SSLError handler.
# Boards that render via JS — plain requests returns a shell page, so the main
# loop skips them and the PlaywrightStealth pass below handles them instead.
# Nothing is dropped: every board is still attempted, just through the right path.
# JustJoinIt included: verified 2026-09-21 — its listing data arrives via XHR to
# api.justjoin.it (bot-gated, 503 to requests) and RSC payloads carry no job data,
# so only a real browser render works.
# Arc removed 2026-09-21: /remote-jobs?jobRoles=engineering server-renders clean
# /remote-jobs/details/<slug> cards — requests path works, no browser needed.
# Lemon removed 2026-09-21: role pages server-render div.pt teaser cards —
# requests path works (no per-project URLs exist; apply_url = role page).
JS_RENDERED_BOARDS = {"YCombinator", "Wellfound", "NoDesk", "GulfTalent", "NoFluffJobs", "JustJoinIt"}


def fetch_with_retry(url, headers=None, timeout=30, max_retries=3, board_name="",
                     outcome_out=None):
    """
    Fetch URL with retry logic, random delays, and bot protection bypass.

    Certificate verification is always on and is not a parameter. There used to
    be a `verify_ssl` argument plus two ways for it to be turned off (a
    per-board allow-list, and an automatic downgrade on the first TLS error);
    see the SSLError handler below for why both are gone.

    `outcome_out` (optional dict) receives the last failure mode — "timeout",
    "ssl", "http_<code>", "connection_error", "error" — so callers can
    distinguish retry-exhaustion causes instead of reporting everything as
    empty. Success leaves any prior content untouched (callers pass a dict
    per fetch).
    """
    is_bot_protected = board_name in BOT_PROTECTED_BOARDS

    # Longer delays for bot-protected sites
    base_delay = random.uniform(3, 6) if is_bot_protected else random.uniform(1, 3)

    def _outcome(mode):
        if outcome_out is not None:
            outcome_out["last"] = mode

    for attempt in range(max_retries):
        try:
            time.sleep(base_delay + attempt * 2)

            # Rotate headers on each retry for bot-protected sites
            if is_bot_protected and attempt > 0:
                headers = HEADERS_POOL[attempt % len(HEADERS_POOL)]

            response = _SESSION.get(
                url,
                headers=headers or HEADERS,
                timeout=timeout,
                # No `verify=` argument on purpose: requests defaults to True,
                # and spelling it out would reintroduce a value that could be
                # set to False by a caller or by a future edit to this function.
                allow_redirects=True
            )

            # Handle Cloudflare/bot protection responses
            if response.status_code == 403 and is_bot_protected:
                print(f"  Bot protection detected (403) on attempt {attempt + 1}")
                if attempt < max_retries - 1:
                    time.sleep(random.uniform(5, 10))
                    continue

            # Handle 405 Method Not Allowed
            if response.status_code == 405:
                print(f"  405 Method Not Allowed - site may require POST or different headers")
                _outcome("http_405")
                return None

            response.raise_for_status()
            return response

        except requests.exceptions.SSLError as e:
            # Verification is not negotiable. This handler used to set
            # verify=False and retry, which meant an on-path attacker only had
            # to cause ONE TLS failure and could then serve arbitrary job
            # content over an unauthenticated connection. That content includes
            # apply_url, which the auto-applier hands to a real browser, and it
            # is also pasted into the LLM prompts that generate resumes and
            # cover letters. Observed firing live against jobspresso.co,
            # arc.dev, lemon.io, euremotejobs.com and workingnomads.co.
            #
            # Retries stay (transient TLS resets are real), but they retry with
            # verification ON. A board whose certificate does not validate is a
            # board we do not scrape.
            print(f"  TLS error on attempt {attempt + 1}: {e}")
            if attempt < max_retries - 1:
                time.sleep(random.uniform(2, 5))
                continue
            print(
                f"  !! Skipping {board_name or url}: its TLS certificate did not "
                f"validate after {max_retries} attempts. Verification is never "
                f"disabled. If this board's chain is genuinely incomplete, point "
                f"REQUESTS_CA_BUNDLE at a bundle containing the missing "
                f"intermediate (that still verifies) or drop the board."
            )
            _outcome("ssl")
            return None

        except requests.exceptions.Timeout:
            print(f"  Timeout on attempt {attempt + 1}")
            if attempt < max_retries - 1:
                time.sleep(random.uniform(2, 5))
                continue
            _outcome("timeout")
            return None

        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response else "unknown"
            print(f"  HTTP {status} on attempt {attempt + 1}")
            _outcome(f"http_{status}")
            if status in (404, 410):
                return None  # Permanent failure, don't retry
            if attempt < max_retries - 1:
                time.sleep(random.uniform(2, 5))
                continue
            return None

        except requests.exceptions.ConnectionError as e:
            print(f"  Connection error on attempt {attempt + 1}: {e}")
            if attempt < max_retries - 1:
                time.sleep(random.uniform(3, 7))
                continue
            _outcome("connection_error")
            return None

        except Exception as e:
            print(f"  Error on attempt {attempt + 1}: {e}")
            if attempt < max_retries - 1:
                time.sleep(random.uniform(1, 3))
                continue
            _outcome("error")
            return None

    return None


# =============================================================================
# OUTCOME -> BOARD STATUS (Phase 1 taxonomy)
# =============================================================================

def _fetch_outcome_status(last_outcome: str | None) -> str:
    """Map fetch_with_retry exhaustion to a Phase-1 board status.

    None outcome with an expiry means the fetch never produced a body:
    timeout is distinguished, 403/405 (bot walls) are blocked, and anything
    else is an honest fetch_failed — none of them is 'empty'.
    """
    if last_outcome == "timeout":
        return "timeout"
    if last_outcome in ("http_403", "http_405"):
        return "blocked"
    if last_outcome is None:
        return "fetch_failed"
    return "fetch_failed"


# =============================================================================
# API PARSERS
# =============================================================================

def parse_json_remotive(board, data, debug=False):
    results = []
    total_jobs = len(data.get("jobs", []))
    filtered_out = {"exclude": 0, "exp": 0, "tech": 0}

    for j in data.get("jobs", []):
        title = j.get("title", "")
        description = j.get("description", "")
        combined_text = f"{title} {description}"

        if debug:
            print(f"  Checking: {title}")

        if EXCLUDE_FILTER.search(title):
            filtered_out["exclude"] += 1
            if debug: print(f"    Excluded (senior): {title}")
            continue

        if not re.search(TECH_FILTER, combined_text):
            filtered_out["tech"] += 1
            if debug: print(f"    No tech match: {title}")
            continue

        if not (EXP_FILTER.search(title) or EXP_FILTER.search(description) or 
                any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
            filtered_out["exp"] += 1
            if debug: print(f"    No experience match: {title}")
            continue

        if debug: print(f"    Accepted: {title}")

        results.append({
            "job_title": title,
            "company": j.get("company_name", ""),
            "salary": j.get("salary", ""),
            "tech_stack": top_techs(combined_text),  # dedupes + normalizes (RSS path parity)
            "timezone": j.get("candidate_required_location", "Worldwide"),
            "apply_url": j.get("url", ""),
            "summary": clean_html(description)[:200] + "..." if len(clean_html(description)) > 200 else clean_html(description),
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("publication_date")),
            "source": board
        })

    if debug:
        print(f"  Total jobs: {total_jobs}")
        print(f"  Filtered out - Exclude: {filtered_out['exclude']}, Experience: {filtered_out['exp']}, Tech: {filtered_out['tech']}")
        print(f"  Final results: {len(results)}")

    return results


def parse_json_remoteok(board, data, debug=False):
    """Parse RemoteOK API response"""
    results = []
    if not isinstance(data, list):
        print(f"  Unexpected data format for {board}")
        return results

    for j in data:
        if not isinstance(j, dict):
            continue
        title = j.get("position", "") or j.get("title", "") or ""
        if not title:
            continue
        description = j.get("description", "") or ""
        tags = j.get("tags", []) or []
        combined_text = f"{title} {description} {' '.join(tags) if isinstance(tags, list) else ''}"

        if EXCLUDE_FILTER.search(title):
            continue

        if not re.search(TECH_FILTER, combined_text):
            continue

        if not (EXP_FILTER.search(combined_text) or 
                any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
            continue

        results.append({
            "job_title": title,
            "company": j.get("company", "") or "",
            "salary": j.get("salary", "") or "",
            "tech_stack": top_techs(combined_text),  # dedupes + normalizes (RSS path parity)
            "timezone": j.get("location", "") or "Worldwide",
            "apply_url": j.get("url", "") or j.get("apply_url", "") or "",
            "summary": clean_html(description)[:200] + "..." if len(clean_html(description)) > 200 else clean_html(description),
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("date") or j.get("epoch"), board),
            "source": board
        })

    return results


def parse_json_arbeitnow(board, data, debug=False):
    results = []

    jobs = []
    if isinstance(data, dict):
        jobs = data.get("data", [])
    elif isinstance(data, list):
        jobs = data
    else:
        print(f"  Unexpected data format for {board}: {type(data)}")
        return results

    if not isinstance(jobs, list):
        print(f"  Jobs data is not a list for {board}")
        return results

    for j in jobs:
        if not isinstance(j, dict):
            continue

        title = j.get("title", "")
        description = j.get("description", "")
        tags = j.get("tags", [])
        combined_text = f"{title} {description} {' '.join(tags) if isinstance(tags, list) else ''}"

        if EXCLUDE_FILTER.search(title):
            continue

        if not re.search(TECH_FILTER, combined_text):
            continue

        if not (EXP_FILTER.search(combined_text) or 
                any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
            continue

        # API field is `company_name` (not `company`) — reading `company`
        # left every Arbeitnow job blank. `url` is the job page for most
        # postings but the company homepage for a minority (upstream
        # limitation — kept as-is, documented in PRODUCTION.md §7).
        results.append({
            "job_title": title,
            "company": j.get("company_name", "") or j.get("company", ""),
            "salary": j.get("salary", ""),
            "tech_stack": top_techs(combined_text),  # dedupes + normalizes (RSS path parity)
            "timezone": j.get("location", "Worldwide"),
            "apply_url": j.get("url", ""),
            "summary": clean_html(description)[:200] + "..." if len(clean_html(description)) > 200 else clean_html(description),
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("created_at")),
            "source": board
        })

    return results


def _accept_job(title, description=""):
    # §6 fix (2026-10-21): the full description used to be passed as
    # `tech_stack`, so NON_DEV_FILTER matched single tool/role words
    # ANYWHERE in the body — "Software Engineer, Hardware Test & Automation"
    # died because its own description says "hardware", and The Muse
    # yielded 0 of 20 real results. The title gate is unchanged; the body
    # now feeds only the role-word check. Body-based rejection still
    # happens downstream via cv_matcher's curated multi-word
    # BODY_REJECTION_PATTERNS, which was designed for body text.
    if not is_valid_dev_job({"job_title": title}):
        return False
    combined_text = f"{title} {description}"
    return bool(
        EXP_FILTER.search(combined_text)
        or any(word in title.lower() for word in ["developer", "engineer", "programmer"])
    )


def parse_json_himalayas(board, data, debug=False):
    results = []
    jobs = data.get("jobs", []) if isinstance(data, dict) else []

    for j in jobs:
        title = j.get("title", "") or ""
        description = j.get("description", "") or j.get("excerpt", "") or ""
        categories = j.get("categories", []) or []
        cat_text = " ".join(categories) if isinstance(categories, list) else ""

        if not _accept_job(title, f"{description} {cat_text}"):
            continue

        # Location restrictions
        locations = j.get("locationRestrictions", []) or []
        loc_text = ", ".join([l.get("name", "") for l in locations if isinstance(l, dict)]) if locations else "Remote"

        # Salary
        min_sal = j.get("minSalary")
        max_sal = j.get("maxSalary")
        salary = ""
        if min_sal and max_sal:
            salary = f"{min_sal} - {max_sal} {j.get('currency', 'USD')}"

        results.append({
            "job_title": title,
            "company": j.get("companyName", "") or "",
            "salary": salary,
            "tech_stack": ", ".join(categories[:5]) if categories else top_techs(f"{title} {description}"),
            "timezone": loc_text,
            "apply_url": j.get("applicationLink", "") or "",
            "summary": clean_html(description)[:300],
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("pubDate"), board),
            "source": board
        })

    if debug:
        print(f"  Himalayas API results: {len(results)}")
    return results


def parse_json_jobicy(board, data, debug=False):
    results = []
    jobs = data.get("jobs", []) if isinstance(data, dict) else []

    for j in jobs:
        title = j.get("jobTitle", "") or j.get("title", "") or ""
        description = j.get("jobDescription", "") or j.get("jobExcerpt", "") or ""
        industries = j.get("jobIndustry", []) or []
        if isinstance(industries, str):
            industries = [industries]
        if not _accept_job(title, f"{description} {' '.join(industries)}"):
            continue

        salary_min = j.get("annualSalaryMin", "") or ""
        salary_max = j.get("annualSalaryMax", "") or ""
        salary = f"{salary_min} - {salary_max}".strip(" -")
        results.append({
            "job_title": title,
            "company": j.get("companyName", "") or "",
            "salary": salary,
            "tech_stack": ", ".join(industries[:5]) or top_techs(f"{title} {description}"),
            "timezone": j.get("jobGeo", "") or "Remote",
            "apply_url": j.get("url", "") or "",
            "summary": clean_html(description)[:300],
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("pubDate"), board),
            "source": board
        })

    if debug:
        print(f"  Jobicy API results: {len(results)}")
    return results


def parse_json_themuse(board, data, debug=False):
    results = []
    jobs = data.get("results", []) if isinstance(data, dict) else []

    for j in jobs:
        title = j.get("name", "") or ""
        contents = j.get("contents", "") or ""
        categories = [c.get("name", "") for c in j.get("categories", []) if isinstance(c, dict)]
        if not _accept_job(title, f"{contents} {' '.join(categories)}"):
            continue

        company = j.get("company", {})
        locations = [loc.get("name", "") for loc in j.get("locations", []) if isinstance(loc, dict)]
        results.append({
            "job_title": title,
            "company": company.get("name", "") if isinstance(company, dict) else "",
            "salary": "",
            "tech_stack": ", ".join(categories[:5]) or top_techs(f"{title} {contents}"),
            "timezone": ", ".join(locations) or "Remote",
            "apply_url": j.get("refs", {}).get("landing_page", "") if isinstance(j.get("refs"), dict) else "",
            "summary": clean_html(contents)[:300],
            "description": _full_description(contents),
            "posted_date_iso": normalize_date(j.get("publication_date"), board),
            "source": board
        })

    if debug:
        print(f"  The Muse API results: {len(results)}")
    return results


def parse_json_adzuna(board, data, debug=False):
    results = []
    jobs = data.get("results", []) if isinstance(data, dict) else []

    for j in jobs:
        title = j.get("title", "") or ""
        description = j.get("description", "") or ""
        if not _accept_job(title, description):
            continue

        salary_min = j.get("salary_min", "") or ""
        salary_max = j.get("salary_max", "") or ""
        salary = f"{salary_min} - {salary_max}".strip(" -")
        company = j.get("company", {})
        results.append({
            "job_title": title,
            "company": company.get("display_name", "") if isinstance(company, dict) else "",
            "salary": salary,
            "tech_stack": top_techs(f"{title} {description}"),
            "timezone": j.get("location", {}).get("display_name", "Remote") if isinstance(j.get("location"), dict) else "Remote",
            "apply_url": j.get("redirect_url", "") or "",
            "summary": clean_html(description)[:300],
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("created"), board),
            "source": board
        })

    if debug:
        print(f"  Adzuna API results: {len(results)}")
    return results


def parse_json_workingnomads(board, data, debug=False):
    results = []
    if not isinstance(data, list):
        print(f"  Unexpected data format for {board}, expected a list.")
        return results

    for j in data:
        # WorkingNomads API may return title in different fields depending on
        # the API version. Try multiple field names to avoid empty titles.
        title = (j.get("position") or j.get("job_title") or j.get("title") or
                 j.get("position_title") or j.get("name") or j.get("role") or
                 j.get("jobTitle") or j.get("jobTitleRaw") or j.get("headline") or "")
        description = j.get("description", "") or ""
        tags = j.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        combined_text = f"{title} {description} {' '.join(tags)}"

        if EXCLUDE_FILTER.search(title):
            if debug: print(f"    - Filtering out (Senior/Lead): '{title}'")
            continue
        if not re.search(TECH_FILTER, combined_text):
            if debug: print(f"    - Filtering out (No Tech Match): '{title}'")
            continue

        results.append({
            "job_title": title,
            "company": j.get("company_name", "") or "",
            "salary": "",
            "tech_stack": ", ".join(tags[:5]) or top_techs(combined_text),
            "timezone": "Remote",
            "apply_url": j.get("url", "") or "",
            "summary": clean_html(description)[:200] + "..." if len(clean_html(description)) > 200 else clean_html(description),
            "description": _full_description(description),
            "posted_date_iso": normalize_date(j.get("pub_date"), board),
            "source": board
        })
    return results


# =============================================================================
# HTML PARSERS
# =============================================================================

def parse_html_ycombinator(html, base_url=None, board_name="YCombinator"):
    """Parse YC Work at a Startup job board."""
    soup = BeautifulSoup(html, "html.parser")
    results = []

    selectors = [
        'div[class*="JobCard"]',
        'div[class*="job-card"]',
        'div[class*="JobListing"]',
        'div[class*="job-listing"]',
        '[class*="Job"]',
    ]

    job_elements = []
    for selector in selectors:
        job_elements = soup.select(selector)
        if job_elements:
            print(f"  Found {len(job_elements)} YC elements with selector: {selector}")
            break

    if not job_elements:
        scripts = soup.find_all("script", type="application/json")
        for script in scripts:
            try:
                data = json.loads(script.string)
                jobs_data = _extract_yc_jobs_from_json(data)
                if jobs_data:
                    return jobs_data
            except (json.JSONDecodeError, AttributeError):
                continue

    for element in job_elements[:50]:
        try:
            title_selectors = ['h3', 'h2', 'a[class*="title"]', '[class*="title"]', 'a[href*="/jobs/"]']
            title = ""
            link = ""

            for ts in title_selectors:
                title_elem = element.select_one(ts)
                if title_elem:
                    title = clean_text(title_elem)
                    if title_elem.name == 'a' and title_elem.get('href'):
                        link = title_elem['href']
                    break

            if not title or len(title) < 3:
                continue

            if EXCLUDE_FILTER.search(title):
                continue

            if not re.search(TECH_FILTER, title):
                continue

            if not (EXP_FILTER.search(title) or 
                    any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
                continue

            company = "Unknown"
            company_elem = element.select_one('[class*="company"], [class*="startup"]')
            if company_elem:
                company = clean_text(company_elem)

            location = "Remote"
            loc_elem = element.select_one('[class*="location"], [class*="remote"]')
            if loc_elem:
                location = clean_text(loc_elem)

            if link and not link.startswith('http'):
                link = "https://www.workatastartup.com" + link

            results.append({
                "job_title": title,
                "company": company,
                "salary": "",
                "tech_stack": ", ".join(re.findall(TECH_FILTER, title)[:5]),
                "timezone": location,
                "apply_url": link or "",
                "summary": "YC-backed startup via Work at a Startup",
                "posted_date_iso": normalize_date(None),
                "source": board_name
            })

        except Exception as e:
            continue

    print(f"  YCombinator: Extracted {len(results)} jobs")
    return results


def _extract_yc_jobs_from_json(data):
    """Fallback: extract jobs from YC's embedded JSON state."""
    results = []
    try:
        def traverse(obj):
            if isinstance(obj, dict):
                if obj.get("title") and obj.get("companyName"):
                    title = obj.get("title", "")
                    if not EXCLUDE_FILTER.search(title) and re.search(TECH_FILTER, title):
                        results.append({
                            "job_title": title,
                            "company": obj.get("companyName", "Unknown"),
                            "salary": obj.get("salary", "") or "",
                            "tech_stack": ", ".join(re.findall(TECH_FILTER, title)[:5]),
                            "timezone": obj.get("location", "Remote") or "Remote",
                            "apply_url": "https://www.workatastartup.com" + obj.get("slug", ""),
                            "summary": obj.get("description", "YC startup")[:200],
                            "posted_date_iso": normalize_date(obj.get("createdAt")),
                            "source": "YCombinator"
                        })
                for v in obj.values():
                    traverse(v)
            elif isinstance(obj, list):
                for item in obj:
                    traverse(item)

        traverse(data)
    except Exception:
        pass

    return results


def parse_html_weworkremotely(html):
    soup = BeautifulSoup(html, "html.parser")
    results = []

    job_elements = soup.select('section.jobs li')
    print(f"  Found {len(job_elements)} potential job elements with selector: section.jobs li")

    for element in job_elements:
        if not element.select_one('span.company'):
            continue

        try:
            title_elem = element.select_one('span.title')
            title = clean_text(title_elem)

            company_elem = element.select_one('span.company')
            company = clean_text(company_elem)

            link_elem = element.select_one('a[href^="/remote-jobs/"]')
            if not link_elem:
                continue

            link = "https://weworkremotely.com" + link_elem['href']

            if EXCLUDE_FILTER.search(title):
                print(f"    - Filtering out (Senior/Lead): '{title}'")
                continue

            if not re.search(TECH_FILTER, title):
                print(f"    - Filtering out (No Tech Match): '{title}'")
                continue

            print(f"    + Found Job: '{title}' at {company}")
            # C3: real card text instead of the "Full-Time listing" stub.
            summary = _card_description(element, title, company)
            results.append({
                "job_title": title,
                "company": company,
                "salary": clean_text(element.select_one('span.salary')),
                "tech_stack": _stack_from(title, summary),
                "timezone": clean_text(element.select_one('span.region')),
                "apply_url": link,
                "summary": summary,
                "posted_date_iso": datetime.date.today().isoformat(),
                "source": "WeWorkRemotely"
            })

        except Exception as e:
            print(f"    - Error parsing one element: {e}")
            continue

    return results


def parse_html_wellfound(html):
    soup = BeautifulSoup(html, "html.parser")
    results = []

    job_containers = soup.select('div[class*="styles_component__dBicB"]')
    print(f"  Found {len(job_containers)} job containers")

    for container in job_containers:
        try:
            title_elem = container.select_one('span[class*="styles_title__xpQDw"]')
            if not title_elem:
                continue

            title = clean_text(title_elem)
            if not title:
                continue

            if EXCLUDE_FILTER.search(title):
                continue

            if not re.search(TECH_FILTER, title):
                continue

            if not (EXP_FILTER.search(title) or 
                    any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
                continue

            link_elem = container.select_one('a[href*="/jobs/"]')
            link = ""
            if link_elem:
                link = link_elem.get('href', '')
                if link and not link.startswith('http'):
                    link = 'https://wellfound.com' + link

            location_elem = container.select_one('span[class*="styles_location__"]')
            location = clean_text(location_elem) if location_elem else "Remote"

            compensation_elem = container.select_one('span[class*="styles_compensation__"]')
            salary = clean_text(compensation_elem) if compensation_elem else ""

            company = ""
            company_selectors = [
                'span[class*="company"]',
                'div[class*="company"]',
                '.company-name'
            ]
            for selector in company_selectors:
                company_elem = container.select_one(selector)
                if company_elem:
                    company = clean_text(company_elem)
                    break

            # C3: real card text instead of the "Wellfound listing" stub.
            summary = _card_description(container, title, company or "Unknown")
            results.append({
                "job_title": title,
                "company": company or "Unknown",
                "salary": salary,
                "tech_stack": _stack_from(title, summary),
                "timezone": location,
                "apply_url": link,
                "summary": summary,
                "posted_date_iso": normalize_date(None),
                "source": "Wellfound"
            })

        except Exception as e:
            continue

    return results


def parse_html_nodesk(html):
    soup = BeautifulSoup(html, "html.parser")
    results = []

    selectors = [
        '.job-listing',
        '.remote-job',
        'article',
        '.job',
        '[class*="job"]'
    ]

    job_elements = []
    for selector in selectors:
        job_elements = soup.select(selector)
        if job_elements:
            print(f"  Found {len(job_elements)} NoDesk elements with selector: {selector}")
            break

    for element in job_elements[:30]:
        try:
            title_selectors = ['.title', 'h1', 'h2', 'h3', '.position', '.job-title', 'a[href]']
            title = ""
            link = ""

            for ts in title_selectors:
                title_elem = element.select_one(ts)
                if title_elem:
                    title = clean_text(title_elem)
                    if title and title_elem.name == 'a' and title_elem.get('href'):
                        link = title_elem['href']
                    if title:
                        break

            if not title or len(title) < 3:
                continue

            if EXCLUDE_FILTER.search(title):
                continue

            if not re.search(TECH_FILTER, title):
                continue

            if not (EXP_FILTER.search(title) or 
                    any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
                continue

            company_selectors = ['.company', '.employer', '.company-name']
            company = ""
            for cs in company_selectors:
                company_elem = element.select_one(cs)
                if company_elem:
                    company = clean_text(company_elem)
                    break

            if link and not link.startswith('http'):
                if link.startswith('/'):
                    link = "https://nodesk.co" + link
                else:
                    link = "https://nodesk.co/" + link

            # C3: real card text instead of the "NoDesk remote listing" stub.
            summary = _card_description(element, title, company or "Unknown")
            results.append({
                "job_title": title,
                "company": company or "Unknown",
                "salary": "",
                "tech_stack": _stack_from(title, summary),
                "timezone": "Remote",
                "apply_url": link or "",
                "summary": summary,
                "posted_date_iso": normalize_date(None),
                "source": "NoDesk"
            })

        except Exception as e:
            continue

    return results


def parse_html_himalayas(html):
    soup = BeautifulSoup(html, "html.parser")
    results = []

    selectors = [
        '[data-testid*="job"]',
        '.job-card',
        '.job-listing',
        'article',
        '[class*="job"]'
    ]

    job_elements = []
    for selector in selectors:
        job_elements = soup.select(selector)
        if job_elements:
            print(f"  Found {len(job_elements)} Himalayas elements with selector: {selector}")
            break

    for element in job_elements[:30]:
        try:
            title_selectors = ['.title', 'h1', 'h2', 'h3', '.position', '.job-title', 'a[href*="jobs"]']
            title = ""
            link = ""

            for ts in title_selectors:
                title_elem = element.select_one(ts)
                if title_elem:
                    title = clean_text(title_elem)
                    if title and title_elem.name == 'a' and title_elem.get('href'):
                        link = title_elem['href']
                    if title:
                        break

            if not title or len(title) < 3:
                continue

            if EXCLUDE_FILTER.search(title):
                continue

            if not re.search(TECH_FILTER, title):
                continue

            if not (EXP_FILTER.search(title) or 
                    any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
                continue

            company_selectors = ['.company', '.employer', '.company-name']
            company = ""
            for cs in company_selectors:
                company_elem = element.select_one(cs)
                if company_elem:
                    company = clean_text(company_elem)
                    break

            if link and not link.startswith('http'):
                if link.startswith('/'):
                    link = "https://himalayas.app" + link
                else:
                    link = "https://himalayas.app/" + link

            # C3: real card text instead of the "Himalayas remote listing" stub.
            summary = _card_description(element, title, company or "Unknown")
            results.append({
                "job_title": title,
                "company": company or "Unknown",
                "salary": "",
                "tech_stack": _stack_from(title, summary),
                "timezone": "Remote",
                "apply_url": link or "",
                "summary": summary,
                "posted_date_iso": normalize_date(None),
                "source": "Himalayas"
            })

        except Exception as e:
            continue

    return results


def parse_html_generic(html, board_name, base_url):
    """Generic HTML parser for most job sites"""
    soup = BeautifulSoup(html, "html.parser")
    results = []

    selectors = [
        '.job',
        '.job-card',
        '.listing',
        '.position',
        'article',
        '.job-item',
        '[class*="job"]',
        'li[class*="job"]',
        '.vacancy'
    ]

    job_elements = []
    for selector in selectors:
        job_elements = soup.select(selector)
        if job_elements:
            print(f"  Found {len(job_elements)} elements with selector: {selector}")
            break

    for element in job_elements[:50]:
        try:
            title_selectors = ['.title', 'h1', 'h2', 'h3', '.position', '.job-title', 'a[href]']
            title = ""
            link = ""

            for ts in title_selectors:
                title_elem = element.select_one(ts)
                if title_elem:
                    title = clean_text(title_elem)
                    if title and title_elem.name == 'a' and title_elem.get('href'):
                        link = title_elem['href']
                    if title:
                        break

            if not title or len(title) < 3:
                continue

            if EXCLUDE_FILTER.search(title):
                continue

            if not re.search(TECH_FILTER, title):
                continue

            if not (EXP_FILTER.search(title) or 
                    any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
                continue

            company_selectors = ['.company', '.employer', '.company-name', 'h3', 'h4']
            company = ""
            for cs in company_selectors:
                company_elem = element.select_one(cs)
                if company_elem and clean_text(company_elem) != title:
                    company = clean_text(company_elem)
                    break

            if not link:
                link_elem = element.select_one('a[href]')
                if link_elem:
                    link = link_elem['href']

            if link and not link.startswith('http'):
                if link.startswith('/'):
                    link = base_url + link
                else:
                    link = base_url + '/' + link

            # C3: real card text instead of the "Listing from {board}" stub.
            summary = _card_description(element, title, company or "Unknown")
            results.append({
                "job_title": title,
                "company": company or "Unknown",
                "salary": "",
                "tech_stack": _stack_from(title, summary),
                "timezone": "Remote",
                "apply_url": link or "",
                "summary": summary,
                "posted_date_iso": normalize_date(None),
                "source": board_name
            })

        except Exception as e:
            continue

    return results


# =============================================================================
# JUSTREMOTE PRELOADED STATE PARSER
# =============================================================================

def _extract_preloaded_state(html: str):
    """Brace-counting JSON extraction (regex breaks on nested '};' in text fields)."""
    marker = "window.__PRELOADED_STATE__"
    start_idx = html.find(marker)
    if start_idx == -1:
        return None

    eq_idx = html.find("=", start_idx)
    brace_start = html.find("{", eq_idx)
    if brace_start == -1:
        return None

    depth = 0
    in_string = False
    escape = False
    i = brace_start

    while i < len(html):
        ch = html[i]
        if escape:
            escape = False
        elif ch == "\\" and in_string:
            escape = True
        elif ch == '"' and not escape:
            in_string = not in_string
        elif not in_string:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    json_str = html[brace_start:i + 1]
                    try:
                        return json.loads(json_str)
                    except json.JSONDecodeError:
                        return None
        i += 1
    return None


def _parse_relative_date(date_str: str) -> str:
    """Convert JustRemote's '21 Jun' style date to ISO format (assumes current year)."""
    try:
        parsed = datetime.datetime.strptime(f"{date_str} {datetime.date.today().year}", "%d %b %Y")
        return parsed.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return datetime.date.today().isoformat()


def parse_html_justremote(html, base_url, board):
    state = _extract_preloaded_state(html)
    if not state:
        print(f"  {board}: __PRELOADED_STATE__ not found — site structure may have changed")
        return []

    jobs_list = state.get("jobsState", {}).get("entity", {}).get("all", [])
    if not jobs_list:
        print(f"  {board}: No jobs found in preloaded state")
        return []

    DEV_CATEGORIES = {"developer", "devopsandsysadmin"}

    results = []
    for j in jobs_list:
        if not j.get("is_active", True):
            continue

        category = (j.get("category") or "").lower()
        title = j.get("title", "") or ""

        if category not in DEV_CATEGORIES:
            continue

        href = j.get("href", "") or ""
        link = f"{base_url}/{href}" if href and not href.startswith("http") else href

        location_restrictions = j.get("location_restrictions") or []
        timezone = ", ".join(location_restrictions) if location_restrictions else "Remote"

        print(f"    + Found Job: '{title}' at {j.get('company_name', '')}")
        # C3: use the description the preloaded state carries, when it
        # does; the "{job_type} position via JustRemote" stub guaranteed a
        # 0 from the scorer and hid the location from the country filter.
        summary = clean_html(j.get("description", "") or "")[:300]
        results.append({
            "job_title": title,
            "company": j.get("company_name", "") or "",
            "salary": "",
            "tech_stack": _stack_from(title, summary),
            "timezone": timezone,
            "apply_url": link,
            "summary": summary,
            "posted_date_iso": _parse_relative_date(j.get("date", "")),
            "source": board,
        })

    print(f"  {board}: Extracted {len(results)} developer jobs from preloaded state ({len(jobs_list)} total listed)")
    return results


def parse_html_arc(html, base_url="https://arc.dev", board="Arc"):
    """Arc.dev server-renders job cards (verified 2026-09-21). Real job links
    match /remote-jobs/details/<slug> — bare /remote-jobs/<skill> links are
    skill/category hubs and must be skipped."""
    soup = BeautifulSoup(html, "html.parser")
    results = []
    seen = set()
    for a in soup.select('a[href*="/remote-jobs/details/"]'):
        href = a.get("href") or ""
        title = clean_text(a)
        if not title or len(title) < 3:
            continue
        if EXCLUDE_FILTER.search(title) or not re.search(TECH_FILTER, title):
            continue
        if not (EXP_FILTER.search(title) or
                any(w in title.lower() for w in ['developer', 'engineer', 'programmer'])):
            continue
        link = href if href.startswith("http") else base_url + href
        if link in seen:
            continue
        seen.add(link)
        # Company appears in card text as "<Company>'s job post on Arc's..."
        company = "Unknown"
        node = a
        for _ in range(4):
            node = node.find_parent("div")
            if not node:
                break
            m = re.search(r"([A-Za-z0-9][A-Za-z0-9 .&'-]{1,60})'s job post on Arc", node.get_text(" ", strip=True))
            if m:
                company = m.group(1).strip()
                break
        # C3: real card text instead of the "Arc.dev remote listing" stub.
        if node is None:
            node = a.find_parent("div")
        summary = _card_description(node, title, company)
        results.append({
            "job_title": title,
            "company": company,
            "salary": "",
            "tech_stack": _stack_from(title, summary),
            "timezone": "Remote",
            "apply_url": link,
            "summary": summary,
            "posted_date_iso": normalize_date(None),
            "source": board,
        })
    print(f"  {board}: Extracted {len(results)} jobs from details links")
    return results


LEMON_ROLE_PAGES = [
    "https://lemon.io/for-developers/full-stack-developer-jobs",
    "https://lemon.io/for-developers/back-end-engineer-jobs",
    "https://lemon.io/for-developers/front-end-developer-jobs",
]


def parse_html_lemon(html, page_url, board="Lemon"):
    """Lemon.io role pages server-render project teasers (verified 2026-09-21):
    div.pt cards with h4.pt__title + .pt__labels stack spans. There are no
    per-project public URLs (Apply -> login funnel), so apply_url is the role page."""
    soup = BeautifulSoup(html, "html.parser")
    results = []
    seen = set()
    for card in soup.select("div.pt"):
        title_el = card.select_one("h4.pt__title")
        title = clean_text(title_el)
        if not title or len(title) < 5:
            continue
        if title in seen:
            continue
        seen.add(title)
        stack = [clean_text(s) for s in card.select(".pt__labels span")]
        stack = [s for s in stack if s]
        tech_text = f"{title} {' '.join(stack)}"
        if EXCLUDE_FILTER.search(title) and not re.search(TECH_FILTER, tech_text):
            continue
        if not re.search(TECH_FILTER, tech_text):
            continue
        desc_el = card.select_one("p.pt__description-text")
        desc = clean_text(desc_el)[:300] if desc_el else ""
        results.append({
            "job_title": title,
            "company": "Unknown",
            "salary": "",
            "tech_stack": ", ".join(stack[:5]) or top_techs(tech_text),
            "timezone": "Remote",
            "apply_url": page_url,
            "summary": desc or "Lemon.io project listing",
            "posted_date_iso": normalize_date(None),
            "source": board,
        })
    return results


def _iter_balanced_json_objects(text):
    """Yield bracket-balanced {...} substrings (string-aware) for payload mining."""
    depth = 0
    start = -1
    in_string = False
    escape = False
    for i, ch in enumerate(text):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    yield text[start:i + 1]
                    start = -1


def _justjoinit_job_from_obj(obj, board):
    """Build a normalized job dict from one embedded offer object. Returns None if filtered out."""
    if not isinstance(obj, dict):
        return None
    title = (obj.get("title") or "").strip()
    if not title or len(title) < 3:
        return None
    if EXCLUDE_FILTER.search(title):
        return None
    company = (obj.get("companyName") or obj.get("company") or obj.get("employer") or "").strip()
    skills = obj.get("skills") or obj.get("tags") or obj.get("technologies") or []
    if isinstance(skills, str):
        skills = [s.strip() for s in skills.split(",") if s.strip()]
    tech_text = f"{title} {' '.join(skills) if isinstance(skills, list) else ''}"
    if not re.search(TECH_FILTER, tech_text):
        return None
    if not (EXP_FILTER.search(title) or
            any(word in title.lower() for word in ['developer', 'engineer', 'programmer'])):
        return None
    slug = (obj.get("slug") or obj.get("id") or "").strip()
    link = f"https://justjoin.it/offers/{slug}" if slug else ""
    # C3: embedded offer objects usually carry the description — use it
    # instead of the "JustJoin.it listing" stub (guaranteed scorer 0).
    summary = clean_html(obj.get("description") or obj.get("descriptionPlain") or "")[:300]
    return {
        "job_title": title,
        "company": company or "Unknown",
        "salary": "",
        "tech_stack": ", ".join(skills[:5]) if isinstance(skills, list) and skills else top_techs(tech_text),
        "timezone": "Remote",
        "apply_url": link,
        "summary": summary,
        "posted_date_iso": normalize_date(obj.get("publishedAt") or obj.get("createdAt")),
        "source": board,
    }


def parse_html_justjoinit(html, board="JustJoinIt", base_url="https://justjoin.it"):
    """JustJoin.it is a Next.js app: job data lives in RSC flight payloads
    (self.__next_f.push) / __NEXT_DATA__, not in plain DOM selectors.

    Field names (companyName/skills/slug) are best-effort — verify against one
    saved live page if this returns 0; the extraction approach is the point.
    """
    results = []
    seen_urls = set()

    def _add(obj):
        job = _justjoinit_job_from_obj(obj, board)
        if job and job["apply_url"] not in seen_urls:
            seen_urls.add(job["apply_url"])
            results.append(job)

    # 1) Next.js __NEXT_DATA__ blob
    try:
        soup = BeautifulSoup(html, "html.parser")
        next_data = soup.find("script", id="__NEXT_DATA__")
        if next_data and next_data.string:
            try:
                data = json.loads(next_data.string)
            except (json.JSONDecodeError, TypeError):
                data = None
            if data:
                stack = [data]
                while stack:
                    cur = stack.pop()
                    if isinstance(cur, dict):
                        if cur.get("title") and ("slug" in cur or "companyName" in cur or "company" in cur):
                            _add(cur)
                        stack.extend(cur.values())
                    elif isinstance(cur, list):
                        stack.extend(cur)
    except Exception:
        pass

    # 2) React Server Component flight payloads
    try:
        chunks = re.findall(r'self\.__next_f\.push\(\[1,\s*"(.*?)"\]\)', html, re.DOTALL)
        for chunk in chunks:
            try:
                # Properly unescape the JS string literal
                decoded = json.loads('"' + chunk.replace('"', '\\"') + '"')
            except Exception:
                try:
                    decoded = chunk.encode().decode("unicode_escape")
                except Exception:
                    continue
            if '"title"' not in decoded:
                continue
            for candidate in _iter_balanced_json_objects(decoded):
                if '"title"' not in candidate:
                    continue
                try:
                    obj = json.loads(candidate)
                except json.JSONDecodeError:
                    continue
                # Offer may be nested one level (e.g. {"offer": {...}})
                if isinstance(obj, dict):
                    if obj.get("title"):
                        _add(obj)
                    for v in obj.values():
                        if isinstance(v, dict) and v.get("title"):
                            _add(v)
    except Exception:
        pass

    # 3) Fallback: plain offer links (may be empty on JS-only renders).
    # Real offer URLs are /job-offer/<slug> (verified 2026-09-21).
    if not results:
        try:
            soup = soup if "soup" in dir() else BeautifulSoup(html, "html.parser")
            for a in soup.select('a[href*="/job-offer/"]')[:50]:
                title = clean_text(a)
                href = a.get("href") or ""
                if not title or len(title) < 3:
                    continue
                if EXCLUDE_FILTER.search(title) or not re.search(TECH_FILTER, title):
                    continue
                link = href if href.startswith("http") else base_url + href
                if link in seen_urls:
                    continue
                seen_urls.add(link)
                # C3: honest empty summary over a stub — the <a> carries no
                # description; the card is just the link on JS-only renders.
                results.append({
                    "job_title": title,
                    "company": "Unknown",
                    "salary": "",
                    "tech_stack": top_techs(title),
                    "timezone": "Remote",
                    "apply_url": link,
                    "summary": "",
                    "posted_date_iso": normalize_date(None),
                    "source": board,
                })
        except Exception:
            pass

    print(f"  {board}: Extracted {len(results)} jobs from RSC payload")
    return results


# =============================================================================
# MAIN FETCH LOGIC
# =============================================================================

def fetch_jobs_from_board(name, info, debug=False, status_out=None):
    """Fetch+parse one board. `status_out` (optional dict) receives a coarse
    outcome so callers can report boards by the Phase-1 taxonomy instead of
    collapsing timeout / blocked / parse-zero and honest empties into
    'empty': ok | empty_confirmed | parse_zero | timeout | blocked |
    fetch_failed | error."""

    def _status(status):
        if status_out is not None:
            status_out["status"] = status

    def _finish(jobs):
        """Classify a completed parse for status_out; body was fetched."""
        _status("empty_confirmed" if typ in ("api", "rss") else "parse_zero"
                if not jobs else "ok")
        return jobs

    url = info['url']
    typ = info['type']

    try:
        if typ == "api":
            print(f"Fetching (API): {name}")
            if name == "Adzuna":
                app_id = os.getenv("ADZUNA_APP_ID")
                app_key = os.getenv("ADZUNA_APP_KEY")
                if not app_id or not app_key:
                    print("  Missing ADZUNA_APP_ID or ADZUNA_APP_KEY, skipping Adzuna")
                    _status("skipped_disabled")
                    return []
                url = (
                    f"{url}?app_id={app_id}&app_key={app_key}"
                    "&what=developer+remote&results_per_page=50&content-type=application/json"
                )
            outcome = {}
            response = fetch_with_retry(url, timeout=30, board_name=name, outcome_out=outcome)
            if response is None:
                _status(_fetch_outcome_status(outcome.get("last")))
                return []
            data = response.json()

            if name == "Remotive":
                return _finish(parse_json_remotive(name, data, debug))
            elif name == "RemoteOKAPI":
                return _finish(parse_json_remoteok(name, data, debug))
            elif name == "RemoteOK":
                return _finish(parse_json_remoteok(name, data, debug))
            elif name == "Arbeitnow":
                return _finish(parse_json_arbeitnow(name, data, debug))
            elif name == "WorkingNomads":
                return _finish(parse_json_workingnomads(name, data, debug))
            elif name == "Himalayas":
                return _finish(parse_json_himalayas(name, data, debug))
            elif name == "Jobicy":
                return _finish(parse_json_jobicy(name, data, debug))
            elif name == "TheMuse":
                return _finish(parse_json_themuse(name, data, debug))
            elif name == "Adzuna":
                return _finish(parse_json_adzuna(name, data, debug))
            elif name in ["Remote4me", "Remojobs-Frontend", "Remojobs-Backend", "Remojobs-Fullstack"]:
                return _finish(parse_json_remotive(name, data, debug))
            else:
                print(f"  No specific parser for {name}, skipping")
                _status("skipped_disabled")
                return []

        elif typ == "rss":
            print(f"Fetching (RSS): {name}")
            if name == "WeWorkRemotely":
                return _finish(fetch_weworkremotely_rss(url))
            elif name == "RemoteTech":
                return _finish(fetch_weworkremotely_rss(url))
            else:
                print(f"  No RSS parser for {name}")
                _status("skipped_disabled")
                return []

        elif typ == "html":
            print(f"Fetching (HTML): {name}")
            if name == "AuthenticJobs":
                rss = fetch_authentic_jobs_rss()
                if rss:
                    return _finish(rss)
            outcome = {}
            response = fetch_with_retry(url, timeout=40, board_name=name, outcome_out=outcome)
            if response is None:
                _status(_fetch_outcome_status(outcome.get("last")))
                return []
            html = response.text
            print(f"  HTML length: {len(html)}")

            base_url = f"https://{url.split('/')[2]}"

            if name == "WeWorkRemotely":
                return _finish(parse_html_weworkremotely(html))
            elif name == "Wellfound":
                return _finish(parse_html_wellfound(html))
            elif name == "NoDesk":
                return _finish(parse_html_nodesk(html))
            elif name == "Himalayas":
                return _finish(parse_html_himalayas(html))
            elif name == "RemoteTech" or name == "GoRemote":
                return _finish(parse_html_generic(html, name, base_url))
            elif name == "Arc":
                return _finish(parse_html_arc(html, base_url, name))
            elif name == "Lemon":
                # Role pages each hold a handful of teasers; combine a few.
                combined, seen_urls = [], set()
                for role_url in LEMON_ROLE_PAGES:
                    try:
                        r = fetch_with_retry(role_url, timeout=40, board_name=name)
                        if r is None:
                            continue
                        for job in parse_html_lemon(r.text, role_url, name):
                            key = (job["job_title"], job["apply_url"])
                            if key not in seen_urls:
                                seen_urls.add(key)
                                combined.append(job)
                    except Exception:
                        continue
                    time.sleep(random.uniform(1, 2))
                print(f"  {name}: Extracted {len(combined)} jobs from {len(LEMON_ROLE_PAGES)} role pages")
                return _finish(combined)
            elif name == "JustRemote":
                return _finish(parse_html_justremote(html, base_url, name))
            elif name == "JustJoinIt":
                return _finish(parse_html_justjoinit(html, name, base_url))
            elif name == "YCombinator":
                return _finish(parse_html_ycombinator(html, base_url, name))
            else:
                jobs = parse_html_generic(html, name, base_url)
                jobs = _enrich_with_detail_cache(jobs, name)
                return _finish(jobs)
        else:
            print(f"  Unknown type for {name}")
            _status("skipped_disabled")
            return []

    except Exception as e:
        print(f"  {name} scrape error: {e}")
        import traceback
        traceback.print_exc()
        _status("timeout" if "timeout" in str(e).lower() else "error")
        return []


def _scraper_timeout_seconds() -> float:
    """Per-scraper time budget (env SCRAPER_TIMEOUT, default 300s, min 30s).

    Read at call time (not import) so tests and long-running servers can
    adjust it without a restart. A hung board (e.g. JobSpy on LinkedIn)
    must never stall the whole run past this budget.
    """
    try:
        return max(30.0, float(os.getenv("SCRAPER_TIMEOUT", "300") or 300))
    except (TypeError, ValueError):
        return 300.0


def _jobspy_child_main(queue, debug=False):
    """Child-process entry for JobSpy (must be module-level for spawn).

    Never raises across the process boundary — always puts a
    ("ok", jobs) or ("error", message) tuple so the parent can continue
    the run even when the scraper lib misbehaves.
    """
    try:
        from tools.jobspy_scraper import scrape_with_jobspy
        jobs = scrape_with_jobspy(debug=debug)
        queue.put(("ok", jobs or []))
    except BaseException as exc:  # noqa: BLE001 — serialize, don't propagate
        try:
            queue.put(("error", f"{type(exc).__name__}: {exc}"[:500]))
        except Exception:
            pass


def _run_jobspy_isolated(budget, debug=False):
    """Run JobSpy in a spawn-context child process.

    A native segfault (tls-client on Windows) kills only the child
    (non-zero exitcode); the parent records the board as failed and the
    overall run continues to summary/curate. Raises on timeout/crash so
    the caller can mark the board failed uniformly.
    """
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=_jobspy_child_main, args=(queue, debug), daemon=True)
    proc.start()
    proc.join(timeout=budget)
    if proc.is_alive():
        try:
            proc.terminate()
        except Exception:
            pass
        proc.join(timeout=10)
        raise TimeoutError(f"timeout after {budget:.0f}s")
    if proc.exitcode != 0:
        raise RuntimeError(f"jobspy child crashed (exitcode={proc.exitcode})")
    try:
        status, payload = queue.get_nowait()
    except Exception:
        raise RuntimeError("jobspy child returned no result")
    if status != "ok":
        raise RuntimeError(payload or "jobspy child error")
    return payload or []


def _run_optional_scraper(label, scrape_func, jobs, working_scrapers, failed_scrapers, debug=False, tracker=None, timeout=None):
    print(f"\n--- Processing {label} ---")
    # Board-start visibility: the run pump surfaces this as
    # "Label: running (0 jobs)" so the monitor never goes silent mid-board.
    if tracker:
        try:
            tracker.scrape(label, "running", 0)
        except Exception:
            pass
    budget = timeout if timeout is not None else _scraper_timeout_seconds()
    try:
        # Time-boxed execution: scrape_func runs on a DAEMON thread and its
        # late result is discarded on timeout. Daemon (not a pool worker) so
        # an abandoned hang can never block the caller or interpreter exit.
        # Safe because scrapers return a NEW list (jobs.extend happens below,
        # only on success) — an orphaned thread can never mutate the shared
        # jobs list mid-curate.
        import threading

        result_box = {}
        finished = threading.Event()

        def _target():
            try:
                result_box["jobs"] = scrape_func(debug=debug)
            except BaseException as exc:  # noqa: BLE001 — incl. SystemExit from scraper libs
                result_box["error"] = exc
            finally:
                finished.set()

        worker = threading.Thread(target=_target, daemon=True, name=f"scraper-{label}")
        worker.start()
        if not finished.wait(timeout=budget):
            print(f"  {label} timed out after {budget:.0f}s — skipping, run continues")
            failed_scrapers.append(label)
            if tracker:
                # Phase 1 taxonomy: a timed-out board never was empty.
                tracker.scrape(label, "timeout", 0)
                try:
                    tracker.boards[label]["error"] = f"timeout after {budget:.0f}s"
                except Exception:
                    pass
            return
        if "error" in result_box:
            raise result_box["error"]
        scraped = result_box.get("jobs")
        if scraped:
            print(f"Parsed {len(scraped)} jobs from {label}")
            jobs.extend(scraped)
            working_scrapers.append(label)
            if tracker:
                tracker.scrape(label, "ok", len(scraped))
        else:
            print(f"  No jobs found from {label}")
            failed_scrapers.append(label)
            if tracker:
                # Phase 1 taxonomy: browser-rendered page fetched, parser
                # found nothing — not a legitimated empty list.
                tracker.scrape(label, "parse_zero", 0)
    except Exception as e:
        print(f"{label} completely failed: {e}")
        import traceback
        traceback.print_exc()
        failed_scrapers.append(label)
        if tracker:
            tracker.scrape(label, "error", 0)

# =============================================================================
# BOARD HEALTH / CIRCUIT BREAKER (AUDIT 2026-10-18 §6)
# =============================================================================

# Chronic failures (e.g. FlexJobs/CWJobs/Remotees/NaukriGulf timing out three
# times every run) burn real wall-clock: 3 retries x 3-6s base delays, 403
# backoff and 30-40s timeouts each — per failing board, per run. After
# BREAKER_FAIL_THRESHOLD consecutive failed runs a board is skipped
# automatically for the next BREAKER_COOLDOWN_RUNS runs and the skip is
# surfaced in the tracker instead of failing again. State persists across
# processes (each run is a fresh interpreter) in cache/board_health.json;
# cache/ is gitignored so this never reaches git.

BOARD_HEALTH_PATH = PROJECT_ROOT / "cache" / "board_health.json"
BREAKER_FAIL_THRESHOLD = 3
BREAKER_COOLDOWN_RUNS = 5


def _load_board_health():
    try:
        with open(BOARD_HEALTH_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_board_health(health):
    try:
        BOARD_HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(BOARD_HEALTH_PATH, "w", encoding="utf-8") as fh:
            json.dump(health, fh, indent=2, sort_keys=True)
    except OSError as e:
        print(f"  ⚠️ Could not persist board health state: {e}")


def _board_breaker_check(name, health):
    """True when the breaker is OPEN for this board (skip it this run).

    Side effect: decrements the remaining cooldown once per run and persists
    it, so the board is retried automatically after the cooldown runs out.
    """
    state = health.get(name)
    if not isinstance(state, dict):
        return False
    cooldown = int(state.get("cooldown", 0) or 0)
    if cooldown <= 0:
        return False
    state["cooldown"] = cooldown - 1
    _save_board_health(health)
    print(f"  ⚡ Circuit breaker OPEN: skipping {name} "
          f"(failed {state.get('fails', '?')} consecutive runs; "
          f"{state['cooldown']} cooldown runs left)")
    return True


def _board_breaker_record(name, health, success):
    """Update the breaker after one fetch attempt.

    Only exceptions count as failures: an empty result can be a board
    legitimately listing no matching jobs this run, and tripping the breaker
    on that would silently drop real coverage. Recovery resets the state.
    """
    state = health.setdefault(name, {"fails": 0, "cooldown": 0})
    if success:
        if state.get("fails") or state.get("cooldown"):
            print(f"  ✅ {name} recovered — circuit breaker reset")
        state["fails"] = 0
        state["cooldown"] = 0
    else:
        state["fails"] = int(state.get("fails", 0) or 0) + 1
        if state["fails"] >= BREAKER_FAIL_THRESHOLD and int(state.get("cooldown", 0) or 0) <= 0:
            state["cooldown"] = BREAKER_COOLDOWN_RUNS
            print(f"  ⚡ {name} failed {state['fails']} consecutive runs — "
                  f"skipping for the next {BREAKER_COOLDOWN_RUNS} runs")
    _save_board_health(health)


# =============================================================================
# SCRAPE ALL
# =============================================================================

def scrape_all(debug=False, tracker=None):
    """Main scraping function. Pass a YieldTracker to share yield data with curate()."""
    from tools.yield_tracker import YieldTracker, count_by_source

    own_tracker = tracker is None
    if own_tracker:
        tracker = YieldTracker()

    # Phase 1: every run gets an append-only per-job funnel ledger; the
    # run id travels on the tracker so curate() records its stages on
    # the same run instead of inventing a second one.
    from tools.pipeline_ledger import PipelineLedger, consecutive_bad_boards
    tracker.run_id = PipelineLedger.new_run_id()
    ledger = PipelineLedger(run_id=tracker.run_id)

        # One Event per real outcome, one terminal row per job. Skipped
    # boards keep their skip cause; a board that fetched a body but
    # parsed zero is parse_zero, never 'empty'.
    def _board_outcome(name, status, count, tracker_status=None, error=None):
        tracker.scrape(
            name, tracker_status or status, count,
        )
        if error is not None:
            try:
                tracker.boards[name]["error"] = str(error)[:200]
            except Exception:
                pass
        ledger.record_board(name, status, count)

    jobs = []
    working_scrapers = []
    failed_scrapers = []

    print("Starting job scraping...")

    # §6 (AUDIT 2026-10-18): zero the LLM accounting so this run's
    # yield-per-LLM-call numbers are its own, not the process's lifetime.
    try:
        from agents.gemini_tools import reset_llm_call_stats as _reset_llm
        _reset_llm()
    except Exception:
        pass

    # Two board keys can point at the identical URL (RemoteOKAPI/RemoteOK and
    # FounditIN/Naukri), which fetched the same endpoint twice per run — two
    # HTTP round-trips plus their bot-protection sleeps, for rows the
    # deduplicator then threw away. The entries stay in the config (board
    # triage history references them); the second one is skipped at fetch time
    # and recorded as such, so the run log says what happened instead of
    # silently double-counting a provider.
    fetched_urls = {}
    board_health = _load_board_health()

    for name, info in MASTER_BOARDS.items():
        board_url = (info.get("url") or "").strip()
        if board_url and board_url in fetched_urls:
            first = fetched_urls[board_url]
            print(f"\n--- Processing {name} ---")
            print(f"  Skipped: same URL already fetched as '{first}' this run")
            _board_outcome(name, "skipped_duplicate", 0)
            continue
        if board_url:
            fetched_urls[board_url] = name
        if name in JS_RENDERED_BOARDS:
            # Handled by the PlaywrightStealth pass below — a requests attempt
            # here would only burn a 2-4s sleep for a guaranteed-empty result.
            print(f"\n--- Processing {name} ---")
            print(f"  Skipped in requests loop (covered by PlaywrightStealth pass)")
            _board_outcome(name, "skipped_js", 0)
            continue
        print(f"\n--- Processing {name} ---")
        if _board_breaker_check(name, board_health):
            failed_scrapers.append(name)
            _board_outcome(name, "skipped_breaker", 0)
            continue
        try:
            board_status = {}
            jobs_from_board = fetch_jobs_from_board(name, info, debug, status_out=board_status)
            count = len(jobs_from_board)

            if count > 0:
                print(f"Parsed {count} jobs from {name}")
                working_scrapers.append(name)
                jobs.extend(jobs_from_board)
                _board_breaker_record(name, board_health, success=True)
                _board_outcome(name, "ok", count)
            else:
                print(f"  No jobs found from {name}")
                failed_scrapers.append(name)
                _board_outcome(name, board_status.get("status", "error"), 0)

        except Exception as e:
            _board_breaker_record(name, board_health, success=False)
            print(f"{name} completely failed: {e}")
            import traceback
            traceback.print_exc()
            failed_scrapers.append(name)
            _board_outcome(name, "timeout" if "timeout" in str(e).lower() else "error",
                           0, error=e)

        time.sleep(random.uniform(2, 4))

    # JobSpy (python-jobspy -> LinkedIn/Indeed via TLS client) can hard-crash
    # the whole Python interpreter on Windows (native segfault), which no
    # try/except or thread timeout can catch — the process just drops back
    # to the shell with no summary. Opt-in only via ENABLE_JOBSPY=true.
    if os.getenv("ENABLE_JOBSPY", "false").lower() != "true":
        print("\n--- Processing JobSpy ---")
        print("  Skipped (set ENABLE_JOBSPY=true to opt in — native crash risk)")
        failed_scrapers.append(JOBSPY_TRACKER)
        _board_outcome(JOBSPY_TRACKER, "skipped_disabled", 0)
    else:
        print("\n--- Processing JobSpy ---")
        try:
            tracker.scrape(JOBSPY_TRACKER, "running", 0)
        except Exception:
            pass
        try:
            budget = _scraper_timeout_seconds()
            scraped = _run_jobspy_isolated(budget, debug=debug)
            if scraped:
                print(f"Parsed {len(scraped)} jobs from JobSpy")
                jobs.extend(scraped)
                working_scrapers.append(JOBSPY_TRACKER)
                _board_outcome(JOBSPY_TRACKER, "ok", len(scraped))
            else:
                print("  No jobs found from JobSpy")
                failed_scrapers.append(JOBSPY_TRACKER)
                _board_outcome(JOBSPY_TRACKER, "empty_confirmed", 0)
        except TimeoutError as e:
            print(f"JobSpy timed out (run continues): {e}")
            failed_scrapers.append(JOBSPY_TRACKER)
            _board_outcome(JOBSPY_TRACKER, "timeout", 0, error=e)
        except Exception as e:
            print(f"JobSpy failed (run continues): {e}")
            failed_scrapers.append(JOBSPY_TRACKER)
            _board_outcome(JOBSPY_TRACKER, "error", 0, error=e)

    try:
        from tools.playwright_scraper import scrape_stealth_boards
        _jobs_before_pw = len(jobs)
        _run_optional_scraper(PLAYWRIGHT_TRACKER, scrape_stealth_boards, jobs, working_scrapers, failed_scrapers, debug, tracker)
        if len(jobs) == _jobs_before_pw:
            # Playwright ran but yielded nothing — JS boards have no fallback,
            # so surface it loudly instead of silently dropping coverage.
            print(f"  WARNING: PlaywrightStealth returned 0 jobs — JS boards {sorted(JS_RENDERED_BOARDS)} uncovered this run. "
                  f"Re-run with debug=True and inspect selectors.")
    except Exception as e:
        print(f"Playwright stealth setup failed: {e}")
        print(f"  WARNING: JS boards {sorted(JS_RENDERED_BOARDS)} uncovered this run (Playwright unavailable).")
        failed_scrapers.append(PLAYWRIGHT_TRACKER)
        _board_outcome(PLAYWRIGHT_TRACKER, "error", 0, error=e)

    try:
        from tools.crawl4ai_scraper import scrape_justremote_with_crawl4ai
        _run_optional_scraper(CRAWL4AI_TRACKER, scrape_justremote_with_crawl4ai, jobs, working_scrapers, failed_scrapers, debug, tracker)
    except Exception as e:
        print(f"Crawl4AI setup failed: {e}")
        failed_scrapers.append(CRAWL4AI_TRACKER)
        _board_outcome(CRAWL4AI_TRACKER, "error", 0, error=e)

    # §6 (AUDIT 2026-10-18): the only LLM-consuming scrape path is
    # Crawl4AI-JustRemote (markdown extraction via the fallback chain).
    # Record attempts vs jobs so yield-per-LLM-call is visible per run —
    # in the tracker AND the JSONL log. The floor decision stays MANUAL:
    # one provider outage (3 failed attempts, 0 jobs) must not
    # auto-disable the board; the recorded numbers carry the evidence.
    try:
        from agents.gemini_tools import get_llm_call_stats
        _llm = get_llm_call_stats(reset=True)
        if _llm["attempts"]:
            tracker.llm(CRAWL4AI_TRACKER, attempts=_llm["attempts"],
                        providers=_llm["providers"])
            _fetched = tracker.boards.get(CRAWL4AI_TRACKER, {}).get("fetched", 0)
            _prov = ", ".join(
                f"{p}: {v['ok']}/{v['attempts']} ok" for p, v in _llm["providers"].items())
            print(f"  💡 LLM cost (Crawl4AI-JustRemote): {_llm['attempts']} attempts "
                  f"({_prov}) -> {_fetched} jobs "
                  f"(yield {_fetched / _llm['attempts']:.1f} jobs/call)")
    except Exception:
        pass

    # Optional scrapers (Playwright/Crawl4AI) record their outcomes only in
    # the tracker; mirror them into the ledger so one run's board table is
    # complete. Legacy hyphenated tracker statuses map to the taxonomy.
    for _name, _entry in tracker.snapshot().items():
        _status = (_entry.get("status") or "").strip()
        if not _status or _status == "running":
            continue
        if _name in ledger.board_status_for_run(tracker.run_id):
            continue
        _taxonomy = _status.replace("-", "_")
        if _taxonomy == "empty":  # legacy "empty" was always ambiguous; here it
            _taxonomy = "parse_zero"  # only occurs for optional scrapers' zero
        try:
            ledger.record_board(_name, _taxonomy, _entry.get("fetched", 0))
        except ValueError as exc:
            print(f"  ⚠️ Board status {_status!r} for {_name} outside taxonomy: {exc}")

    total_before_filter = len(jobs)
    ledger.record_jobs(jobs, "raw_fetched")
    # Stamp every job with the run id: scrape and curate can run in
    # separate processes (main.py pipes scraped_jobs.json through a file),
    # so the curator needs the run id ON the job to land its stages in the
    # same ledger run.
    for job in jobs:
        job["ledger_run_id"] = tracker.run_id

    # Partition once; the dropped halves are recorded per-job so false
    # rejections upstream of the curator become queryable.
    dev_kept, dev_dropped = [], []
    for job in jobs:
        (dev_kept if is_valid_dev_job(job) else dev_dropped).append(job)
    jobs = dev_kept
    dev_dropped_count = len(dev_dropped)
    ledger.record_jobs(dev_dropped, "dev_filter_drop", reason_code="is_valid_dev_job False")
    tracker.stage("dev_filter", count_by_source(jobs))

    # === COUNTRY FILTER ===
    country_kept, country_dropped = [], []
    for job in jobs:
        (country_kept if is_allowed_location(job) else country_dropped).append(job)
    jobs = country_kept
    country_blocked = len(country_dropped)
    print(f"Country filter: blocked {country_blocked} jobs | remaining: {len(jobs)}")
    ledger.record_jobs(country_dropped, "country_drop", reason_code="is_allowed_location False")
    tracker.stage("country", count_by_source(jobs))

    # === DATE FILTER (opt-in — B8, AUDIT 2026-10-18) ===
    # days_ago() used to be a hard-coded 0, so this filter never worked.
    # It is now real but deliberate config: SCRAPER_MAX_AGE_DAYS > 0 drops
    # postings older than that many days. Default 0 keeps the documented
    # no-filter behavior (PO decision #4). Jobs with no parsable date are
    # KEPT when the filter is on: an unparseable date is not evidence of
    # age, and dropping them would silently hide whole boards.
    try:
        max_age_days = int(os.getenv("SCRAPER_MAX_AGE_DAYS", "0") or "0")
    except ValueError:
        max_age_days = 0
    if max_age_days > 0:
        age_kept, age_dropped = [], []
        for job in jobs:
            age = days_ago(job.get("posted_date_iso"))
            if age is None or age <= max_age_days:
                age_kept.append(job)
            else:
                age_dropped.append(job)
        print(f"Date filter (>{max_age_days}d old): dropped {len(age_dropped)} jobs | remaining: {len(age_kept)}")
        ledger.record_jobs(age_dropped, "date_drop", reason_code="older_than_max_age")
        jobs = age_kept
        tracker.stage("date", count_by_source(jobs))

    # Add location tags for all jobs
    for job in jobs:
        job["location_tags"] = extract_location_tags(job)

    print(f"\n=== SCRAPING SUMMARY ===")
    print(f"Working scrapers ({len(working_scrapers)}): {working_scrapers}")
    print(f"Failed scrapers ({len(failed_scrapers)}): {failed_scrapers}")
    print(f"Total jobs scraped: {len(jobs)}")
    print(f"Funnel: {total_before_filter} fetched -> dev filter dropped "
          f"{dev_dropped_count} -> country filter dropped {country_blocked} "
          f"-> {len(jobs)} to curate")

    # Phase 1: board split by taxonomy + visible health flag. Skipped
    # boards are never counted as empty.
    _run_boards = ledger.board_status_for_run(tracker.run_id)
    if _run_boards:
        _by_status = {}
        for name, entry in _run_boards.items():
            _by_status.setdefault(entry["status"], []).append(name)
        print("Board split (Phase 1 taxonomy):")
        for status in sorted(_by_status):
            names = ", ".join(sorted(_by_status[status]))
            print(f"  {status}: {len(_by_status[status])} ({names})")
        flagged = consecutive_bad_boards(ledger.board_history())
        if flagged:
            print("  WARNING: zero-or-failure on >=3 consecutive runs - "
                  + ", ".join(f"{b} (x{s})" for b, s in sorted(flagged.items())))

    if own_tracker:
        tracker.save()
        tracker.print_table()

    return jobs


def test_individual_scraper(name, debug=True):
    """Test a single scraper with debug info"""
    if name not in MASTER_BOARDS:
        print(f"Scraper {name} not found")
        return []

    print(f"\n=== Testing {name} ===")
    info = MASTER_BOARDS[name]

    try:
        jobs = fetch_jobs_from_board(name, info, debug)
        print(f"Results: {len(jobs)} jobs")

        if jobs:
            print("\nSample job:")
            print(f"Title: {jobs[0]['job_title']}")
            print(f"Company: {jobs[0]['company']}")
            print(f"URL: {jobs[0]['apply_url']}")

        return jobs

    except Exception as e:
        print(f"Error testing {name}: {e}")
        return []


if __name__ == "__main__":
    jobs = scrape_all(debug=False)
    jobs.sort(key=lambda x: x['posted_date_iso'], reverse=True)

    if jobs:
        print(f"\n=== SAMPLE RESULTS ===")
        for i, job in enumerate(jobs[:3]):
            print(f"\nJob {i+1}:")
            print(f"Title: {job['job_title']}")
            print(f"Company: {job['company']}")
            print(f"Tech: {job['tech_stack']}")
            print(f"Location Tags: {job.get('location_tags', [])}")
            print(f"URL: {job['apply_url']}")
        print(f"Total jobs found: {len(jobs)}")
