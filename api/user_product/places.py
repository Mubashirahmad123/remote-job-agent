"""Country names as job postings and users write them."""

from __future__ import annotations

import re
from typing import Any

WORLDWIDE = "Worldwide"

_COUNTRIES = """
Afghanistan|Albania|Algeria|Andorra|Angola|Argentina|Armenia|Australia|Austria|Azerbaijan|Bahamas|
Bahrain|Bangladesh|Barbados|Belarus|Belgium|Belize|Benin|Bhutan|Bolivia|Bosnia and Herzegovina|
Botswana|Brazil|Brunei|Bulgaria|Burkina Faso|Burundi|Cambodia|Cameroon|Canada|Cape Verde|Chad|Chile|
China|Colombia|Costa Rica|Croatia|Cuba|Cyprus|Czechia|Denmark|Dominican Republic|Ecuador|Egypt|
El Salvador|Estonia|Ethiopia|Fiji|Finland|France|Gabon|Gambia|Georgia|Germany|Ghana|Greece|Guatemala|
Guinea|Guyana|Haiti|Honduras|Hong Kong|Hungary|Iceland|India|Indonesia|Iran|Iraq|Ireland|Israel|Italy|
Ivory Coast|Jamaica|Japan|Jordan|Kazakhstan|Kenya|Kosovo|Kuwait|Kyrgyzstan|Laos|Latvia|Lebanon|
Lesotho|Liberia|Libya|Liechtenstein|Lithuania|Luxembourg|Madagascar|Malawi|Malaysia|Maldives|Mali|
Malta|Mauritania|Mauritius|Mexico|Moldova|Monaco|Mongolia|Montenegro|Morocco|Mozambique|Myanmar|
Namibia|Nepal|Netherlands|New Zealand|Nicaragua|Niger|Nigeria|North Macedonia|Norway|Oman|Pakistan|
Palestine|Panama|Papua New Guinea|Paraguay|Peru|Philippines|Poland|Portugal|Puerto Rico|Qatar|Romania|
Russia|Rwanda|Saudi Arabia|Senegal|Serbia|Seychelles|Sierra Leone|Singapore|Slovakia|Slovenia|Somalia|
South Africa|South Korea|Spain|Sri Lanka|Sudan|Suriname|Sweden|Switzerland|Syria|Taiwan|Tajikistan|
Tanzania|Thailand|Togo|Trinidad and Tobago|Tunisia|Turkey|Turkmenistan|Uganda|Ukraine|
United Arab Emirates|United Kingdom|United States|Uruguay|Uzbekistan|Venezuela|Vietnam|Yemen|Zambia|
Zimbabwe
"""
_KNOWN = {name.strip().casefold(): name.strip() for name in _COUNTRIES.split("|")}
_KNOWN.update({
    "us": "United States", "usa": "United States", "u.s.": "United States", "u.s.a.": "United States",
    "united states of america": "United States", "uk": "United Kingdom", "u.k.": "United Kingdom",
    "great britain": "United Kingdom", "uae": "United Arab Emirates", "czech republic": "Czechia",
    "korea, republic of": "South Korea", "türkiye": "Turkey", "holland": "Netherlands",
    "worldwide": WORLDWIDE, "anywhere": WORLDWIDE, "anywhere in the world": WORLDWIDE,
    "global": WORLDWIDE,
})


def country_name(text: str) -> str | None:
    """Return the standard name for a country or "Worldwide", else None."""
    cleaned = re.sub(r"\s+", " ", text).strip().casefold()
    cleaned = re.sub(r"^the | only$", "", cleaned)
    return _KNOWN.get(cleaned)


def stated_countries(value: Any) -> list[str] | None:
    """Split a posting's location into names; places that are not countries stay as written.

    Keeping "Europe" or "Memphis" lets the reader see it and stops the match from
    treating the list as complete.
    """
    parts = value if isinstance(value, list) else re.split(r"[,;/|]", value) if isinstance(value, str) else []
    names: list[str] = []
    for part in parts:
        text = re.sub(r"\s+", " ", part).strip() if isinstance(part, str) else ""
        if text:
            names.append(country_name(text) or text[:100])
    return list(dict.fromkeys(names))[:60] or None
