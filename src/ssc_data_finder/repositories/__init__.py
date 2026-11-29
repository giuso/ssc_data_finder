"""Search the classic omics repositories (see omics_repositories.csv) by topic and/or author.

    from ssc_data_finder.repositories import search_repositories

    result = search_repositories("systemic sclerosis")
    result["datasets"]      # one row per dataset, with the paper it was published in (paper_url, ...)
    result["status"]        # per repository: how many found, errors
    result["not_searched"]  # repositories in the list without a usable search API (links to search by hand)

Every dataset found is returned ("unfiltered"); `published` says whether a paper was found for it.
"""
from __future__ import annotations

import csv
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ssc_data_finder.query import author_matches, split_authors
from ssc_data_finder.repositories.base import Dataset
from ssc_data_finder.repositories.papers import _norm, add_authors, link_papers
from ssc_data_finder.repositories.sources import SOURCES, Source, geo_dataset

DEFAULT_LIMIT = 200  # datasets per repository
CSV_PATH = Path(__file__).with_name("omics_repositories.csv")

__all__ = ["SOURCES", "DEFAULT_LIMIT", "search_repositories", "collect", "finalize", "geo_dataset", "catalogue", "not_searched"]


def catalogue() -> list[dict]:
    """The repository list (omics_repositories.csv): data type, repository, role, notes, link."""
    with CSV_PATH.open(newline="") as f:
        return list(csv.DictReader(f))


def not_searched(keys=None) -> list[dict]:
    """Repositories from the list that are not searched: one entry per repository, with its data types."""
    covered = {name for k in resolve(keys) for name in SOURCES[k].covers}
    out: dict[str, dict] = {}
    for row in catalogue():
        if row["Repository"] in covered:
            continue
        entry = out.setdefault(
            row["Repository"], {"repository": row["Repository"], "data_types": [], "notes": row["Notes"], "link": row["Link"]}
        )
        entry["data_types"].append(row["Data type"])
    return list(out.values())


def resolve(keys) -> list[str]:
    if keys is None or keys == "all":
        return list(SOURCES)
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split(",") if k.strip()]
    by_name = {s.name.lower(): s.key for s in SOURCES.values()}
    out = []
    for k in keys:
        key = k if k in SOURCES else by_name.get(str(k).lower())
        if key is None:
            raise ValueError(f"Unknown repository {k!r}; choose from: {', '.join(SOURCES)}")
        out.append(key)
    return list(dict.fromkeys(out))


def _run(source: Source, topic, author, limit) -> tuple[list[Dataset], dict]:
    status = {"key": source.key, "repository": source.name, "found": 0, "total": None, "seconds": 0.0, "error": "", "note": source.note}
    if source.needs_topic and not (topic and topic.strip()):
        status["note"] = "Needs a topic (cannot search by author alone)"
        return [], status
    start = time.time()
    try:
        datasets, total = source.search(topic, author, limit)
        status.update(found=len(datasets), total=total)
    except Exception as exc:  # one repository failing shouldn't sink the search
        datasets = []
        status["error"] = f"{type(exc).__name__}: {exc}"[:300]
    status["seconds"] = round(time.time() - start, 1)
    return datasets, status


def collect(
    topic=None, author=None, repositories=None, limit: int = DEFAULT_LIMIT, link: bool = False
) -> tuple[list[Dataset], list[dict]]:
    """Query the repositories in parallel; returns (datasets, status per repository).

    `link=True` also starts looking up their papers (finished by `finalize`).
    """
    sources = [SOURCES[k] for k in resolve(repositories)]
    with ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:
        results = list(pool.map(lambda s: _run(s, topic, author, limit), sources))
    datasets = [d for ds, _ in results for d in ds]
    if link:
        link_papers(datasets, final=False)
    return datasets, [s for _, s in results]


def finalize(datasets: list[Dataset], status: list[dict], author=None, repositories=None) -> dict:
    """Link papers, apply the author to repositories that can't search by author, flag copies."""
    link_papers(datasets)

    queries = split_authors(author)
    if queries:
        def by_author(d: Dataset) -> bool:
            names = list(d.submitters) + [n.strip() for n in ((d.paper or {}).get("authors") or "").rstrip(".").split(",")]
            return d.author_checked or any(author_matches(n, q) for n in names if n for q in queries)

        kept = [d for d in datasets if by_author(d)]
        dropped = len(datasets) - len(kept)
        datasets = kept
        for s in status:
            s["found"] = sum(d.repository == s["repository"] for d in datasets)
        if dropped:
            status.append({"key": "", "repository": "(author filter)", "found": 0, "total": None, "seconds": 0.0,
                           "error": "", "note": f"{dropped} datasets dropped: neither submitter nor paper author matches"})

    _flag_copies(datasets)
    add_authors(datasets)
    return {
        "datasets": [d.to_row() for d in datasets],
        "status": status,
        "not_searched": not_searched(repositories),
    }


# A copy is the same deposit mirrored by another archive: ArrayExpress E-GEOD-n of GEO GSEn, an ENA project
# created for a GEO series, an EGA record of a dbGaP study. Curated portals (CELLxGENE, HCA, atlases) re-analyse
# the data and are not counted as copies.
PRIMARY = {"GEO": ("ArrayExpress", "ENA / SRA"), "ArrayExpress": ("ENA / SRA",), "dbGaP": ("EGA",)}


def _flag_copies(datasets: list[Dataset]) -> None:
    primaries = {}
    for d in datasets:
        if d.repository in PRIMARY:
            primaries[(_norm(d.accession))] = d
    for d in datasets:
        for key in [d.accession, *d.related]:
            p = primaries.get(_norm(key))
            if p is not None and p is not d and d.repository in PRIMARY.get(p.repository, ()):
                d.copy_of = f"{p.repository} {p.accession}"
                break


def search_repositories(topic=None, author=None, repositories=None, limit: int = DEFAULT_LIMIT) -> dict:
    """Search the repositories by topic and/or author; one row per dataset with its paper.

    `repositories`: keys from SOURCES (default: all). `limit`: datasets per repository.
    """
    if not (topic and topic.strip()) and not split_authors(author):
        raise ValueError("Give a topic, an author, or both.")
    datasets, status = collect(topic, author, repositories, limit)
    return finalize(datasets, status, author, repositories)
