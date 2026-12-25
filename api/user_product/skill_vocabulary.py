"""Small, curated skill names per profession, found in posting text as whole words.

Precision matters more than coverage: a word with an everyday meaning ("go",
"excel", "spring", "express") is never searched for in a posting. It may still be
an alias, which only says that two spellings are the same skill.
"""

from __future__ import annotations

import re
from functools import lru_cache

# label: (other spellings to search for, aliases too ambiguous to search for).
# The label itself is searched for unless it is in _NOT_SEARCHED.
_Terms = dict[str, tuple[tuple[str, ...], tuple[str, ...]]]

_SOFTWARE: _Terms = {
    "Python": ((), ()),
    "JavaScript": ((), ("js",)),
    "TypeScript": ((), ("ts",)),
    "Java": ((), ()),
    "C#": ((), ()),
    "C++": ((), ()),
    ".NET": (("asp.net", ".net core", "dotnet"), ()),
    "Go": (("golang",), ()),
    "Rust": ((), ()),
    "PHP": ((), ()),
    "Kotlin": ((), ()),
    "Ruby on Rails": (("rails",), ()),
    "SQL": ((), ()),
    "React": (("react.js", "reactjs", "react developer", "react engineer"), ()),
    "React Native": ((), ()),
    "Angular": (("angularjs",), ()),
    "Vue.js": (("vue", "vuejs"), ()),
    "Next.js": (("nextjs",), ()),
    "Node.js": (("nodejs",), ("node",)),
    "Express.js": (("expressjs",), ("express",)),
    "NestJS": (("nest.js",), ()),
    "Tailwind CSS": (("tailwind",), ()),
    "Django": ((), ()),
    "FastAPI": ((), ()),
    "Flask": ((), ()),
    "Laravel": ((), ()),
    "Spring Boot": ((), ("spring",)),
    "PostgreSQL": (("postgres",), ("psql",)),
    "MySQL": ((), ()),
    "MongoDB": (("mongo",), ()),
    "Redis": ((), ()),
    "Elasticsearch": (("elastic search",), ()),
    "Kafka": (("apache kafka",), ()),
    "RabbitMQ": ((), ()),
    "Snowflake": ((), ()),
    "Apache Spark": (("pyspark",), ("spark",)),
    "GraphQL": ((), ()),
    "REST API": (("rest apis", "restful", "restful api", "restful apis"), ("rest",)),
    "Docker": ((), ()),
    "Kubernetes": (("k8s",), ()),
    "Terraform": ((), ()),
    "Ansible": ((), ()),
    "Jenkins": ((), ()),
    "GitHub Actions": ((), ()),
    "CI/CD": ((), ("ci", "cicd")),
    "AWS": (("amazon web services",), ()),
    "Azure": (("microsoft azure",), ()),
    "Google Cloud": (("google cloud platform", "gcp"), ()),
    "Linux": ((), ()),
    "PyTorch": ((), ()),
    "TensorFlow": ((), ()),
    "Selenium": ((), ()),
    "Playwright": ((), ()),
    "Figma": ((), ()),
}

_SHARED_BUSINESS: _Terms = {
    "Microsoft Excel": (("ms excel",), ("excel",)),
    "Salesforce": (("sfdc",), ()),
    "HubSpot": ((), ()),
    "Market research": ((), ()),
    "CRM": (("customer relationship management",), ()),
}

_MARKETING: _Terms = {
    **_SHARED_BUSINESS,
    "SEO": (("search engine optimization", "search engine optimisation"), ()),
    "SEM": (("search engine marketing",), ()),
    "PPC": (("pay-per-click", "pay per click"), ()),
    "Google Analytics": (("ga4", "google analytics 4"), ()),
    "Google Ads": (("google adwords", "adwords"), ()),
    "Google Tag Manager": ((), ()),
    "Google Search Console": ((), ()),
    "Looker Studio": (("google data studio",), ()),
    "Meta Ads": (("facebook ads",), ()),
    "LinkedIn Ads": ((), ()),
    "Content marketing": ((), ()),
    "Email marketing": (("e-mail marketing",), ()),
    "Social media marketing": ((), ("smm",)),
    "Influencer marketing": ((), ()),
    "Affiliate marketing": ((), ()),
    "Marketing automation": ((), ()),
    "Copywriting": ((), ()),
    "A/B testing": (("ab testing", "a/b tests", "split testing"), ()),
    "Mailchimp": ((), ()),
    "Marketo": ((), ()),
    "Klaviyo": ((), ()),
    "WordPress": ((), ()),
    "Semrush": ((), ()),
    "Ahrefs": ((), ()),
    "Canva": ((), ()),
    "Figma": ((), ()),
    "Adobe Photoshop": (("photoshop",), ()),
}

