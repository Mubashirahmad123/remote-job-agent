"""Find facts in an AI-written draft that the candidate's CV does not support.

Plain rules, no AI call. It lowers the risk of an invented fact and cannot prove
that a draft is true: a true number used for the wrong thing is not detected, and
an employer is noticed only in clear wording such as "worked at <Name>".

A fact about the job ("your need for Kubernetes") is not a claim about the
candidate, so each number or skill is judged by who its sentence is about.
"""

from __future__ import annotations

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from functools import cached_property
from math import isclose
from time import monotonic
from typing import Any, NamedTuple
from weakref import WeakValueDictionary

_QUOTE_CHARS = 160
_MAX_ITEMS = 20
_MAX_NAME = 80
# So one user's drafts cannot keep everyone else's waiting. A normal letter has 3,000.
_MAX_CHARS = 20_000
_MAX_SOURCE_CHARS = 50_000  # of the CV, and of the posting
_MAX_SENTENCE = 1_000
_MAX_SECONDS = 5
# Checking is slow CPU work. Two at a time leave room for everyone's other requests.
_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="user-draft-check")
# One check at a time for each workspace; an entry goes when nobody waits for it.
_turns: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# One character to one character, so positions stay valid.
_PLAIN = str.maketrans({
    "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\u00a0": " ", "\u202f": " ",
    "\u2009": " ", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
    "\u2212": "-",
})

# ---- skills ---------------------------------------------------------------

# name -> pattern. "(?-i:" marks words that are also ordinary English.
_SKILLS = {
    "React Native": r"React Native", "JavaScript": r"JavaScript|(?-i:JS)", "Java": r"Java",
    "TypeScript": r"TypeScript", "Python": r"Python", "C++": r"C\+\+", "C#": r"C#|C Sharp",
    ".NET": r"\.NET|dotnet", "Go": r"Golang|(?-i:Go)(?![ -]to\b)", "Rust": r"(?-i:Rust)", "Ruby": r"(?-i:Ruby)",
    "Ruby on Rails": r"(?:Ruby on )?(?-i:Rails)", "PHP": r"PHP", "Laravel": r"Laravel", "Swift": r"(?-i:Swift)",
    "Kotlin": r"Kotlin", "Scala": r"(?-i:Scala)", "MATLAB": r"MATLAB",
    "SQL Server": r"(?:MS )?SQL Server|MSSQL", "PostgreSQL": r"Postgres(?:QL)?", "MySQL": r"MySQL",
    "NoSQL": r"NoSQL", "SQL": r"SQL", "MongoDB": r"Mongo(?:DB)?", "Redis": r"Redis", "Elasticsearch": r"Elastic ?search",
    "DynamoDB": r"DynamoDB", "Cassandra": r"Cassandra", "Oracle": r"Oracle",
    "React": r"React\.?js|(?-i:React)", "Angular": r"Angular(?:JS)?", "Vue": r"Vue(?:\.?js)?", "Svelte": r"Svelte",
    "Next.js": r"Next\.?js", "Node.js": r"Node\.?js|(?-i:Node)", "Express.js": r"Express\.?js",
    "Django": r"Django", "FastAPI": r"Fast ?API", "Flask": r"(?-i:Flask)", "Spring Boot": r"Spring ?Boot",
    "GraphQL": r"GraphQL", "Kafka": r"Kafka", "RabbitMQ": r"RabbitMQ",
    "Kubernetes": r"Kubernetes|K8s", "Docker": r"Docker", "Terraform": r"Terraform", "Ansible": r"Ansible",
    "Helm": r"(?-i:Helm)", "Jenkins": r"Jenkins", "GitHub Actions": r"GitHub Actions", "GitLab": r"GitLab",
    "GitHub": r"GitHub", "Git": r"(?-i:Git)", "CI/CD": r"CI ?/ ?CD", "Linux": r"Linux",
    "AWS": r"AWS|Amazon Web Services", "Azure": r"Azure", "Google Cloud": r"GCP|Google Cloud(?: Platform)?",
    "Prometheus": r"Prometheus", "Grafana": r"Grafana", "Datadog": r"Datadog",
    "Spark": r"(?:Apache |Py)Spark|(?-i:Spark)", "Hadoop": r"Hadoop", "Airflow": r"Airflow",
    "Snowflake": r"(?-i:Snowflake)", "BigQuery": r"Big ?Query", "Databricks": r"Databricks",
    "TensorFlow": r"TensorFlow", "PyTorch": r"PyTorch", "scikit-learn": r"scikit-learn|sklearn",
    "Pandas": r"(?-i:pandas|Pandas)", "machine learning": r"machine learning|(?-i:ML)",
    "Selenium": r"Selenium", "Cypress": r"(?-i:Cypress)", "Playwright": r"(?-i:Playwright)",
    "Tableau": r"Tableau", "Power BI": r"Power ?BI", "Looker": r"Looker(?: Studio)?",
    "Excel": r"(?:MS|Microsoft) Excel|(?-i:Excel)",
    "Salesforce": r"Salesforce|SFDC", "HubSpot": r"HubSpot", "Zoho": r"Zoho", "Pipedrive": r"Pipedrive",
    "Outreach.io": r"Outreach\.io", "ZoomInfo": r"ZoomInfo", "CRM": r"CRMs?|customer relationship management",
    "Marketo": r"Marketo", "Mailchimp": r"Mailchimp", "Klaviyo": r"Klaviyo", "Semrush": r"SEMrush", "Ahrefs": r"Ahrefs",
    "Google Analytics": r"Google Analytics|GA ?4", "Google Ads": r"Google Ads|(?:Google )?AdWords",
    "Meta Ads": r"(?:Meta|Facebook|Instagram) Ads", "LinkedIn Ads": r"LinkedIn Ads", "PPC": r"PPC|pay[- ]per[- ]click",
    "SEO": r"SEO|search engine optimi[sz]ation", "cold calling": r"cold[- ]?call(?:s|ing|er)?",
    "WordPress": r"WordPress", "Shopify": r"Shopify", "Figma": r"Figma", "Photoshop": r"Photoshop",
    "Illustrator": r"(?-i:Illustrator)", "InDesign": r"InDesign", "AutoCAD": r"AutoCAD", "SolidWorks": r"SolidWorks",
    "SAP": r"(?-i:SAP)", "QuickBooks": r"QuickBooks", "NetSuite": r"NetSuite", "Workday": r"(?-i:Workday)",
    "Jira": r"Jira", "Scrum": r"Scrum", "Six Sigma": r"Six Sigma",
    "PMP": r"PMP", "MBA": r"MBA", "PhD": r"Ph\.?D", "CPA": r"(?-i:CPA)", "CFA": r"(?-i:CFA)", "CISSP": r"CISSP",
}
# Having any of these shows the skill as well.
_SHOWN_BY = {
    "SQL": {"PostgreSQL", "MySQL", "SQL Server", "BigQuery", "Snowflake", "Oracle"},
    "NoSQL": {"MongoDB", "Cassandra", "DynamoDB", "Redis"},
    "JavaScript": {"TypeScript", "React", "React Native", "Angular", "Vue", "Svelte", "Next.js", "Node.js", "Express.js"},
    "React": {"Next.js", "React Native"}, "Node.js": {"Express.js"},
    "Python": {"Django", "FastAPI", "Flask", "Pandas", "PyTorch", "scikit-learn"}, "Java": {"Spring Boot"},
    "PHP": {"Laravel"}, "Ruby": {"Ruby on Rails"}, "Git": {"GitHub", "GitLab", "GitHub Actions"},
    "GitHub": {"GitHub Actions"}, "Docker": {"Kubernetes"}, "Kubernetes": {"Helm"},
    "CI/CD": {"Jenkins", "GitHub Actions", "GitLab"},
    "machine learning": {"TensorFlow", "PyTorch", "scikit-learn"},
    "CRM": {"Salesforce", "HubSpot", "Zoho", "Pipedrive"}, "PPC": {"Google Ads"},
}
_SKILL_NAMES = list(_SKILLS)
_SKILL = re.compile(
    r"(?<![\w.])(?=[A-Za-z.])(?:" + "|".join(f"({pattern})" for pattern in _SKILLS.values()) + r")(?![\w+#])", re.I
)


