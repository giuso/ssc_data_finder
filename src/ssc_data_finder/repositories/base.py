"""Shared pieces for the repository searches: the Dataset record, HTTP with retries, text matching."""
from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field

import requests

from ssc_data_finder import organisms, techniques as techniques_mod
from ssc_data_finder.query import last_initials, split_authors

# Some EBI services (Expression Atlas) refuse clients that don't look like a browser.
USER_AGENT = "Mozilla/5.0 (compatible; ssc-data-finder; +https://github.com/giuso/ssc_data_finder)"
RETRY_STATUSES = (429, 500, 502, 503, 504)

# NCBI taxonomy IDs used by EBI records instead of names.
TAXON_IDS = {
    "9606": "Human",
    "10090": "Mouse",
    "10116": "Rat",
    "7955": "Zebrafish",
    "9823": "Pig",
    "9544": "Macaque",
    "9541": "Macaque",
    "9615": "Dog",
    "9031": "Chicken",
    "7227": "Fruit fly",
    "9913": "Cow",
    "9986": "Rabbit",
}


@dataclass
class Dataset:
    """One study/dataset in one repository, plus the paper it was published in (filled in later)."""

    repository: str
    accession: str
    url: str
    title: str
    data_type: str
    description: str = ""
    organisms: list[str] = field(default_factory=list)
    techniques: list[str] = field(default_factory=list)
    n_samples: int | None = None
    release_year: int | None = None
    submitters: list[str] = field(default_factory=list)
    access: str = "open"  # or "controlled"
    pmids: list[str] = field(default_factory=list)  # papers the repository record cites
    dois: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)  # the same study elsewhere, e.g. GSE / PRJNA accessions
    paper_hint: dict = field(default_factory=dict)  # title/journal/year the repository gives for its paper
    author_checked: bool = False  # the repository search itself already matched the author
    # Filled in by papers.link_papers / search:
    paper: dict | None = None
    other_papers: list[dict] = field(default_factory=list)
    linked_via: str = ""
    copy_of: str = ""  # accession of the primary record of the same study, when that is also in the results
    cited_checked: bool = False  # internal: cited PMIDs/DOIs looked up
    text_checked: bool = False  # internal: accession looked up in Europe PMC

    def to_row(self) -> dict:
        p = self.paper or {}
        return {
            "repository": self.repository,
            "data_type": self.data_type,
            "accession": self.accession,
            "url": self.url,
            "title": self.title,
            "organisms": self.organisms,
            "techniques": self.techniques,
            "n_samples": self.n_samples,
            "release_year": self.release_year,
            "access": self.access,
            "submitters": self.submitters,
            "published": bool(self.paper),
            "paper_title": p.get("title") or "",
            "paper_journal": p.get("journal") or "",
            "paper_year": p.get("year"),
            "paper_authors": p.get("authors") or "",
            "paper_author_list": p.get("author_list") or [],  # [{"name", "institutions"}] from PubMed
            "paper_institutions": p.get("institutions") or [],  # research centers of the paper
            "paper_pmid": p.get("pmid") or "",
            "paper_doi": p.get("doi") or "",
            "paper_url": p.get("url") or "",
            "paper_linked_via": self.linked_via,
            "other_papers": [o.get("url") for o in self.other_papers if o.get("url")],
            "related_accessions": self.related,
            "copy_of": self.copy_of,
        }


def http_json(
    method: str,
    url: str,
    params=None,
    json_body=None,
    retries: int = 3,
    timeout: int = 60,
    allow_404: bool = False,
    user_agent: str = USER_AGENT,
):
    """GET/POST returning parsed JSON, retrying rate limits, server errors and dropped connections."""
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    for attempt in range(retries):
        last = attempt == retries - 1
        try:
            if method == "post":
                response = requests.post(url, params=params, json=json_body, headers=headers, timeout=timeout)
            else:
                response = requests.get(url, params=params, headers=headers, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            if last:
                raise
            time.sleep(1 + 2 * attempt)
            continue
        if allow_404 and response.status_code == 404:
            try:
                return response.json()
            except ValueError:
                return {}
        if response.status_code in RETRY_STATUSES and not last:
            time.sleep(1 + 2 * attempt)
            continue
        response.raise_for_status()
        return response.json()
    raise AssertionError("unreachable")


# --- Text helpers ------------------------------------------------------------------


def clean(text) -> str:
    """Strip HTML tags/entities and squeeze whitespace."""
    if isinstance(text, list):
        text = " ".join(str(t) for t in text if t)
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def first(values, default=""):
    """First item of an EBI Search field (always a list)."""
    if isinstance(values, list):
        return values[0] if values else default
    return values if values is not None else default


def year_of(value) -> int | None:
    m = re.search(r"(19|20)\d{2}", str(value or ""))
    return int(m.group(0)) if m else None


def topic_terms(topic: str | None) -> list[str]:
    """Phrases/words that must all appear for a local match: '"systemic sclerosis" AND skin' -> both."""
    if not topic or not topic.strip():
        return []
    topic = topic.strip()
    phrases = re.findall(r'"([^"]+)"', topic)
    rest = re.sub(r'"[^"]+"', " ", topic)
    if not phrases and not re.search(r"\b(AND|OR|NOT)\b", rest):
        return [topic.lower()]  # plain topic = one exact phrase
    words = [w for w in re.findall(r"[\w-]+", re.sub(r"\bNOT\s+\S+", " ", rest)) if w not in ("AND", "OR")]
    return [p.lower() for p in phrases] + [w.lower() for w in words]


def matches_topic(text: str, topic: str | None) -> bool:
    text = (text or "").lower()
    return all(term in text for term in topic_terms(topic))


def plain_topic(topic: str | None) -> str:
    """Topic without quotes/operators, for repositories with a simple text search."""
    return " ".join(topic_terms(topic))


def last_names(author: str | None) -> list[str]:
    return [last_initials(a).split()[0] for a in split_authors(author)]


def organisms_from(names=(), taxon_ids=(), text: str = "") -> list[str]:
    found = []
    for n in names or []:
        found += organisms.from_taxon(re.sub(r"\s*\(.*?\)", "", str(n)))  # "Homo sapiens (Human)"
    found += [TAXON_IDS.get(str(t), "") for t in taxon_ids or []]
    found = organisms.ordered(o for o in found if o)
    return found or organisms.from_text(text)


def detect_techniques(text: str, default: list[str] | None = None) -> list[str]:
    return techniques_mod.detect(text) or list(default or [])


def data_type_for(techniques: list[str], fallback: str) -> str:
    """Data type column: single-cell/spatial when the record says so, else the repository's usual type."""
    t = techniques_mod.TECHNIQUES
    if t["spatial"].label in techniques:
        return "Spatial transcriptomics"
    if t["scrna"].label in techniques or t["scatac"].label in techniques:
        return "Single-cell / single-nucleus"
    return fallback


def split_ids(values) -> list[str]:
    out = []
    for v in values if isinstance(values, list) else [values]:
        out += [x.strip() for x in re.split(r"[,;\s]+", str(v or "")) if x.strip()]
    return list(dict.fromkeys(out))


def doi_or_pmid(values) -> tuple[list[str], list[str]]:
    """Split identifiers into (pmids, dois); repositories mix them in one field."""
    pmids, dois = [], []
    for v in split_ids(values):
        v = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:|pmid:)", "", v, flags=re.IGNORECASE)
        if v.isdigit():
            pmids.append(v)
        elif v.startswith("10."):
            dois.append(v)
    return pmids, dois
