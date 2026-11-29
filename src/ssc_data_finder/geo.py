"""Search NCBI GEO (gds database) for deposited datasets of given techniques (single-cell RNA-seq by default)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests

from ssc_data_finder import organisms, techniques as techniques_mod
from ssc_data_finder.query import last_initials, quote_topic, split_authors

ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
ELINK_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi"
GEO_ACCESSION_URL = "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={}"
BATCH_SIZE = 100  # IDs per elink/esummary request; NCBI drops very large requests

# Kept for backwards compatibility; the phrases now live in techniques.py.
SCRNA_SEQ_SYNONYMS = list(techniques_mod.TECHNIQUES["scrna"].phrases)


@dataclass
class GeoSeries:
    accession: str
    title: str
    summary: str
    organism: str | None
    dataset_type: str | None
    n_samples: int | None = None
    pubmed_ids: list[str] = field(default_factory=list)

    @property
    def url(self) -> str:
        return geo_url(self.accession)

    @property
    def techniques(self) -> list[str]:
        """Technique labels from the title/summary, else from GEO's dataset type (array / sequencing)."""
        found = techniques_mod.detect(f"{self.title} {self.summary}")
        if found:
            return found
        kind = (self.dataset_type or "").lower()
        if "by array" in kind:
            return [techniques_mod.TECHNIQUES["microarray"].label]
        if "high throughput sequencing" in kind:
            return [techniques_mod.TECHNIQUES["bulk"].label]
        return []

    @property
    def organisms(self) -> list[str]:
        """Common names, e.g. ["Human", "Mouse"]."""
        return organisms.from_taxon(self.organism)


def geo_url(accession: str) -> str:
    """GEO accession page, e.g. GSE264508 -> https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE264508."""
    return GEO_ACCESSION_URL.format(accession)


def build_term(topic: str | None = None, author: str | None = None, techniques=None) -> str:
    clauses = []
    if topic and topic.strip():
        clauses.append(f"({quote_topic(topic)})")
    authors = split_authors(author)
    if authors:
        # GEO only matches the "Last F" form ("Varga J"), not "John Varga".
        clauses.append("(" + " OR ".join(f'"{last_initials(a)}"[AUTH]' for a in authors) + ")")
    if not clauses:
        raise ValueError("Give a topic, an author, or both.")
    # gse[ETYP]: series only, so DataSet/platform records don't use up `retmax`.
    technique_clause = techniques_mod.geo_clause(techniques)
    if technique_clause:
        clauses.append(technique_clause)
    return " AND ".join(clauses) + " AND gse[ETYP]"


def search_uids(
    topic: str | None = None,
    max_results: int = 25,
    api_key: str | None = None,
    author: str | None = None,
    techniques=None,
) -> list[str]:
    """GEO (gds) UIDs of series using `techniques` that match `topic` and/or were submitted by `author`."""
    return search_uids_with_total(topic, max_results, api_key, author, techniques)[0]


def search_uids_with_total(
    topic: str | None = None,
    max_results: int = 25,
    api_key: str | None = None,
    author: str | None = None,
    techniques=None,
) -> tuple[list[str], int]:
    """Like `search_uids`, also returning how many series match in total."""
    params = {"db": "gds", "term": build_term(topic, author, techniques), "retmode": "json", "retmax": max_results}
    result = _eutils("get", ESEARCH_URL, params, api_key).get("esearchresult", {})
    return result.get("idlist", []), int(result.get("count", 0))


def linked_uids(pmids: list[str], api_key: str | None = None) -> dict[str, list[str]]:
    """GEO (gds) UIDs that NCBI links to each PubMed ID - the datasets deposited with that paper."""
    links = {}
    for start in range(0, len(pmids), BATCH_SIZE):
        # POST with one `id` per PMID so NCBI returns a separate linkset per paper.
        params = {"dbfrom": "pubmed", "db": "gds", "retmode": "json", "id": pmids[start : start + BATCH_SIZE]}
        result = _eutils("post", ELINK_URL, params, api_key)
        for linkset in result.get("linksets", []):
            uids = [u for db in linkset.get("linksetdbs", []) for u in db.get("links", [])]
            if uids:
                links[linkset["ids"][0]] = uids
    return links


def fetch_series(uids: list[str], api_key: str | None = None) -> dict[str, GeoSeries]:
    """Summaries for GEO UIDs, keyed by UID; only series (GSE) are kept."""
    docs = {}
    for start in range(0, len(uids), BATCH_SIZE):
        params = {"db": "gds", "id": ",".join(uids[start : start + BATCH_SIZE]), "retmode": "json"}
        result = _eutils("post", ESUMMARY_URL, params, api_key).get("result", {})
        docs.update({uid: result[uid] for uid in result.get("uids", [])})

    series = {}
    for uid, doc in docs.items():
        accession = doc.get("accession") or f"GSE{doc.get('gse', '')}"
        if not accession.startswith("GSE"):
            continue
        series[uid] = GeoSeries(
            accession=accession,
            title=doc.get("title", ""),
            summary=doc.get("summary", ""),
            organism=doc.get("taxon"),
            dataset_type=doc.get("gdstype"),
            n_samples=doc.get("n_samples"),
            pubmed_ids=[str(p) for p in doc.get("pubmedids", [])],
        )
    return series


def search_datasets(
    topic: str | None = None,
    max_results: int = 25,
    api_key: str | None = None,
    author: str | None = None,
    techniques=None,
) -> list[GeoSeries]:
    """Search GEO for series using `techniques` that match `topic` and/or were submitted by `author`."""
    uids = search_uids(topic, max_results=max_results, api_key=api_key, author=author, techniques=techniques)
    return list(fetch_series(uids, api_key=api_key).values())


def _eutils(method: str, url: str, params: dict, api_key: str | None, retries: int = 3) -> dict:
    """Call an E-utilities endpoint, backing off on NCBI's 3-requests/second limit (HTTP 429),
    server errors and dropped connections."""
    if api_key:
        params = {**params, "api_key": api_key}
    for attempt in range(retries):
        last = attempt == retries - 1
        try:
            if method == "post":
                response = requests.post(url, data=params, timeout=60)
            else:
                response = requests.get(url, params=params, timeout=60)
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            if last:
                raise
            time.sleep(1 + attempt)
            continue
        if response.status_code not in (429, 500, 502, 503, 504) or last:
            response.raise_for_status()
            return response.json()
        time.sleep(1 + attempt)
    raise AssertionError("unreachable")