def _skills(text: str) -> set[str]:
    # In headings a skill may be written in capitals.
    found = {_SKILL_NAMES[match.lastindex - 1] for match in _SKILL.finditer(text)}
    return found | {name for name, shown_by in _SHOWN_BY.items() if found & shown_by}


# ---- numbers and dates ----------------------------------------------------

_UNITS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
          "sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORDS = {word: index for index, word in enumerate(_UNITS, 1)}
_WORDS |= {word: index * 10 for index, word in enumerate(_TENS, 2)} | {"dozen": 12, "a": 1}
_SCALES = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9,
           "billion": 1e9, "hundred": 100, "lakh": 1e5, "crore": 1e7, "decade": 10}
_CURRENCIES = {"usd": "$", "dollar": "$", "eur": "€", "euro": "€", "gbp": "£", "pound": "£",
               "inr": "₹", "rs": "₹", "rupee": "₹"}
_NUMBER = re.compile(rf"""
    (?<![\w.,/])(?<!\+\+)(?<![A-Z]-)
    (?P<before>[$€£₹]\s?|(?:USD|EUR|GBP|INR|Rs\.?)\s?)?
    (?P<value>\d{{1,3}}(?:,\d{{2,3}})+(?:\.\d+)?|\d+(?:\.\d+)?
        |(?:{'|'.join(_TENS)})(?:[- ](?:{'|'.join(_UNITS[:9])}))?|{'|'.join(_UNITS[::-1])}|dozen|a(?=\ decade))
    (?:(?P<letter>k|mn|m|bn|b)(?!\w)|\s?(?P<scale>thousand|million|billion|hundred|lakh|crore)s?\b
        |[\s-](?P<decade>decade)s?\b)?
    (?P<plus>\+)?
    (?:\s?(?P<percent>%|percent\b|per\ cent\b)
        |[\s-]?(?P<years>(?:years?|yrs?)\b)|[\s-]?(?P<months>months?\b)
        |(?P<times>x\b|\ times\ (?:faster|more|higher|as|the)\b)
        |\s?(?P<after>USD|EUR|GBP|INR|dollars?|euros?|pounds?|rupees?)\b
        |(?:ms|px|[kmgt]b|kg|km|hrs?|mins?|secs?)\b)?
    (?!\w)(?!\.\d)
""", re.I | re.X)
_MULTIPLIED = re.compile(r"\b(doubl|tripl|quadrupl)(?:ed|ing)\b(?! down)", re.I)
_MULTIPLES = {"doubl": 2, "tripl": 3, "quadrupl": 4}
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
          r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?")
_YEAR = r"(?:19[5-9]\d|20[0-4]\d)"
_MONTH_YEAR = re.compile(rf"\b({_MONTH}),? ({_YEAR})(?!\d)|(?<![\d/])(0?[1-9]|1[0-2])/({_YEAR})(?!\d)", re.I)
_RANGE = re.compile(
    rf"(?<!\d)({_YEAR})\s*(?:-|to|until)\s*(?:{_MONTH}\s*|\d{{1,2}}/)?({_YEAR}|\d\d(?!\d)|present|now|current|today|date)"
    rf"|\bsince (?:{_MONTH} )?({_YEAR})", re.I)
