"""Find the paper each dataset was published in, and fill in its title/journal/year (PubMed / Europe PMC).

In order of trust:
1. the repository record cites the paper (PubMed ID or DOI);
2. the same study in another repository cites it (e.g. an ENA project whose GEO series lists the PMID);
3. a paper in Europe PMC mentions the accession in its text and has a similar title (papers that
   only re-use the data go to `other_papers`; at most MAX_ACCESSION_LOOKUPS datasets, ACCESSION_BUDGET s).
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

from ssc_data_finder import geo
from ssc_data_finder.repositories.base import Dataset, clean, http_json, year_of

EUROPEPMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
CHUNK = 25  # DOIs per Europe PMC query
PUBMED_CHUNK = 200  # PMIDs per PubMed esummary request
MAX_ACCESSION_LOOKUPS = 150  # datasets without a cited paper looked up by accession in Europe PMC
ACCESSION_BUDGET = {False: 30, True: 20}  # seconds spent on those lookups: early run, final run
ACCESSION_RE = re.compile(r"^[A-Za-z][A-Za-z_-]*\d{3,}")  # distinctive enough to search as text

VIA_RECORD = "Cited by the repository record"
VIA_RELATED = "Cited by the same study in {}"
VIA_TEXT = "Paper mentions the accession (Europe PMC)"
STOPWORDS = set("with from that this into their than were have been using during between among within after".split())
TITLE_OVERLAP = 0.4  # a paper found by accession must share this share of the dataset title's words


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 3 and w not in STOPWORDS}


def similar_titles(a: str, b: str) -> bool:
    """Enough words in common that the paper is about this dataset (not just re-using it)."""
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= TITLE_OVERLAP


def _paper(record: dict) -> dict:
    pmid, doi = record.get("pmid"), record.get("doi")
    if pmid:
        url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
    elif doi:
        url = f"https://doi.org/{doi}"
    else:
        url = f"https://europepmc.org/article/{record.get('source')}/{record.get('id')}"
    return {
        "pmid": pmid or "",
        "doi": doi or "",
        "title": clean(record.get("title")).rstrip("."),
        "journal": record.get("journalTitle") or record.get("bookOrReportDetails", {}).get("publisher") or "",
        "year": int(record["pubYear"]) if str(record.get("pubYear") or "").isdigit() else None,
        "authors": record.get("authorString") or "",
        "url": url,
    }


def _europepmc(query: str, page_size: int = 100, sort: str | None = None, retries: int = 3) -> list[dict]:
    params = {"query": query, "format": "json", "resultType": "lite", "pageSize": page_size}
    if sort:
        params["sort"] = sort
    data = http_json("get", EUROPEPMC_SEARCH, params=params, timeout=90 if retries > 1 else 30, retries=retries)
    return data.get("resultList", {}).get("result", [])


def lookup(pmids: list[str], dois: list[str]) -> tuple[dict[str, dict], dict[str, dict]]:
    """Paper records for PMIDs (PubMed) and DOIs (Europe PMC, which also has preprints)
    -> ({pmid: paper}, {doi lowercased: paper})."""
    by_pmid, by_doi = {}, {}
    for i in range(0, len(pmids), PUBMED_CHUNK):
        for paper in _safe(lambda: _pubmed(pmids[i : i + PUBMED_CHUNK])) or []:
            by_pmid[paper["pmid"]] = paper
            if paper["doi"]:
                by_doi.setdefault(paper["doi"].lower(), paper)
    todo = [d for d in dois if d.lower() not in by_doi]
    queries = ["(" + " OR ".join(f'DOI:"{d}"' for d in todo[i : i + CHUNK]) + ")" for i in range(0, len(todo), CHUNK)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda q: _safe(lambda: _europepmc(q)), queries))
    for records in results:
        for r in records or []:
            paper = _paper(r)
            if paper["pmid"]:
                by_pmid.setdefault(paper["pmid"], paper)
            if paper["doi"]:
                by_doi.setdefault(paper["doi"].lower(), paper)
    return by_pmid, by_doi


def _pubmed(pmids: list[str]) -> list[dict]:
    result = geo._eutils("post", geo.ESUMMARY_URL, {"db": "pubmed", "id": ",".join(pmids), "retmode": "json"}, None)
    result = result.get("result", {})
    out = []
    for uid in result.get("uids", []):
        doc = result[uid]
        if doc.get("error"):
            continue
        doi = next((a["value"] for a in doc.get("articleids", []) if a.get("idtype") == "doi"), "")
        out.append(
            {
                "pmid": uid,
                "doi": doi,
                "title": clean(doc.get("title")).rstrip("."),
                "journal": doc.get("source") or doc.get("fulljournalname") or "",
                "year": year_of(doc.get("pubdate") or doc.get("epubdate")),
                "authors": ", ".join(a["name"] for a in doc.get("authors", []) if a.get("authtype") == "Author"),
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{uid}/",
            }
        )
    return out


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


def _fallback(d: Dataset, pmid: str = "", doi: str = "") -> dict:
    """A paper Europe PMC doesn't know: still linkable, with what the repository says about it."""
    hint = d.paper_hint or {}
    return {
        "pmid": pmid,
        "doi": doi,
        "title": hint.get("title") or "",
        "journal": hint.get("journal") or "",
        "year": hint.get("year"),
        "authors": "",
        "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else f"https://doi.org/{doi}",
    }