_SALES: _Terms = {
    **_SHARED_BUSINESS,
    "Lead generation": (("lead gen",), ()),
    "Cold calling": (("cold calls", "cold-calling"), ()),
    "Prospecting": (("sales prospecting",), ()),
    "Account management": ((), ()),
    "Pipeline management": (("sales pipeline management",), ()),
    "Sales forecasting": ((), ()),
    "Negotiation": (("negotiation skills", "contract negotiation"), ("negotiating",)),
    "Upselling": (("up-selling",), ()),
    "Cross-selling": (("cross selling",), ()),
    "Solution selling": ((), ()),
    "Consultative selling": ((), ()),
    "MEDDIC": (("meddpicc",), ()),
    "LinkedIn Sales Navigator": (("sales navigator",), ()),
    "Salesloft": ((), ()),
    "ZoomInfo": ((), ()),
    "Pipedrive": ((), ()),
    "Zoho CRM": (("zoho",), ()),
}

_VOCABULARY = {"software_it": _SOFTWARE, "marketing": _MARKETING, "sales": _SALES}
_NOT_SEARCHED = {"Go", "Negotiation", "Rust"}

# "React" is also a verb. It counts when capitalised inside a sentence.
_REACT = (
    r"(?:(?<=[\w,&:] )|(?<=[(/]))(?-i:React)"
    r"(?! (?:to|quickly|fast|promptly|swiftly|calmly|appropriately)\b)"
)
_RULED_OUT_BEFORE = r"(?<!\bno )(?<!\bnot )(?<!\bwithout )"
_RULED_OUT_AFTER = r"(?! (?:is |are )?not (?:required|needed|necessary)\b)"
_LINK_MARKS = ("://", "www.", "@")


@lru_cache(maxsize=None)
def _labels(profession: str) -> dict[str, str]:
    """Map every folded spelling to its label."""
    return {
        spelling.casefold(): label
        for label, (searched, aliases) in _VOCABULARY.get(profession, {}).items()
        for spelling in (label, *searched, *aliases)
    }


@lru_cache(maxsize=None)
def _patterns(profession: str, aliases: bool) -> dict[str, re.Pattern[str]]:
    """Return one whole-word pattern for each folded spelling."""
    if aliases:
        return {
            term: re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
            for term in _labels(profession)
        }
    terms = {
        term.casefold(): _REACT if term == "React" else re.escape(term)
        for label, (searched, _) in _VOCABULARY[profession].items()
        for term in (label, *searched)
        if term not in _NOT_SEARCHED
    }
    return {
        term: re.compile(
            rf"(?<!\w){_RULED_OUT_BEFORE}{pattern}(?!\w){_RULED_OUT_AFTER}", re.IGNORECASE
        )
        for term, pattern in terms.items()
    }


def skill_label(skill: str, profession: str) -> str:
    """Return the shared label of a known skill, or the folded text of another one."""
    folded = " ".join(skill.split()).casefold()
    return _labels(profession).get(folded, folded)


def known_skills(text: str, profession: str, *, aliases: bool = False) -> list[str]:
    """Return labels of the known skills written in the text, in reading order.

    ``aliases`` also accepts the ambiguous spellings. Use it only for text that
    is a list of skills, such as the user's own profile.
    """
    if profession not in _VOCABULARY:
        return []
    clean = " ".join(
        word for word in text.split() if not any(mark in word.lower() for mark in _LINK_MARKS)
    )
    folded = clean.casefold()
    # The substring check skips almost every pattern, which keeps long lists fast.
    spans = [
        (match.start(), -match.end(), term)
        for term, pattern in _patterns(profession, aliases).items() if term in folded
        for match in pattern.finditer(clean)
    ]
    labels = _labels(profession)
    found: dict[str, None] = {}
    reached = 0
    # The longest name at a position wins: "React Native" is not also "React".
    for start, negative_end, term in sorted(spans):
        if start >= reached:
            found[labels[term]] = None
            reached = -negative_end
    return list(found)
