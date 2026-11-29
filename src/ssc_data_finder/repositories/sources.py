"""One search function per repository. Each takes (topic, author, limit) and returns (datasets, total).

`total` is how many records the repository reports for the query (None when unknown). Repositories
without a topic/author search (catalogues of a few hundred studies) are downloaded once an hour and
matched locally (cached for a day in ~/.cache/ssc_data_finder/catalogues).
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ssc_data_finder import geo
from ssc_data_finder.query import quote_topic, split_authors
from ssc_data_finder.repositories.base import (
    Dataset,
    clean,
    data_type_for,
    detect_techniques,
    doi_or_pmid,
    first,
    http_json,
    last_names,
    matches_topic,
    organisms_from,
    plain_topic,
    split_ids,
    year_of,
)
from ssc_data_finder.techniques import TECHNIQUES

EBI_SEARCH = "https://www.ebi.ac.uk/ebisearch/ws/rest/"
SCRNA = TECHNIQUES["scrna"].label
CATALOGUE_TTL = 24 * 3600  # downloaded catalogues are kept a day, in memory and on disk
CATALOGUE_DIR = Path.home() / ".cache" / "ssc_data_finder" / "catalogues"


@dataclass(frozen=True)
class Source:
    key: str
    name: str  # as in omics_repositories.csv
    covers: tuple[str, ...]  # repository names in the CSV this search covers
    search: Callable
    needs_topic: bool = True  # can't search by author alone
    note: str = ""


# --- Downloaded catalogues (CELLxGENE, HCA, Expression Atlas, cBioPortal, GDC) --------------

_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def _catalogue(key: str, fetch: Callable):
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CATALOGUE_TTL:
            return hit[1]
    path = CATALOGUE_DIR / f"{key}.json"
    try:
        if time.time() - path.stat().st_mtime < CATALOGUE_TTL:
            value = json.loads(path.read_text())
            with _cache_lock:
                _cache[key] = (path.stat().st_mtime, value)
            return value
    except (OSError, ValueError):
        pass
    value = fetch()
    with _cache_lock:
        _cache[key] = (time.time(), value)
    try:
        CATALOGUE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
    except OSError:
        pass
    return value


def _author_in(names: list[str], author: str | None) -> bool:
    from ssc_data_finder.query import author_matches

    return any(author_matches(n, q) for n in names for q in split_authors(author))


def _keep(text: str, names: list[str], topic, author) -> bool:
    if topic and not matches_topic(text, topic):
        return False
    if author and not _author_in(names, author):
        return False
    return True


# --- EBI Search (ArrayExpress, ENA, EGA, PRIDE, MetaboLights, BioImage Archive) -----------


def _ebi_query(topic, author) -> str:
    parts = []
    if topic and topic.strip():
        parts.append(f"({quote_topic(topic)})")
    names = last_names(author)
    if names:
        parts.append("(" + " OR ".join(f'"{n}"' for n in names) + ")")
    return " AND ".join(parts)


def _ebi(domain: str, fields: list[str], topic, author, limit, keep_id: Callable | None = None):
    query, entries, start, total = _ebi_query(topic, author), [], 0, 0
    while len(entries) < limit:
        data = http_json(
            "get",
            EBI_SEARCH + domain,
            params={"query": query, "format": "json", "size": 100, "start": start, "fields": ",".join(fields)},
        )
        total = data.get("hitCount", 0)
        batch = data.get("entries", [])
        entries += [e for e in batch if keep_id is None or keep_id(e["id"])]
        start += len(batch)
        if not batch or start >= total:
            break
    return entries[:limit], total


def search_arrayexpress(topic, author, limit):
    fields = ["name", "description", "species", "omics_type", "submitter", "release_date", "GEO", "PUB_MED", "DOI"]
    entries, total = _ebi("arrayexpress", fields, topic, author, limit)
    out = []
    for e in entries:
        f = e["fields"]
        pmids, dois = doi_or_pmid(f.get("PUB_MED", []) + f.get("DOI", []))
        text = f"{first(f.get('name'))} {first(f.get('description'))}"
        techniques = detect_techniques(text)
        kind = "Expression microarray" if re.search(r"by array", text, re.I) else "Bulk RNA-seq"
        out.append(
            Dataset(
                repository="ArrayExpress",
                accession=e["id"],
                url=f"https://www.ebi.ac.uk/biostudies/arrayexpress/studies/{e['id']}",
                title=clean(first(f.get("name"))),
                description=clean(first(f.get("description"))),
                data_type=data_type_for(techniques, kind if first(f.get("omics_type")) == "Transcriptomics" else first(f.get("omics_type"), "Other")),
                organisms=organisms_from(f.get("species", [])),
                techniques=techniques,
                release_year=year_of(first(f.get("release_date"))),
                submitters=f.get("submitter", []),
                pmids=pmids,
                dois=dois,
                related=f.get("GEO", []),
            )
        )
    return out, total


def search_ena(topic, author, limit):
    fields = ["name", "description", "long_description", "omics_type", "PUBMED", "GEO", "TAXON", "center_name", "first_public_date"]
    entries, total = _ebi("project", fields, topic, author, limit)
    out = []
    for e in entries:
        f = e["fields"]
        text = f"{first(f.get('name'))} {first(f.get('description'))} {first(f.get('long_description'))}"
        techniques = detect_techniques(text)
        out.append(
            Dataset(
                repository="ENA / SRA",
                accession=e["id"],
                url=f"https://www.ebi.ac.uk/ena/browser/view/{e['id']}",
                title=clean(first(f.get("name")) or first(f.get("description"))),
                description=clean(first(f.get("long_description")) or first(f.get("description"))),
                data_type=data_type_for(techniques, "Raw sequencing (" + first(f.get("omics_type"), "other") + ")"),
                organisms=organisms_from(taxon_ids=f.get("TAXON", []), text=text),
                techniques=techniques,
                release_year=year_of(first(f.get("first_public_date"))),
                submitters=[],
                pmids=f.get("PUBMED", []),
                related=f.get("GEO", []),
            )
        )
    return out, total


def search_ega(topic, author, limit):
    fields = ["name", "description", "technology_type", "omics_type", "PUBMED", "TAXONOMY", "project_submitter", "publication_date"]
    # The EGA domain also holds datasets (EGAD), access committees (EGAC) and dbGaP copies (phs): keep studies.
    entries, total = _ebi("ega", fields, topic, author, limit, keep_id=lambda i: i.startswith("EGAS"))
    out = []
    for e in entries:
        f = e["fields"]
        text = f"{first(f.get('name'))} {first(f.get('description'))} {first(f.get('technology_type'))}"
        techniques = detect_techniques(text)
        out.append(
            Dataset(
                repository="EGA",
                accession=e["id"],
                url=f"https://ega-archive.org/studies/{e['id']}",
                title=clean(first(f.get("name"))),
                description=clean(first(f.get("description"))),
                data_type=data_type_for(techniques, "Human controlled access"),
                organisms=organisms_from(taxon_ids=f.get("TAXONOMY", []), text=text) or ["Human"],
                techniques=techniques,
                release_year=year_of(first(f.get("publication_date"))),
                submitters=f.get("project_submitter", []),
                access="controlled",
                pmids=f.get("PUBMED", []),
            )
        )
    return out, total


def _omicsdi_style(domain, repository, url, data_type, topic, author, limit):
    """PRIDE and MetaboLights share the same EBI Search fields."""
    fields = ["name", "description", "species", "PUBMED", "TAXONOMY", "labhead", "project_submitter", "publication_date", "instrument_platform"]
    entries, total = _ebi(domain, fields, topic, author, limit)
    out = []
    for e in entries:
        f = e["fields"]
        text = f"{first(f.get('name'))} {first(f.get('description'))}"
        out.append(
            Dataset(
                repository=repository,
                accession=e["id"],
                url=url.format(e["id"]),
                title=clean(first(f.get("name"))),
                description=clean(first(f.get("description"))),
                data_type=data_type,
                organisms=organisms_from(f.get("species", []), f.get("TAXONOMY", []), text),
                techniques=detect_techniques(text),
                release_year=year_of(first(f.get("publication_date"))),
                submitters=f.get("labhead", []) + f.get("project_submitter", []),
                pmids=f.get("PUBMED", []),
            )
        )
    return out, total


def search_pride(topic, author, limit):
    return _omicsdi_style(
        "pride", "PRIDE", "https://www.ebi.ac.uk/pride/archive/projects/{}", "Proteomics", topic, author, limit
    )


def search_metabolights(topic, author, limit):
    return _omicsdi_style(
        "metabolights", "MetaboLights", "https://www.ebi.ac.uk/metabolights/{}", "Metabolomics and lipidomics",
        topic, author, limit,
    )


def search_bioimages(topic, author, limit):
    fields = ["name", "description", "author", "PMID", "DOI", "release_date", "species"]
    entries, total = _ebi("bioimages", fields, topic, author, limit)
    out = []
    for e in entries:
        f = e["fields"]
        text = f"{first(f.get('name'))} {first(f.get('description'))}"
        techniques = detect_techniques(text)
        pmids, dois = doi_or_pmid(f.get("PMID", []) + f.get("DOI", []))
        out.append(
            Dataset(
                repository="BioImage Archive",
                accession=e["id"],
                url=f"https://www.ebi.ac.uk/biostudies/studies/{e['id']}",
                title=clean(first(f.get("name"))),
                description=clean(first(f.get("description"))),
                data_type=data_type_for(techniques, "Imaging"),
                organisms=organisms_from(f.get("species", []), text=text),
                techniques=techniques,
                release_year=year_of(first(f.get("release_date"))),
                submitters=f.get("author", []),
                pmids=pmids,
                dois=[d for d in dois if not d.startswith("10.6019/")],  # 10.6019 = the archive's own DOI
            )
        )
    return out, total


# --- NCBI (GEO, dbGaP) ---------------------------------------------------------------


GEO_TYPES = [
    (r"methylation|genome binding|chromatin|occupancy", "Epigenomics"),
    (r"expression profiling by array", "Expression microarray"),
    (r"expression profiling by high throughput sequencing", "Bulk RNA-seq"),
    (r"non-coding rna", "Non-coding RNA"),
    (r"genome variation|snp genotyping", "Genetic variation and GWAS"),
    (r"protein profiling", "Proteomics"),
]


def geo_dataset(s: geo.GeoSeries, extra_pmids=()) -> Dataset:
    kind = next((label for pattern, label in GEO_TYPES if re.search(pattern, s.dataset_type or "", re.I)), s.dataset_type or "Other")
    techniques = s.techniques
    return Dataset(
        repository="GEO",
        accession=s.accession,
        url=s.url,
        title=s.title,
        description=s.summary,
        data_type=data_type_for(techniques, kind.split(";")[0]),
        organisms=s.organisms,
        techniques=techniques,
        n_samples=s.n_samples,
        pmids=list(dict.fromkeys(list(s.pubmed_ids) + list(extra_pmids))),
        author_checked=True,  # GEO's own [AUTH] search, or linked to a paper of the author
    )


def search_geo(topic, author, limit):
    uids, total = geo.search_uids_with_total(topic, max_results=limit, author=author)
    return [geo_dataset(s) for s in geo.fetch_series(uids).values()], total


def search_dbgap(topic, author, limit):
    term = f"({quote_topic(topic)}) AND study[Object Type]"
    ids, total = [], 0
    result = geo._eutils("get", geo.ESEARCH_URL, {"db": "gap", "term": term, "retmode": "json", "retmax": limit}, None)
    ids, total = result["esearchresult"]["idlist"], int(result["esearchresult"].get("count", 0))
    docs = {}
    for start in range(0, len(ids), geo.BATCH_SIZE):
        batch = ids[start : start + geo.BATCH_SIZE]
        r = geo._eutils("post", geo.ESUMMARY_URL, {"db": "gap", "id": ",".join(batch), "retmode": "json"}, None)
        docs.update({u: r["result"][u] for u in r.get("result", {}).get("uids", [])})
    links = {}
    for start in range(0, len(ids), geo.BATCH_SIZE):
        r = geo._eutils(
            "post", geo.ELINK_URL, {"dbfrom": "gap", "db": "pubmed", "retmode": "json", "id": ids[start : start + geo.BATCH_SIZE]}, None
        )
        for linkset in r.get("linksets", []):
            links[linkset["ids"][0]] = [u for db in linkset.get("linksetdbs", []) for u in db.get("links", [])]

    latest: dict[str, Dataset] = {}  # one row per study (phs000357), latest version
    for uid, doc in docs.items():
        s = doc.get("d_study_results", {})
        study = s.get("d_study_id", "")
        if not study:
            continue
        base = study.split(".")[0]
        diseases = ", ".join(d.get("d_disease_name", "") for d in s.get("d_study_disease_list", []))
        participants = (s.get("d_num_participants_in_subtree") or "").strip()
        ds = Dataset(
            repository="dbGaP",
            accession=study,
            url=f"https://www.ncbi.nlm.nih.gov/projects/gap/cgi-bin/study.cgi?study_id={study}",
            title=s.get("d_study_name", ""),
            description=f"{s.get('d_study_design', '')}. Diseases: {diseases}".strip(". "),
            data_type="Human controlled access",
            organisms=["Human"],
            techniques=detect_techniques(s.get("d_study_name", "")),
            n_samples=int(participants) if participants.isdigit() else None,
            release_year=year_of(s.get("d_study_release_date")),
            access="controlled",
            pmids=links.get(uid, []),
        )
        if base not in latest or study > latest[base].accession:
            latest[base] = ds
    return list(latest.values()), total


# --- Single-cell portals ---------------------------------------------------------------


def search_cellxgene(topic, author, limit):
    collections = _catalogue(
        "cellxgene", lambda: http_json("get", "https://api.cellxgene.cziscience.com/curation/v1/collections", timeout=120)
    )
    out = []
    for c in collections:
        meta = c.get("publisher_metadata") or {}
        authors = [f"{a.get('given', '')} {a['family']}".strip() for a in meta.get("authors", []) if a.get("family")]
        datasets = c.get("datasets", [])
        labels = lambda key: sorted({x["label"] for d in datasets for x in d.get(key) or []})  # noqa: E731
        assays, diseases, tissues = labels("assay"), labels("disease"), labels("tissue")
        text = " ".join([c.get("name", ""), c.get("description", ""), *diseases, *tissues])
        if not _keep(text, authors, topic, author):
            continue
        techniques = detect_techniques(" ".join(assays), default=[SCRNA])
        if any(re.search(r"visium|slide-seq|merfish|xenium|stereo", a, re.I) for a in assays):
            techniques = list(dict.fromkeys(techniques + [TECHNIQUES["spatial"].label]))
        out.append(
            Dataset(
                repository="CZ CELLxGENE",
                accession=c["collection_id"],
                url=c["collection_url"],
                title=c.get("name", ""),
                description=f"{c.get('description', '')} Assays: {', '.join(assays)}. Diseases: {', '.join(diseases)}.",
                data_type=data_type_for(techniques, "Single-cell / single-nucleus"),
                organisms=organisms_from(labels("organism")),
                techniques=techniques,
                n_samples=None,
                release_year=year_of(c.get("published_at")),
                submitters=authors,
                dois=[c["doi"]] if c.get("doi") else [],
                related=[l["link_name"] for l in c.get("links", []) if re.fullmatch(r"GSE\d+", l.get("link_name") or "")],
                paper_hint={"journal": meta.get("journal"), "year": meta.get("published_year")},
                author_checked=True,
            )
        )
    return out[:limit], len(out)


def _hca_projects():
    hits, url, params = [], "https://service.azul.data.humancellatlas.org/index/projects", {"size": 50}  # Azul max
    while url:
        page = http_json("get", url, params=params, timeout=120)
        hits += page.get("hits", [])
        url, params = page.get("pagination", {}).get("next"), None
    return hits


def search_hca(topic, author, limit):
    out = []
    for hit in _catalogue("hca", _hca_projects):
        p = hit["projects"][0]
        contributors = [re.sub(r",+", " ", c.get("contactName") or "").strip() for c in p.get("contributors", [])]
        species = [s for d in hit.get("donorOrganisms", []) for s in d.get("genusSpecies", [])]
        diseases = [s for d in hit.get("donorOrganisms", []) for s in d.get("disease", []) if s]
        organs = [s for d in hit.get("specimens", []) for s in d.get("organ", []) if s]
        methods = [s for d in hit.get("protocols", []) for s in d.get("libraryConstructionApproach", []) if s]
        text = " ".join([p.get("projectTitle", ""), p.get("projectDescription", ""), *diseases, *organs])
        if not _keep(text, contributors, topic, author):
            continue
        techniques = detect_techniques(" ".join(methods) + " " + text, default=[SCRNA])
        out.append(
            Dataset(
                repository="Human Cell Atlas",
                accession=p.get("projectShortname") or p["projectId"],
                url=f"https://explore.data.humancellatlas.org/projects/{p['projectId']}",
                title=p.get("projectTitle", ""),
                description=p.get("projectDescription", ""),
                data_type=data_type_for(techniques, "Single-cell / single-nucleus"),
                organisms=organisms_from(species),
                techniques=techniques,
                submitters=contributors,
                dois=[x["doi"] for x in p.get("publications", []) if x.get("doi")],
                related=[a["accession"] for a in p.get("accessions", []) if a.get("accession")],
                paper_hint={"title": next((x.get("publicationTitle") for x in p.get("publications", [])), None)},
                author_checked=True,
            )
        )
    return out[:limit], len(out)


def _atlas(key, url, repository, page_url, fallback_type, topic, limit):
    experiments = _catalogue(key, lambda: http_json("get", url, timeout=120).get("experiments", []))
    out = []
    for x in experiments:
        text = " ".join([x.get("experimentDescription", ""), *x.get("experimentalFactors", [])])
        if not matches_topic(x.get("experimentDescription", ""), topic):
            continue
        acc = x["experimentAccession"]
        geo_acc = re.sub(r"^E-GEOD-", "GSE", acc) if acc.startswith("E-GEOD-") else None
        techniques = detect_techniques(text + " " + x.get("rawExperimentType", "").replace("_", " "), default=[SCRNA] if "sc" in key else [])
        kind = "Expression microarray" if "MICROARRAY" in x.get("rawExperimentType", "") else fallback_type
        out.append(
            Dataset(
                repository=repository,
                accession=acc,
                url=page_url.format(acc),
                title=x.get("experimentDescription", ""),
                data_type=data_type_for(techniques, kind),
                organisms=organisms_from([x.get("species", "")]),
                techniques=techniques,
                n_samples=x.get("numberOfAssays"),
                release_year=year_of(x.get("loadDate")),
                related=[a for a in (geo_acc, acc) if a],
            )
        )
    return out[:limit], len(out)


def search_scxa(topic, author, limit):
    return _atlas(
        "scxa", "https://www.ebi.ac.uk/gxa/sc/json/experiments", "Single Cell Expression Atlas",
        "https://www.ebi.ac.uk/gxa/sc/experiments/{}", "Single-cell / single-nucleus", topic, limit,
    )


def search_gxa(topic, author, limit):
    return _atlas(
        "gxa", "https://www.ebi.ac.uk/gxa/json/experiments", "Expression Atlas",
        "https://www.ebi.ac.uk/gxa/experiments/{}", "Bulk RNA-seq", topic, limit,
    )


# --- Cancer, GWAS, epigenomics, metagenomics, metabolomics ---------------------------------


def search_cbioportal(topic, author, limit):
    studies = _catalogue("cbio", lambda: http_json("get", "https://www.cbioportal.org/api/studies", params={"projection": "SUMMARY"}))
    out = []
    for s in studies:
        text = clean(f"{s.get('name', '')} {s.get('description', '')}")
        if not matches_topic(text, topic):
            continue
        out.append(
            Dataset(
                repository="cBioPortal",
                accession=s["studyId"],
                url=f"https://www.cbioportal.org/study/summary?id={s['studyId']}",
                title=s.get("name", ""),
                description=clean(s.get("description", "")),
                data_type="Cancer multi-omics",
                organisms=["Human"],
                n_samples=s.get("allSampleCount"),
                release_year=year_of(s.get("importDate")),
                pmids=split_ids(s.get("pmid") or ""),
                paper_hint={"title": s.get("citation")},
            )
        )
    return out[:limit], len(out)


def search_gdc(topic, author, limit):
    projects = _catalogue(
        "gdc",
        lambda: http_json(
            "get",
            "https://api.gdc.cancer.gov/projects",
            params={"size": 1000, "fields": "project_id,name,disease_type,primary_site,program.name,summary.case_count"},
        )["data"]["hits"],
    )
    out = []
    for p in projects:
        text = " ".join([p.get("project_id", ""), p.get("name", ""), *p.get("disease_type", []), *p.get("primary_site", [])])
        if not matches_topic(text, topic):
            continue
        out.append(
            Dataset(
                repository="GDC",
                accession=p["project_id"],
                url=f"https://portal.gdc.cancer.gov/projects/{p['project_id']}",
                title=p.get("name", ""),
                description=f"Disease types: {', '.join(p.get('disease_type', []))}. Sites: {', '.join(p.get('primary_site', []))}.",
                data_type="Cancer multi-omics",
                organisms=["Human"],
                n_samples=(p.get("summary") or {}).get("case_count"),
                access="controlled",
            )
        )
    return out[:limit], len(out)


def search_gwas(topic, author, limit):
    url, out, total = "https://www.ebi.ac.uk/gwas/rest/api/v2/studies", [], 0
    for param in ("efo_trait", "disease_trait"):
        page = 0
        while len(out) < limit:
            data = http_json("get", url, params={param: plain_topic(topic), "size": 100, "page": page})
            studies = data.get("_embedded", {}).get("studies", [])
            total = data.get("page", {}).get("totalElements", 0)
            for s in studies:
                out.append(
                    Dataset(
                        repository="GWAS Catalog",
                        accession=s["accession_id"],
                        url=f"https://www.ebi.ac.uk/gwas/studies/{s['accession_id']}",
                        title=f"{s.get('disease_trait', '')} — {s.get('initial_sample_size', '')}",
                        description=", ".join(s.get("genotyping_technologies", [])),
                        data_type="Genetic variation and GWAS",
                        organisms=["Human"],
                        pmids=[str(s["pubmed_id"])] if s.get("pubmed_id") else [],
                    )
                )
            page += 1
            if not studies or page >= data.get("page", {}).get("totalPages", 0):
                break
        if out:
            break
    return out[:limit], total


def search_encode(topic, author, limit):
    data = http_json(
        "get",
        "https://www.encodeproject.org/search/",
        params={
            "type": "Experiment",
            "searchTerm": plain_topic(topic),
            "format": "json",
            "limit": limit,
            "field": ["accession", "description", "assay_title", "biosample_summary", "references.identifiers", "lab.title", "date_released"],
        },
        allow_404=True,  # ENCODE answers 404 when nothing matches
        user_agent="python-requests ssc-data-finder",  # ENCODE rejects browser-like agents (405)
    )
    out = []
    for x in data.get("@graph", []):
        text = f"{x.get('description', '')} {x.get('biosample_summary', '')}"
        if not matches_topic(text, topic):
            continue
        pmids, dois = doi_or_pmid([i for r in x.get("references", []) for i in r.get("identifiers", [])])
        out.append(
            Dataset(
                repository="ENCODE",
                accession=x["accession"],
                url=f"https://www.encodeproject.org/experiments/{x['accession']}/",
                title=f"{x.get('assay_title', '')}: {x.get('biosample_summary', '')}",
                description=x.get("description", ""),
                data_type="Epigenomics",
                # "Homo sapiens fibroblast of lung" -> Human
                organisms=organisms_from(re.findall(r"^[A-Z][a-z]+ [a-z]+", x.get("biosample_summary", ""))),
                techniques=detect_techniques(text + " " + x.get("assay_title", "")),
                release_year=year_of(x.get("date_released")),
                submitters=[(x.get("lab") or {}).get("title", "")],
                pmids=pmids,
                dois=dois,
            )
        )
    return out, data.get("total", len(out))


def search_mgnify(topic, author, limit):
    base = "https://www.ebi.ac.uk/metagenomics/api/v1/studies"
    data = http_json("get", base, params={"search": plain_topic(topic), "page_size": min(limit, 100)})
    out = []
    for s in data.get("data", []):
        a = s["attributes"]
        text = f"{a.get('study-name', '')} {a.get('study-abstract', '')}"
        if not matches_topic(text, topic):
            continue
        pubs = http_json("get", f"{base}/{s['id']}/publications").get("data", [])
        out.append(
            Dataset(
                repository="MGnify",
                accession=s["id"],
                url=f"https://www.ebi.ac.uk/metagenomics/studies/{s['id']}",
                title=a.get("study-name", ""),
                description=a.get("study-abstract", ""),
                data_type="Metagenomics",
                organisms=organisms_from(text=text),
                n_samples=a.get("samples-count"),
                release_year=year_of(a.get("last-update")),
                submitters=[a.get("centre-name") or ""],
                pmids=[str(p["attributes"]["pubmed-id"]) for p in pubs if p["attributes"].get("pubmed-id")],
                dois=[p["attributes"]["doi"] for p in pubs if p["attributes"].get("doi")],
                related=[x for x in (a.get("bioproject"), a.get("secondary-accession")) if x],
            )
        )
    return out, data.get("meta", {}).get("pagination", {}).get("count")


def search_metabolomics_workbench(topic, author, limit):
    term = plain_topic(topic)
    data = http_json("get", f"https://www.metabolomicsworkbench.org/rest/study/study_title/{term}/summary")
    if isinstance(data, dict) and "study_id" in data:  # a single match comes back unwrapped
        data = {"1": data}
    studies = list(data.values()) if isinstance(data, dict) else []
    out = []
    for s in studies:
        if not matches_topic(s.get("study_title", ""), topic):
            continue
        n = str(s.get("number_of_samples") or "")
        out.append(
            Dataset(
                repository="Metabolomics Workbench",
                accession=s["study_id"],
                url=f"https://www.metabolomicsworkbench.org/data/DRCCMetadata.php?Mode=Study&StudyID={s['study_id']}",
                title=s.get("study_title", ""),
                description=f"{s.get('analysis_type', '')}; {s.get('institute', '')}",
                data_type="Metabolomics and lipidomics",
                organisms=organisms_from([s.get("species", "")]),
                n_samples=int(n) if n.isdigit() else None,
                release_year=year_of(s.get("release_date")),
                submitters=[s.get("institute", "")],
            )
        )
    return out[:limit], len(out)


# --- General repositories (Zenodo, Figshare) ---------------------------------------------

# Related-identifier relations meaning "this dataset belongs to that paper" (not "cites").
ZENODO_PAPER_RELATIONS = {"issupplementto", "isdocumentedby", "isreferencedby", "iscitedby", "isdescribedby", "ispartof"}


def search_zenodo(topic, author, limit):
    parts = [f"({quote_topic(topic)})"] if topic and topic.strip() else []
    names = split_authors(author)
    if names:
        parts.append("(" + " OR ".join(f'creators.name:"{n}"' for n in last_names(author)) + ")")
    out, page, total = [], 1, 0
    while len(out) < limit:
        data = http_json(
            "get", "https://zenodo.org/api/records", params={"q": " AND ".join(parts), "type": "dataset", "size": 25, "page": page}
        )
        hits = data.get("hits", {}).get("hits", [])
        total = data.get("hits", {}).get("total", 0)
        for h in hits:
            m = h.get("metadata", {})
            rel = [r for r in m.get("related_identifiers", []) if r.get("relation", "").lower() in ZENODO_PAPER_RELATIONS]
            pmids, dois = doi_or_pmid([r["identifier"] for r in rel if r.get("scheme") in ("doi", "pmid")])
            text = f"{m.get('title', '')} {clean(m.get('description', ''))}"
            techniques = detect_techniques(text)
            out.append(
                Dataset(
                    repository="Zenodo",
                    accession=h.get("doi") or str(h["id"]),
                    url=h.get("links", {}).get("self_html") or f"https://zenodo.org/records/{h['id']}",
                    title=m.get("title", ""),
                    description=clean(m.get("description", ""))[:2000],
                    data_type=data_type_for(techniques, "General repository"),
                    organisms=organisms_from(text=text),
                    techniques=techniques,
                    release_year=year_of(m.get("publication_date")),
                    submitters=[c.get("name", "") for c in m.get("creators", [])],
                    pmids=pmids,
                    dois=[d for d in dois if "zenodo" not in d.lower()],
                )
            )
        page += 1
        if not hits or len(out) >= total:
            break
    return out[:limit], total


def search_figshare(topic, author, limit):
    query = quote_topic(topic) if topic and topic.strip() else ""
    names = split_authors(author)
    if names:
        clause = " OR ".join(f':author: "{n}"' for n in names)
        query = f"({query}) AND ({clause})" if query else clause
    out, page = [], 1
    while len(out) < limit:
        hits = http_json(
            "post",
            "https://api.figshare.com/v2/articles/search",
            json_body={"search_for": query, "item_type": 3, "page_size": min(100, limit), "page": page},
        )
        for h in hits:
            techniques = detect_techniques(h.get("title", ""))
            out.append(
                Dataset(
                    repository="Figshare",
                    accession=h.get("doi") or str(h["id"]),
                    url=h.get("url_public_html") or f"https://figshare.com/articles/{h['id']}",
                    title=h.get("title", ""),
                    data_type=data_type_for(techniques, "General repository"),
                    techniques=techniques,
                    release_year=year_of(h.get("published_date")),
                    dois=[h["resource_doi"]] if h.get("resource_doi") else [],
                    paper_hint={"title": h.get("resource_title")},
                )
            )
        page += 1
        if len(hits) < min(100, limit):
            break
    return out[:limit], None


SOURCES: dict[str, Source] = {
    s.key: s
    for s in [
        Source("geo", "GEO", ("GEO",), search_geo, needs_topic=False),
        Source("arrayexpress", "ArrayExpress", ("ArrayExpress",), search_arrayexpress, needs_topic=False),
        Source("ena", "ENA / SRA", ("ENA", "SRA", "DDBJ"), search_ena, needs_topic=False,
               note="INSDC projects (ENA, SRA and DDBJ share them)"),
        Source("cellxgene", "CZ CELLxGENE", ("CZ CELLxGENE",), search_cellxgene, needs_topic=False),
        Source("hca", "Human Cell Atlas", ("Human Cell Atlas",), search_hca, needs_topic=False),
        Source("scxa", "Single Cell Expression Atlas", ("Single Cell Expression Atlas",), search_scxa),
        Source("gxa", "Expression Atlas", ("Expression Atlas",), search_gxa),
        Source("bioimages", "BioImage Archive", ("BioImage Archive",), search_bioimages, needs_topic=False),
        Source("pride", "PRIDE", ("PRIDE",), search_pride, needs_topic=False),
        Source("metabolights", "MetaboLights", ("MetaboLights",), search_metabolights, needs_topic=False),
        Source("mwb", "Metabolomics Workbench", ("Metabolomics Workbench",), search_metabolomics_workbench),
        Source("mgnify", "MGnify", ("MGnify",), search_mgnify),
        Source("encode", "ENCODE", ("ENCODE",), search_encode),
        Source("dbgap", "dbGaP", ("dbGaP",), search_dbgap),
        Source("ega", "EGA", ("EGA",), search_ega, needs_topic=False),
        Source("gwas", "GWAS Catalog", ("GWAS Catalog",), search_gwas),
        Source("gdc", "GDC", ("GDC", "GDC (TCGA)"), search_gdc),
        Source("cbioportal", "cBioPortal", ("cBioPortal",), search_cbioportal),
        Source("zenodo", "Zenodo", ("Zenodo",), search_zenodo, needs_topic=False),
        Source("figshare", "Figshare", ("Figshare",), search_figshare, needs_topic=False),
    ]
}
