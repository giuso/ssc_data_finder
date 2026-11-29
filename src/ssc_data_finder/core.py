"""Core search + cross-reference logic, shared by the CLI, the GUI and the notebook."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

from ssc_data_finder import europepmc, geo, organisms, repositories as repositories_mod, techniques as techniques_mod

GEO_MAX_SERIES = 500

# GEO series are often titled after their paper but never get its PMID filled in.
TITLE_MATCH_THRESHOLD = 0.9


def _normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"[-–—_/]", " ", title.lower())).strip()


def titles_match(a: str, b: str) -> bool:
    a, b = _normalize_title(a), _normalize_title(b)
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= TITLE_MATCH_THRESHOLD


def cross_reference(
    papers, geo_series, pmid_links: dict[str, list[str]] | None = None, all_series: list | None = None
) -> list[dict]:
    """One row per paper. A GEO series counts as linked to a paper when:

    - NCBI links it to the paper's PMID (`pmid_links`: PMID -> accessions), or
    - the GEO record lists the paper's PMID, or
    - the abstract mentions an accession that the GEO search also found, or
    - the GEO series has (nearly) the same title as the paper.

    `organisms` comes from the paper's MeSH tags plus its linked datasets' organisms
    (`all_series` supplies those), falling back to words in the abstract.
    """
    organism_of = {s.accession: s.organisms for s in (all_series or geo_series)}
    pmid_links = pmid_links or {}
    searched = {s.accession for s in geo_series}
    by_pmid: dict[str, set[str]] = {}
    for s in geo_series:
        for pmid in s.pubmed_ids:
            by_pmid.setdefault(pmid, set()).add(s.accession)

    rows = []
    for p in papers:
        linked = set(p.geo_accessions) & searched
        if p.pmid:
            linked |= set(pmid_links.get(p.pmid, [])) | by_pmid.get(p.pmid, set())
        linked |= {s.accession for s in geo_series if titles_match(s.title, p.title)}
        species = organisms.ordered(p.mesh_organisms + [o for a in linked for o in organism_of.get(a, [])])
        species = species or organisms.from_text(f"{p.title} {p.abstract}")
        rows.append(
            {
                "title": p.title,
                "journal": p.journal,
                "pub_year": p.pub_year,
                "pmid": p.pmid,
                "doi": p.doi,
                "authors": [{"name": a.name, "institutions": a.institutions} for a in p.authors],
                "institutions": sorted({i for a in p.authors for i in a.institutions}),
                "mentioned_geo_accessions": p.geo_accessions,
                "linked_geo_accessions": sorted(linked),
                "has_known_dataset": bool(linked),
                "organisms": species,
                "techniques": techniques_mod.detect(f"{p.title} {p.abstract}"),
            }
        )
    return rows


def dataset_rows(series: list[geo.GeoSeries], linked_accessions: set[str]) -> list[dict]:
    """One row per GEO series, flagging whether its paper is among the Europe PMC results."""
    return [
        {
            "accession": s.accession,
            "url": s.url,
            "title": s.title,
            "organism": s.organism,
            "organisms": s.organisms,
            "techniques": s.techniques,
            "dataset_type": s.dataset_type,
            "n_samples": s.n_samples,
            "pubmed_ids": s.pubmed_ids,
            "paper_in_results": s.accession in linked_accessions,
        }
        for s in sorted(series, key=lambda s: s.accession, reverse=True)
    ]


def search_all(
    topic: str | None = None,
    max_results: int = 25,
    author: str | None = None,
    techniques=None,
    sort: str = "relevance",
    repositories=None,
    repository_limit: int = repositories_mod.DEFAULT_LIMIT,
) -> dict:
    """Search Europe PMC + GEO and cross-reference both ways; optionally search the other repositories too.

    `techniques`: keys from techniques.TECHNIQUES, e.g. ["scrna", "spatial", "bulk"], to return only
    papers/datasets using any of them. Default: no restriction, i.e. every paper/dataset on the topic.
    `sort` orders the papers: relevance (default), newest or cited. `max_results` can exceed 1000.

    `repositories`: "all" or keys of repositories.SOURCES (GEO, ArrayExpress, ENA/SRA, CELLxGENE, PRIDE, ...)
    to also search them (up to `repository_limit` datasets each); default None = Europe PMC + GEO only.

    Returns {"papers": [...], "datasets": [...], "techniques": [labels searched]}: the papers (see
    `cross_reference`) and every GEO series found, either by the GEO search itself or because NCBI
    links it to one of the papers. Each paper/dataset lists the techniques it mentions.
    With `repositories`, also "repository_datasets" (one row per dataset in any repository, with the paper
    it was published in), "repository_status" (per repository: found, errors) and "not_searched".
    """
    chosen = techniques_mod.resolve(techniques)
    repo_keys = repositories_mod.resolve(repositories) if repositories is not None else []
    pool = future = None
    if repo_keys:
        # The other repositories run while Europe PMC and GEO are searched; GEO's rows come from below.
        pool = ThreadPoolExecutor(max_workers=1)
        others = [k for k in repo_keys if k != "geo"]
        future = pool.submit(repositories_mod.collect, topic, author, others, repository_limit, link=True)
    keys = [t.key for t in chosen]
    papers, total_papers = europepmc.search_papers_with_total(
        topic, max_results=max_results, author=author, techniques=keys, sort=sort
    )
    pmids = [p.pmid for p in papers if p.pmid]

    # A topic has far fewer GEO series than papers, so fetch them all (up to GEO_MAX_SERIES).
    search_uids, total_datasets = geo.search_uids_with_total(
        topic, max_results=max(max_results, GEO_MAX_SERIES), author=author, techniques=keys
    )
    uid_links = geo.linked_uids(pmids)
    series = geo.fetch_series(sorted(set(search_uids) | {u for uids in uid_links.values() for u in uids}))

    pmid_links = {
        pmid: [series[u].accession for u in uids if u in series] for pmid, uids in uid_links.items()
    }
    searched = [series[u] for u in search_uids if u in series]
    rows = cross_reference(papers, searched, pmid_links, all_series=list(series.values()))
    linked = {a for row in rows for a in row["linked_geo_accessions"]}
    result = {
        "papers": rows,
        "datasets": dataset_rows(list(series.values()), linked),
        "techniques": [t.label for t in chosen],  # empty = all techniques
        "total_papers": total_papers,  # how many match in Europe PMC (papers holds the first max_results)
        "total_datasets": total_datasets,  # how many GEO series match the search
    }
    if future is not None:
        datasets, status = future.result()
        pool.shutdown()
        if "geo" in repo_keys:
            pmids_of: dict[str, list[str]] = {}
            for row in rows:
                for accession in row["linked_geo_accessions"]:
                    if row["pmid"]:
                        pmids_of.setdefault(accession, []).append(row["pmid"])
            geo_datasets = [repositories_mod.geo_dataset(s, pmids_of.get(s.accession, [])) for s in series.values()]
            status.insert(0, {"key": "geo", "repository": "GEO", "found": len(geo_datasets), "total": total_datasets,
                              "seconds": None, "error": "", "note": "Shared with the paper search"})
            datasets = geo_datasets + datasets
        repo = repositories_mod.finalize(datasets, status, author, repo_keys)
        result.update(
            repository_datasets=repo["datasets"], repository_status=repo["status"], not_searched=repo["not_searched"]
        )
    return result


def run_search(
    topic: str | None = None,
    max_results: int = 25,
    author: str | None = None,
    techniques=None,
    sort: str = "relevance",
) -> list[dict]:
    """Search Europe PMC + GEO by `topic` and/or `author`; return the cross-referenced paper rows.

    Several authors can be given separated by ";" (matched with OR).
    """
    return search_all(topic, max_results=max_results, author=author, techniques=techniques, sort=sort)["papers"]