_EDUCATION = re.compile(r"universit|college|school|degree|bachelor|master|b\.?sc|m\.?sc|b\.?tech|b\.?a\b|diploma", re.I)
# Not facts about anyone: contact details, the day in a full date, "24/7".
_NOISE = re.compile(
    rf"[\w.+-]{{1,64}}@[\w.-]+|(?:https?://|www\.)\S+|\b24/7\b|\+?\(?\d(?:[ ().-]{{0,2}}\d){{9,14}}(?!\d)"
    rf"|(?<=\d{{4}})-\d\d-\d\d\b|\b\d{{1,2}}[/.-]\d{{1,2}}[/.-](?={_YEAR})"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?(?= {_MONTH},? {_YEAR})|(?<=[a-z.] )\d{{1,2}}(?:st|nd|rd|th)?,?(?= {_YEAR}\b)", re.I)
_COUNTED = re.compile(
    r"\s(?:[\w-]+\s){0,2}?(?:people|persons?|engineers?|developers?|designers?|analysts?|members?|reports?|employees"
    r"|staff|hires|clients?|customers?|users?|accounts?|brands?|projects?|products?|teams?|countries|markets?|regions?"
    r"|stores?|sites?|campaigns?|deals?|leads?|students?|patients?|applications?|services?|systems?|languages"
    r"|certifications?|awards?|articles?|events?|partners?|vendors?|companies|businesses|states|cities|offices)\b", re.I)
_NOT_A_COUNT = re.compile(
    r"[\s-](?:(?:main |key |good |top )?(?:reasons?|things|strengths|ways|points|examples|areas|qualities|skills)"
    r"|(?:minutes?|mins?|hours?)[\s-](?:call|chat|conversation|meeting|discussion|interview))\b", re.I)
_LABEL = re.compile(
    r"\b(?:ISO|SOC|level|version|section|phase|tier|grade|stage|question|step|page|part|windows|web|class|fortune)[\s-]?$", re.I)
# Practical details a CV does not hold: when someone can start, pay and distance.
# The wording has to touch the number, or it would hide a claim beside it.
_START = re.compile(
    r"(?:\bnotice(?: period)?(?::| is| of)|\bavail(?:able|ability)(?: to (?:start|join))?(?: is)?(?: within| with| in| for| from)?"
    r"|\b(?:can|could|able to|ready to|happy to|will) (?:start|begin|join|relocate|move)(?: work)?(?: within| in))"
    r"(?: about| just| only| up to)?\s$", re.I)
_TIME_SPAN = re.compile(r"[\d\s-]*(?:hours?|days?|weeks?|months?)\b(?P<notice>'?s?'?\s(?:of\s)?notice\b)?", re.I)
_RESULT = re.compile(
    r"\b(?:cut|sav|reduc|improv|increas|decreas|lower|grew|short)\w*\s(?:[\w-]+\s){0,3}?(?:(?:by|from|to)\s)?$", re.I)
_EXPERIENCE_AFTER = re.compile(r"\s(?:[\w-]+\s){0,4}?experience\b", re.I)
_PAY = re.compile(
    r"\b(?:salary|compensation|pay|package|CTC)(?: expectations?| range)?(?::| is| are| of| around| from)?\s$", re.I)
_PAY_HOPED = re.compile(r"\b(?:expect\w*|looking for|seek\w*|desired|require\w*|asking)\b", re.I)
_PLACE = re.compile(r"\b(?:live|living|based|located|commute(?: is| of)?)(?: about| only| just| within| under)?\s$", re.I)
_DISTANCE = re.compile(r"[\d.\s-]*(?:km|kilomet(?:er|re)s?|mi|miles?|min|mins|minutes?|hours?)\b(?P<away>\s(?:away\b|from (?:your|the) office\b))?", re.I)
_SMALL_GROUPS = re.compile(r"\s(?:[\w-]+\s){0,2}?(?:teams|departments|stakeholders)\b", re.I)
_ALL_IN = re.compile(r"\b(?:give|giving|gave|am|be)\s$|'m\s$", re.I)
_ALL_IN_AFTER = re.compile(r"\s(?:remote|committed|dedicated|honest|sure|confident|every|effort)", re.I)
_OVER = re.compile(r"(?:\bover|\bmore than|\bat least|\bexceeding|\bupwards of|\babove)\s(?:a\s)?$", re.I)
_ABOUT = re.compile(r"(?:\babout|\baround|\bnearly|\balmost|\bapproximately|\broughly|\bsome|~|\bless than"
                    r"|\bfewer than|\bunder)\s?(?:a\s)?$", re.I)


class _Number(NamedTuple):
    start: int
    end: int
    text: str
    kind: str  # percent, money, years, months, times or plain
    value: float
    currency: str
    hedge: str  # "over", "about" or ""
    spelled: bool


def _value(text: str) -> float:
    if text[0].isdigit():
        return float(text.replace(",", ""))
    return float(sum(_WORDS[word] for word in re.split(r"[- ]", text.casefold())))


def _numbers(text: str) -> list[_Number]:
    found: list[_Number] = []
    for match in _NUMBER.finditer(text):
        part = match.groupdict()
        scale = part["letter"] or part["scale"] or part["decade"]
        value = _value(part["value"]) * (_SCALES[scale.casefold()] if scale else 1)
        money = (part["before"] or part["after"] or "").strip(" .").casefold()
        currency = _CURRENCIES.get(money) or _CURRENCIES.get(money.rstrip("s")) or money
        kind = next((name for name in ("percent", "years", "months", "times") if part[name]), "plain")
        if part["decade"]:
            kind = "years"
        elif currency:
            kind = "money"
        before = text[max(0, match.start() - 20):match.start()]
        hedge = "over" if part["plus"] or _OVER.search(before) else "about" if _ABOUT.search(before) else ""
        number = _Number(match.start(), match.end(), match.group().strip(), kind, value, currency, hedge,
                         not part["value"][0].isdigit())
        # "8 to 10 years": the first number has the second one's unit.
        if found and found[-1].kind == "plain" and kind != "plain" and (
            re.fullmatch(r"\s?(?:-|to|or)\s?", text[found[-1].end:number.start], re.I)
        ):
            found[-1] = found[-1]._replace(kind=kind, currency=currency)
        found.append(number)
    return found


def _blank(match: re.Match[str]) -> str:
    return " " * len(match.group())


class Facts:
    """Numbers, dates and skills stated in one text."""

    def __init__(self, text: str, today: int | None = None) -> None:
        today = today or date.today().year
        self.text = text = text[:_MAX_SOURCE_CHARS].translate(_PLAIN)
        self.years = {int(year) for year in re.findall(rf"(?<!\d){_YEAR}(?!\d)", text)}
        self.months = {_month_year(match) for match in _MONTH_YEAR.finditer(text)}
        spans = []
        for line in text.splitlines():
            studied = bool(_EDUCATION.search(line))
            for start, end, since in _RANGE.findall(line):
                first = int(start or since)
                last = today if since or end[0].isalpha() else int(end) if len(end) == 4 else first // 100 * 100 + int(end)
                self.years.add(last)
                if first <= last <= today and not studied:
                    spans.append((first, last))
        self.numbers = _numbers(_NOISE.sub(_blank, text))
        self.multiples = {_MULTIPLES[match[1].casefold()] for match in _MULTIPLIED.finditer(text)}
        # Time worked: each job, and all jobs together without counting overlaps.
        worked, reached = 0, 0
        lengths = set()
        for first, last in sorted(spans):
            lengths.add(last - first)
            worked += max(0, last - max(first, reached))
            reached = max(reached, last)
        # 2019 to 2023 may be a little under four years.
        self.worked = {float(years - less) for years in lengths | {worked} for less in (0, 1) if years > less}

    @cached_property
    def skills(self) -> set[str]:
        return _skills(self.text)

    def supports(self, number: _Number) -> bool:
        if number.kind == "months" and _close(number, {years * 12 for years in self.worked}, slack=11):
            return True
        if number.kind == "years" and _close(number, self.worked):
            return True
        if number.kind == "times" and any(isclose(number.value, value) for value in self.multiples):
            return True
        # A CV may give the amount without its currency.
        return _close(number, {
            item.value for item in self.numbers
            if (item.kind, item.currency) == (number.kind, number.currency)
            or (number.kind == "money" and item.kind == "plain")
        })

    def supports_multiple(self, value: int) -> bool:
        return value in self.multiples or any(
            (item.kind == "times" and item.value == value)
            or (item.kind == "percent" and item.value in (value * 100, value * 100 - 100))
            for item in self.numbers
        )


def _close(number: _Number, values: set[float], slack: float = 0) -> bool:
    for value in values:
        if isclose(number.value, value) or abs(number.value - value) <= slack:
            return True
        if number.hedge == "over" and number.value <= value <= max(number.value * 1.3, number.value + 1):
            return True
        if number.hedge == "about" and abs(value - number.value) <= value * 0.1:
            return True
    return False


def _month_year(match: re.Match[str]) -> tuple[int, int]:
    if match[1]:
        return _MONTHS.index(match[1][:3].casefold()) + 1, int(match[2])
    return int(match[3]), int(match[4])


# ---- who is a sentence about? ---------------------------------------------

_COMPANY, _TITLE = "\x01", "\x02"  # fill characters that hide the job's own names
_CUE = re.compile(
    r"\b(?P<own>(?-i:I)|my|me|mine|we|our)\b|\b(?:you|yours?|(?:this|the|that) (?:role|position|job|posting"
    r"|opportunity|vacancy|opening|advert|listing)|a (?:company|role|position) (?:that|which|where|with))\b"
    rf"|{_COMPANY}+", re.I)
_NOTES_CUE = re.compile(
    r"\b(?P<own>(?:you|(?-i:I))(?:'ve|\s(?:have|hold|led|built|used?|ran|managed|worked|grew))"
    r"|(?:your|my) (?:experience|background|work|time))\b"
    rf"|\b(?:they|the employer|(?:this|the) (?:role|job|position|posting))\b|{_COMPANY}+", re.I)
# "bring your team 8 years": the employer only receives the claim.
_GIVEN = re.compile(
    r"\b(bring(?:ing)?|offer(?:ing)?|give|giving|provide|contribut(?:e|ing)|add)\s(?:to\s)?"
    rf"(?:you|your(?: [\w-]+){{1,2}}|{_COMPANY}+)(?!\w)", re.I)
_NEGATED = re.compile(
    r"(?:\bnot|\bnever|n't|\bcannot)\s(?!only)(?:\w+\s){0,2}?(?:used?|using|work\w*|have|had|claim|run|know|touched|listed"
    r"|proficient|expert|familiar|fluent|certified|hold)\b|\bno\s(?:\w+\s){0,3}?(?:experience|background|exposure)\b"
    r"|\b(?:rather than|instead of)\s$|\bwithout\b|\black(?:ing)?\b|\bnew to\b|\bnot(?: yet)?\s$", re.I)
_NEGATED_AFTER = re.compile(r"\s(?:is|are|was)(?:\snot|n't)\b", re.I)
_WISHED = re.compile(
    r"\b(?:excited|eager|keen|interested|thrilled|drawn|admire|noticed|learn|curious|applying|apply for"
    r"|(?:saw|read|see|understand) (?:that|about)|(?:hope|want|wish|plan|chance|opportunity|like|love|ready|happy|willing|prepared) to|am learning"
    r"|look(?:ing)? forward|working towards?|studying for|preparing for|eligible for|obtain)\b", re.I)
_BROUGHT = re.compile(r"\b(?:bring|apply|offer|contribut|shar|add|leverag|us(?:e|ing) my)(?:e|ing)?\b(?! for)", re.I)
_ROLE_BEFORE = re.compile(r"\b(?:the|this|that|an?)\s(?:[\w-]+\s){0,2}$", re.I)
_ROLE_AFTER = re.compile(r"\s(?:[\w-]+\s){0,2}?(?:role|position|job|opening|vacancy|posting)\b", re.I)
_OWN_USE_AFTER = re.compile(
    r"[^.;]{0,60}?\bI(?:'ve|\s(?:have|use|used|know|ran|run|built|work|worked))\b(?!\s(?:not|never|yet to))")
# "With strong Kubernetes skills, I ...": the subject comes after the claim.
_OWN_LEAD = re.compile(
    r"(?:having|as an?|fluent|certified|(?:with|as|through|strong|solid|deep|extensive|proven|my)\b[^.;]{0,120}?\b(?:experience|skills?|expertise"
    r"|knowledge|background))\b", re.I)
_THEN_OWN_USE = re.compile(
    r",?\s(?:which|that|something|(?:a |the )?(?:tools?|stack|platform|technolog\w+))\s"
    r"I(?:'ve|\s(?:have|use|used|know|ran|run|built|work|worked))\b(?!\s(?:not|never|yet to))")


def _about_candidate(text: str, start: int, end: int, notes: bool) -> bool | None:
    """Whether the words at start:end are claimed by the candidate; None if unclear."""
    before, after = text[max(0, start - 300):start], text[end:end + 200]
    if _NEGATED_AFTER.match(after):
        return False
    if _THEN_OWN_USE.match(after):
        return True
    before = _GIVEN.sub(r"\1", before)
    pattern = _NOTES_CUE if notes else _CUE
    cue = None
    for cue in pattern.finditer(before):
        pass
    if cue is None:
        if _OWN_USE_AFTER.match(after):
            return True
        following = pattern.search(after)
        if following is None:
            return None
        return (True if _OWN_LEAD.match(text) else None) if following["own"] else False
    if not cue["own"]:
        return False
    between = before[cue.end():]
    if _NEGATED.search(between) or (_WISHED.search(between) and not _BROUGHT.search(between)):
        return False
    return not (_ROLE_BEFORE.search(between) and _ROLE_AFTER.match(after))


# ---- employers ------------------------------------------------------------

_WORD = r"[^\W\d_a-z][\w.&-]{0,80}"
_NAME = rf"{_WORD}(?:\s(?:{_WORD}|&|and(?=\s[A-Z])|of(?=\s[A-Z]))){{0,5}}"
_ROLE = (r"(?:engineer|developer|manager|analyst|designer|consultant|executive|director|lead|specialist|associate"
         r"|assistant|intern|officer|architect|administrator|representative|coordinator|head|scientist|accountant"
         r"|teacher|nurse|recruiter|writer|supervisor|technician)")
_EMPLOYER = re.compile(
    rf"(?:(?i:\b(?:work(?:ed|ing)?|interned|consulted)\s(?:\w+\s){{0,2}}?(?:at|for)|\bemployed\s(?:at|by)"
    rf"|\b(?:time|tenure|stint|internship|role|position|job|years|months|{_ROLE})\sat)\s(?P<at>{_NAME})"
    rf"|(?:^|,\s|\b[Ww]hile\s)[Aa]t\s(?P<start>{_NAME}),?\s(?=(?:I|my|we)\b(?!'d|'ll|\s(?:would|will|can|could|hope|want)\b))"
    rf"|\b(?i:joined)\s(?P<joined>{_NAME})\sas\b)")
# "At Initech, I ...": the sentence itself says who worked there.
_AT_FIRST = re.compile(r"(?:^|,\s|\b[Ww]hile\s)[Aa]t\s$")
# "for European companies", "at Senior level": a description, not a name.
_DESCRIBES = re.compile(
    r"\s(?:\d|(?:[a-z-]+\s)?(?:companies|clients?|customers?|startups?|start-ups?|firms?|agenc(?:y|ies)|brands?|teams?"
    r"|projects?|products?|levels?|markets?|users?|organi[sz]ations?)\b)")
_LEGAL = re.compile(r"\b(?:Ltd|Limited|Inc|LLC|LLP|GmbH|Corp|Corporation|Pvt|PLC)\b")
_NOT_A_NAME = re.compile(
    rf"\b(?:{_ROLE}|team|department|division|remote|hybrid|on-?site|contract|freelance|full-time|part-time|permanent"
    rf"|temporary|{_MONTH})(?!\w)", re.I)
# Words many organisations share, which identify none of them.
_GENERIC = set("the a an and of new state national first global united american royal international bank university "
               "college school institute company group home work senior junior mid staff principal".split())


class _Known:
    """Text that shows what is true. Each question is answered once, as the text can be long."""

    def __init__(self, text: str) -> None:
        self.text = text
        self._answers: dict[Any, bool] = {}

    def shows(self, pattern: re.Pattern[str]) -> bool:
        if pattern not in self._answers:
            self._answers[pattern] = bool(pattern.search(self.text))
        return self._answers[pattern]

    def names(self, employer: str) -> bool:
        if employer not in self._answers:
            self._answers[employer] = _known_employer(employer, self.text)
        return self._answers[employer]

    @cached_property
    def certificates(self) -> list[str]:
        return _certificate_lines(self.text)


def _known_employer(name: str, known: str) -> bool:
    """Whether ``known`` names this company, perhaps shortened or by its initials."""
    words = re.findall(r"\w+", name.casefold())
    distinct = [word for word in words if word not in _GENERIC]
    if not distinct or re.search(rf"\b{re.escape(distinct[0])}\b", known, re.I):
        return True
    if "".join(words) in re.sub(r"\W", "", known.casefold()):
        return True
    if len(words) == 1 and name.isupper():
        return bool(re.search(r"\b" + r"\w*\W+(?:of\s|and\s)?".join(words[0]), known, re.I))
    return len(words) > 1 and bool(re.search(rf"\b{''.join(word[0] for word in words).upper()}\b", known))


def _employers(text: str, heading: bool, known: _Known) -> list[tuple[int, int, str]]:
    """Return employers named in one sentence, or in a dated CV heading, that are unknown."""
    found = []
    for match in _EMPLOYER.finditer(text):
        group = match.lastgroup or "at"
        if _DESCRIBES.match(text, match.end(group)):
            continue
        start = match.start(group)
        for name in match[group].split(" and "):
            end = start + len(name)
            name = name[:_MAX_NAME].rstrip(".&- ")
            if not known.names(name):
                found.append((start, end, name))
            start = end + 5
    if not heading or not _RANGE.search(text) or _COMPANY in text or not (
        re.search(rf"\b{_ROLE}\b", text, re.I) or _LEGAL.search(text)
    ):
        return found
    names = []
    for part in re.finditer(r"(?:(?!\s-\s)[^,|()\u00b7\u2022])+", _RANGE.sub(_blank, text)):
        name = part.group().strip(" -")
        if re.fullmatch(_NAME, name) and not _NOT_A_NAME.search(name):
            names.append((part.start() + part.group().index(name), name[:_MAX_NAME]))
    # One known name is enough: the others may be a place or a department.
    if names and not any(known.names(name) for _, name in names):
        start, name = names[0]
        found.append((start, start + len(name), name))
    return found


# ---- degrees, certificates, clearances and languages ----------------------

_BACHELOR = r"\b(?:B\.?Sc|B\.?Tech|B\.?Com|B\.?Eng|BBA|BCA|LLB)\b"
_MASTER = r"\b(?:M\.?Sc|M\.?Tech|M\.?Com|M\.?Eng|MCA|LL\.M)\b"
_MASTER_SHOWN = (rf"(?i:\bmaster'?s?\sdegree|\bmaster's|\bmasters in|postgrad|{_MASTER})|(?i:\bmaster) of [A-Z]|\bMBA\b"
                 r"|\bM\.[AS]\b|(?<!, )\bM[AS]\b(?= in\b| degree|[^\n]*(?i:universit|college))(?! (?:Office|Excel|Word|SQL|Teams))"
                 r"|(?i:universit|college)[^\n]*(?<!, )\bM[AS]\b")
_DOCTOR_SHOWN = r"(?i:doctorate|doctoral|\bdoctor of|\bPh\.?D)"
# (claimed in the draft, shown in the CV)
_DEGREES = [
    (re.compile(rf"\b[Bb]achelor'?s?(?:'s)?\sdegree|\b[Bb]achelor's\b|\bBachelor of (?=[A-Z])|{_BACHELOR}"),
     re.compile(rf"(?i:bachelor|{_BACHELOR}|undergrad|graduat|(?<!360 )\bdegree\b(?! of)|universit|college)"
                rf"|\bB\.?[AES]\b|{_MASTER_SHOWN}|{_DOCTOR_SHOWN}")),
    (re.compile(rf"\b[Mm]aster'?s?\sdegree|\b[Mm]aster's\b|\bMaster of (?=[A-Z])|{_MASTER}"),
     re.compile(rf"{_MASTER_SHOWN}|{_DOCTOR_SHOWN}")),
    (re.compile(r"\b[Dd]octorate|\b[Dd]octoral degree"), re.compile(_DOCTOR_SHOWN)),
]
_SCHOOL = re.compile(
    rf"\b(?i:graduated? from|studied at|degree from)\s(?:the\s)?(?P<name>{_NAME})")
_CERTIFICATE = re.compile(
    rf"(?P<first>(?:\b[A-Z][\w+#.-]{{0,40}}\s){{1,4}})[Cc]ertifi(?:ed|cation|cate)\b"
    rf"|\b[Cc]ertified\s(?:in\s|as\s(?:an?\s)?|an?\s)?(?P<last>{_NAME}|[a-z]+)")
_NOT_IN_CERTIFICATE = {"I", "As", "A", "An", "My", "The", "Am", "With", "And"}
_CERTIFIED_THING = re.compile(
    r"\s(?:company|supplier|vendor|partner|product|facility|plant|factory|lab|organi[sz]ation|process|system)s?\b", re.I)
_CERTIFICATE_SHOWN = re.compile(r"certif|licen[cs]e|accredit|chartered|\b(?:CPA|CFA|PMP|CISSP|ACCA|CCNA|CSM|CA)\b", re.I)
_CERTIFICATES_HEADING = re.compile(r"\W*(?:[\w&]+\s){0,3}?certifi(?:cations|cates)(?:\s[\w&]+){0,3}\W*", re.I)
_OTHER_HEADING = re.compile(
    r"\W*(?:[\w&]+\s){0,2}?(?:skills|experience|education|projects?|languages?|interests|summary|employment|history"
    r"|references|awards|tools)\W*", re.I)
_CLEARANCE_SHOWN = re.compile(r"\b(?:SC|DV|security)[- ]cleared\b|\bclearance:", re.I)
_CLEARANCE = re.compile(r"\b(?:(?:security|SC|DV|TS/SCI|top secret|secret)\s){1,3}clearance\b", re.I)
_LANGUAGES = ("Arabic|Bengali|Cantonese|Chinese|Czech|Danish|Dutch|Farsi|Filipino|Finnish|French|German|Greek|Gujarati"
              "|Hebrew|Hindi|Hungarian|Indonesian|Italian|Japanese|Kannada|Korean|Malay|Malayalam|Mandarin|Marathi"
              "|Norwegian|Persian|Polish|Portuguese|Punjabi|Romanian|Russian|Spanish|Swahili|Swedish|Tagalog|Tamil"
              "|Telugu|Thai|Turkish|Ukrainian|Urdu|Vietnamese")
_SAME_LANGUAGE = {"Mandarin": "Chinese", "Chinese": "Mandarin|Cantonese", "Farsi": "Persian", "Persian": "Farsi",
                  "Filipino": "Tagalog", "Tagalog": "Filipino"}
_FLUENCY = r"fluent|fluently|fluency|proficient|proficiency|native|bilingual|conversational"
_SPOKEN = re.compile(
    rf"\b(?i:{_FLUENCY}|speak|languages?:)(?P<list>(?:[\s,&/]{{1,3}}(?:(?i:and|or|both|in|basic|good|{_FLUENCY})"
    rf"|English|{_LANGUAGES})\b){{1,20}})"
    rf"|\b(?P<one>{_LANGUAGES})\s(?:\((?i:{_FLUENCY}|[ABC][12])|(?i:speaker|proficiency|fluency)\b)")


def _certificate_lines(known: str) -> list[str]:
    """CV lines about certificates: those that say so, and those listed under such a heading."""
    lines, listed = [], 0
    for line in known.splitlines():
        if _CERTIFICATES_HEADING.fullmatch(line):
            listed = 8
            lines.append(line)
        elif _OTHER_HEADING.fullmatch(line):
            listed = 0
        elif line.strip():
            if listed or _CERTIFICATE_SHOWN.search(line):
                lines.append(line)
            listed = max(0, listed - 1)
    return lines


def _credentials(text: str, known: _Known) -> list[tuple[int, int, str, str]]:
    """Return (start, end, type, wording) for each credential the CV does not show."""
    found = []
    for claim, shown in _DEGREES:
        match = claim.search(text)
        if match and not known.shows(shown):
            found.append((*match.span(), "education", match.group()))
    for match in _SCHOOL.finditer(text):
        name = match["name"][:_MAX_NAME].rstrip(".&- ")
        if not known.names(name):
            found.append((match.start("name"), match.end("name"), "education", name))
    for match in _CERTIFICATE.finditer(text):
        if _CERTIFIED_THING.match(text, match.end()) or _CERTIFIED_THING.match(f" {match['last']}"):
            continue
        words = [word for word in re.finditer(r"\S+", match["first"] or "") if word.group() not in _NOT_IN_CERTIFICATE]
        if match["first"] and not words:
            continue
        start = match.start("first") + words[0].start() if words else match.start()
        name = (" ".join(word.group() for word in words) or match["last"])[:_MAX_NAME].rstrip(".&- ")
        wording = text[start:match.end()][:_MAX_NAME + 20].rstrip(". ")
        initials = "".join(re.findall(r"\b[A-Z]", wording))
        if len(initials) > 2 and re.search(rf"\b{initials}\b", known.text):  # "CKA"
            continue
        # A trade in small letters may be worded differently in the CV.
        if not any(not name[0].isupper() or _known_employer(name, line) for line in known.certificates):
            found.append((start, match.end(), "certificate", wording))
    if not (known.shows(_CLEARANCE) or known.shows(_CLEARANCE_SHOWN)):
        found += [(*match.span(), "clearance", match.group()) for match in _CLEARANCE.finditer(text)]
    for match in _SPOKEN.finditer(text):
        group = "list" if match["list"] else "one"
        if _DESCRIBES.match(text, match.end(group)):
            continue
        for language in re.finditer(_LANGUAGES, match[group]):
            names = "|".join(filter(None, (language.group(), _SAME_LANGUAGE.get(language.group()))))
            if not known.shows(re.compile(rf"\b(?:{names})\b", re.I)):
                start = match.start(group) + language.start()
                found.append((start, start + len(language.group()), "language", language.group()))
    return found


# ---- reading the draft ----------------------------------------------------

_BULLET = re.compile(r"^\s*(?:[-*\u2022\u00b7]+|#+|\d{1,2}[.)])\s+")
_GREETING = re.compile(r"^\s*(?:dear|hello|hi|to whom|greetings)\b", re.I | re.M)
_ACTION = re.compile(r"(?:[A-Z]\w+ed|Built|Led|Ran|Wrote|Grew|Won|Set|Drove|Made)\b")


def _sentences(draft: str) -> list[tuple[str, bool]]:
    """Split into (sentence, is a list item), joining lines wrapped mid-sentence."""
    blocks: list[tuple[str, bool]] = []
    open_line = False
    for line in draft.translate(_PLAIN).splitlines():
        bullet = _BULLET.match(line)
        text = " ".join(line[bullet.end() if bullet else 0:].split())
        if text and open_line and not bullet:
            blocks[-1] = (f"{blocks[-1][0]} {text}", blocks[-1][1])
        elif text:
            blocks.append((text, bool(bullet)))
        open_line = bool(text) and (text[-1].islower() or (len(text) >= 60 and text[-1] not in ".!?:"))
    # A longer one is no sentence; cutting it keeps each step of the check short.
    return [
        (sentence[start:start + _MAX_SENTENCE], listed) for text, listed in blocks
        for sentence in re.split(r"(?<=[.!?])\s+(?=[^a-z])", text) if not sentence.endswith("?")
        for start in range(0, len(sentence), _MAX_SENTENCE)
    ]


def _hide(text: str, name: Any, fill: str) -> str:
    name = " ".join(str(name or "").translate(_PLAIN).split())
    if not name:
        return text
    return re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", lambda match: fill * len(match.group()), text, flags=re.I)


def _quote(sentence: str, start: int) -> str:
    if len(sentence) <= _QUOTE_CHARS:
        return sentence
    size = _QUOTE_CHARS - 2
    first = min(max(0, start - size // 2), len(sentence) - size)
    return ("…" if first else "") + sentence[first:first + size] + ("…" if first + size < len(sentence) else "")


def _is_harmless(text: str, number: _Number, skill_ends: set[int]) -> bool:
    before, after = text[max(0, number.start - 30):number.start], text[number.end:number.end + 60]
    longer = text[max(0, number.start - 60):number.start]
    if not (_RESULT.search(longer) or _EXPERIENCE_AFTER.match(after)):
        span, distance = _TIME_SPAN.match(text, number.start), _DISTANCE.match(text, number.start)
        if (span and (span["notice"] or _START.search(longer))) or (
            distance and (distance["away"] or _PLACE.search(longer))
        ):
            return True
        if number.kind in ("money", "plain") and _PAY.search(longer) and _PAY_HOPED.search(f"{longer} {after}"):
            return True
    if number.kind == "percent":
        return number.value == 100 and bool(_ALL_IN.search(before) or _ALL_IN_AFTER.match(after))
    if number.kind != "plain":
        return False
    if number.spelled and not _COUNTED.match(after) and not re.search(r"\bteam of $", before, re.I):
        return True
    return (
        number.value == 1
        or (number.value <= 5 and re.search(r"\b(?:with|across)\s$", before) and bool(_SMALL_GROUPS.match(after)))
        or bool(_NOT_A_COUNT.match(after)) or bool(_LABEL.search(before))
        or number.start - len(before) + len(before.rstrip()) in skill_ends  # "Python 3.11"
    )


def unsupported_claims(
    draft: str, cv_text: str | Facts, *, job: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None, kind: str = "", today: int | None = None,
    ends: float | None = None,
) -> list[dict[str, str]] | None:
    """List facts the draft states about the candidate that the CV does not show.

    ``profile`` is what the user confirmed, and counts as well as the CV. Each
    item has a ``type`` (experience, number, date, employer, education, certificate,
    clearance, language or skill), a ``message`` for
    the user and the ``quote`` it is about. To check several drafts, read the
    CV once with ``Facts(cv_text)`` and pass that. Returns None, not a part of the
    list, when the ``monotonic`` time reaches ``ends``.
    """
    job, profile = job or {}, profile or {}
    today = today or date.today().year
    cv = cv_text if isinstance(cv_text, Facts) else Facts(cv_text, today)
    posting = Facts(f"{job.get('title') or ''}\n{job.get('description') or ''}", today)
    confirmed = "\n".join(str(skill) for skill in profile.get("confirmed_skills") or [])
    # A listed skill is a skill however it is written, so "go" and "excel" count here.
    skills = cv.skills | _skills(confirmed) | _skills(confirmed.title())
    years = profile.get("experience_years")
    if years:
        cv.worked.add(float(years))
    notes = kind == "interview_notes"
    known = _Known(f"{cv.text}\n{confirmed}")
    employers = _Known(f"{known.text}\n{job.get('company') or ''}")
    letter = kind == "cover_letter" or bool(_GREETING.search(draft))
    items: dict[str, dict[str, str]] = {}

    for sentence, listed in _sentences(draft):
        if len(items) >= _MAX_ITEMS:
            break
        if ends is not None and monotonic() >= ends:
            return None
        text = sentence
        if len(str(job.get("title") or "").split()) > 1:
            text = _hide(text, job["title"], _TITLE)
        text = _hide(text, job.get("company"), _COMPANY)
        text = _NOISE.sub(_blank, text)

        def report(type_: str, message: str, start: int) -> None:
            items.setdefault(message, {"type": type_, "message": message, "quote": _quote(sentence, start)})

        def claimed(start: int, end: int, in_posting: bool) -> bool:
            answer = _about_candidate(text, start, end, notes)
            return answer if answer is not None else not (notes or in_posting)

        named = list(_SKILL.finditer(text))
        skill_ends = {match.end() for match in named}
        dated: set[int] = set()
        for match in _MONTH_YEAR.finditer(text):
            month, year = _month_year(match)
            dated.update(range(match.start(), match.end()))
            if year not in cv.years:
                dated.difference_update(range(match.end() - 4, match.end()))
            elif any(item[1] == year for item in cv.months) and (month, year) not in cv.months and claimed(
                match.start(), match.end(), (month, year) in posting.months
            ):
                report("date", f'The date "{match.group()}" is not in your CV.', match.start())
        for number in _numbers(text):
            if number.start in dated:
                continue
            is_year = re.fullmatch(_YEAR, number.text) and not number.hedge and not _COUNTED.match(text, number.end)
            if is_year:
                year = int(number.value)
                # The current year dates the letter, and a later one is a plan.
                if year not in cv.years and year < today and claimed(
                    number.start, number.end, year in posting.years
                ):
                    report("date", f'The date "{number.text}" is not in your CV.', number.start)
            elif not (
                cv.supports(number) or _is_harmless(text, number, skill_ends)
            ) and claimed(number.start, number.end, posting.supports(number)):
                if number.kind in ("years", "months"):
                    report("experience", f'"{number.text}" does not match your CV.', number.start)
                else:
                    report("number", f'"{number.text}" is not in your CV.', number.start)
        for match in _MULTIPLIED.finditer(text):
            if not cv.supports_multiple(_MULTIPLES[match[1].casefold()]) and claimed(*match.span(), False):
                report("number", f'"{match.group()}" is not in your CV.', match.start())
        # A letter may mention a skill or company without claiming it; a CV line may not.
        unclear = letter and not listed and not _ACTION.match(text)
        for start, end, name in _employers(text, not (letter or notes), employers):
            if claimed(start, end, unclear and not _AT_FIRST.search(text[:start])):
                report("employer", f'"{name}" is not in your CV.', start)
        for start, end, type_, wording in _credentials(text, known):
            if claimed(start, end, unclear):
                report(type_, f'"{wording}" is not in your CV.', start)
        for match in named:
            name = _SKILL_NAMES[match.lastindex - 1]
            if name not in skills and claimed(*match.span(), unclear):
                report("skill", f'"{name}" is not in your CV or your confirmed skills.', match.start())
    return list(items.values())[:_MAX_ITEMS]


Draft = tuple[str, dict[str, Any], str]  # content, job, kind


def _check_all(drafts: list[Draft | None], cv_text: str, profile: dict[str, Any]) -> list[list[dict[str, str]] | None]:
    ends = monotonic() + _MAX_SECONDS
    try:
        cv = Facts(cv_text)
    except Exception as exc:
        print(f"[user-draft-check] cv not read: {type(exc).__name__}", flush=True)
        return [None] * len(drafts)

    def check(draft: Draft | None) -> list[dict[str, str]] | None:
        if not draft or len(draft[0]) > _MAX_CHARS or monotonic() >= ends:
            return None
        try:
            return unsupported_claims(draft[0], cv, job=draft[1], profile=profile, kind=draft[2], ends=ends)
        except Exception as exc:
            # Only the type: a message can quote the draft.
            print(f"[user-draft-check] draft not checked: {type(exc).__name__}", flush=True)
            return None

    return [check(draft) for draft in drafts]


async def check_off_loop(
    workspace_id: str, drafts: list[Draft | None], cv_text: str, profile: dict[str, Any]
) -> list[list[dict[str, str]] | None]:
    """Check each draft in the small pool, one call at a time for each workspace.

    Call this with no database transaction open, since it may wait. ``None`` means
    not checked: it was passed in, the draft is too long or broke the check, or the
    time for one request is used up.
    """
    if not any(drafts):
        return [None] * len(drafts)

    async def take_turn() -> list[list[dict[str, str]] | None]:
        async with turn:
            return await asyncio.get_running_loop().run_in_executor(_workers, _check_all, drafts, cv_text, profile)

    turn = _turns.setdefault(workspace_id, asyncio.Lock())
    # A request that is given up leaves its thread running, so it keeps its turn too.
    return await asyncio.shield(take_turn())