def link_papers(datasets: list[Dataset], accession_lookups: int = MAX_ACCESSION_LOOKUPS, final: bool = True) -> None:
    """Set `paper`, `other_papers` and `linked_via` on each dataset (in place).

    Can run twice: early (final=False) on the repositories that finished first, then on everything. Work
    already done is not repeated; the early run leaves accessions that may inherit a paper (`related`) for later.
    """
    new = [d for d in datasets if not d.cited_checked]
    for d in new:  # some records give "0" or junk as their PubMed ID
        d.pmids = [str(p) for p in d.pmids if re.fullmatch(r"[1-9]\d{0,8}", str(p).strip())]
    pmids = sorted({p for d in new for p in d.pmids})
    dois = sorted({x for d in new for x in d.dois})
    by_pmid, by_doi = lookup(pmids, dois)

    # 1. Cited by the record itself.
    for d in new:
        d.cited_checked = True
        papers = [by_pmid.get(p) or _fallback(d, pmid=p) for p in d.pmids]
        papers += [by_doi.get(x.lower()) or _fallback(d, doi=x) for x in d.dois]
        papers = _distinct(papers)
        if papers:
            d.paper, d.other_papers, d.linked_via = papers[0], papers[1:], VIA_RECORD

    # 2. Cited by the same study elsewhere (GSE <-> E-GEOD <-> PRJNA <-> HCA/CELLxGENE projects).
    index: dict[str, Dataset] = {}
    for d in datasets:
        for key in [d.accession, *d.related]:
            index.setdefault(_norm(key), d)
    for d in datasets:
        if d.paper:
            continue
        for key in [*d.related, d.accession]:
            other = index.get(_norm(key))
            if other is not None and other is not d and other.paper:
                d.paper, d.linked_via = other.paper, VIA_RELATED.format(f"{other.repository} ({other.accession})")
                break

    # 3. Papers whose text mentions the accession (Europe PMC's text-mined accessions), earliest first.
    todo = [
        d for d in datasets
        if not d.paper and not d.text_checked and ACCESSION_RE.match(d.accession) and (final or not d.related)
    ][:accession_lookups]
    deadline = time.time() + ACCESSION_BUDGET[final]

    def find(d: Dataset):
        if time.time() > deadline:
            return d, []
        d.text_checked = True
        accession = re.sub(r"\.v\d+.*$", "", d.accession)  # dbGaP phs000357.v1.p1 -> phs000357
        records = _safe(lambda: _europepmc(f'ACCESSION_ID:"{accession}"', page_size=10, sort="FIRST_PDATE_D asc", retries=1))
        return d, records or []

    with ThreadPoolExecutor(max_workers=12) as pool:
        for d, records in pool.map(find, todo):
            papers = [_paper(r) for r in records]
            # The paper that describes the dataset has a similar title; the others only re-use the data.
            own = [p for p in papers if similar_titles(d.title, p["title"])]
            if own:
                d.paper, d.linked_via = own[0], VIA_TEXT
            d.other_papers = _distinct(d.other_papers + [p for p in papers if p not in own[:1]])


def _norm(accession: str) -> str:
    """E-GEOD-123 and GSE123 are the same study."""
    a = (accession or "").strip().upper()
    return re.sub(r"^E-GEOD-", "GSE", a)


def _distinct(papers: list[dict]) -> list[dict]:
    seen, out = set(), []
    for p in papers:
        keys = {k for k in (p.get("pmid"), (p.get("doi") or "").lower()) if k}
        if keys & seen:
            continue
        seen |= keys
        out.append(p)
    return out


# --- Authors and research centers of the papers (PubMed records, by PMID) -------------------------

EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
EFETCH_CHUNK = 200


def _efetch(pmids: list[str], retries: int = 3) -> str:
    import requests

    for attempt in range(retries):
        try:
            r = requests.post(EFETCH_URL, data={"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"}, timeout=90)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1 + 2 * attempt)
                continue
            r.raise_for_status()
            return r.text
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            if attempt == retries - 1:
                raise
            time.sleep(1 + 2 * attempt)
    return ""


def pubmed_authors(pmids: list[str]) -> dict[str, list[dict]]:
    """PMID -> [{"name": "John Varga", "institutions": [...]}], from the PubMed records' author affiliations.

    Institutions are normalised the same way as in the Europe PMC paper search, so both feed one network.
    """
    import xml.etree.ElementTree as ET

    from ssc_data_finder.europepmc import normalize_institution

    out: dict[str, list[dict]] = {}
    for i in range(0, len(pmids), EFETCH_CHUNK):
        text = _safe(lambda: _efetch(pmids[i : i + EFETCH_CHUNK]))
        if not text:
            continue
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            continue
        for article in root.iter("PubmedArticle"):
            pmid = article.findtext("MedlineCitation/PMID")
            authors = []
            for a in article.iterfind("MedlineCitation/Article/AuthorList/Author"):
                last, fore = a.findtext("LastName"), a.findtext("ForeName")
                name = f"{fore} {last}" if fore and last else (last or a.findtext("CollectiveName"))
                if not name:
                    continue
                institutions = []
                for aff in a.iterfind("AffiliationInfo/Affiliation"):
                    for part in (aff.text or "").split(";"):
                        inst = normalize_institution(part)
                        if inst and inst not in institutions:
                            institutions.append(inst)
                authors.append({"name": name, "institutions": institutions})
            if pmid:
                out[pmid] = authors
    return out


def add_authors(datasets: list[Dataset]) -> None:
    """Give each dataset's paper its full author list with research centers (in place)."""
    papers = {}
    for d in datasets:
        if d.paper and d.paper.get("pmid") and "author_list" not in d.paper:
            papers.setdefault(d.paper["pmid"], []).append(d.paper)
    found = pubmed_authors(sorted(papers))
    for pmid, same in papers.items():
        authors = found.get(pmid, [])
        for paper in same:  # datasets sharing a paper may hold separate copies of its dict
            paper["author_list"] = authors
            paper["institutions"] = sorted({i for a in authors for i in a["institutions"]})
