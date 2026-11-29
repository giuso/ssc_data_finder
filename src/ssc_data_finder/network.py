"""Build collaboration networks (research centers, authors) from search result rows."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from itertools import combinations

import networkx as nx


def institution_graph(rows: list[dict]) -> nx.Graph:
    """Institutions as nodes; an edge joins two institutions that co-authored a paper."""
    graph = nx.Graph()
    papers = defaultdict(list)
    for row in rows:
        for inst in row["institutions"]:
            papers[inst].append(row["title"])
        for a, b in combinations(row["institutions"], 2):
            _add_edge(graph, a, b)
    for inst, titles in papers.items():
        graph.add_node(inst, papers=len(titles), titles=titles)
    return graph


def author_graph(rows: list[dict]) -> nx.Graph:
    """Authors as nodes; an edge joins two authors who share a paper."""
    graph = nx.Graph()
    papers = defaultdict(list)
    institutions = defaultdict(Counter)
    for row in rows:
        names = list(dict.fromkeys(a["name"] for a in row["authors"]))
        for author in row["authors"]:
            institutions[author["name"]].update(author["institutions"])
        for name in names:
            papers[name].append(row["title"])
        for a, b in combinations(names, 2):
            _add_edge(graph, a, b)
    for name, titles in papers.items():
        top = institutions[name].most_common(1)
        graph.add_node(
            name,
            papers=len(titles),
            titles=titles,
            institution=top[0][0] if top else None,
        )
    return graph


def top_nodes(graph: nx.Graph, n: int) -> nx.Graph:
    """Keep the `n` nodes with most papers (ties broken by number of collaborators)."""
    ranked = sorted(graph.nodes, key=lambda v: (graph.nodes[v]["papers"], graph.degree(v)), reverse=True)
    return graph.subgraph(ranked[:n]).copy()


def ranking(graph: nx.Graph) -> list[dict]:
    """One row per node: paper count, collaborator count and centrality, best first."""
    centrality = nx.degree_centrality(graph) if len(graph) > 1 else {v: 0.0 for v in graph}
    out = [
        {
            "name": v,
            "papers": data["papers"],
            "collaborators": graph.degree(v),
            "centrality": round(centrality[v], 3),
            **({"institution": data.get("institution")} if "institution" in data else {}),
        }
        for v, data in graph.nodes(data=True)
    ]
    return sorted(out, key=lambda r: (r["papers"], r["collaborators"]), reverse=True)


def _add_edge(graph: nx.Graph, a: str, b: str) -> None:
    if graph.has_edge(a, b):
        graph[a][b]["weight"] += 1
    else:
        graph.add_edge(a, b, weight=1)


# --- Clusters (communities) ---------------------------------------------------------------

MIN_CLUSTER = 3  # smaller groups are lumped into "Other"
STOPWORDS = set(
    """with from that this into their than were have been using during between among within after
    patients patient study studies analysis analyses based role roles associated systemic sclerosis
    scleroderma disease diseases expression cells cell human humans novel reveals revealed identifies
    identified identification multiple data through cohort cohorts clinical model models mice mouse
    versus their there these those very shows show showed shown followed following index upregulated
    downregulated contributes contribute contribution emerging global gene genes genetic molecular
    profiling profile profiles signature signatures single sequencing level levels factor factors
    increased decreased related function functional response responses effect effects mechanism
    mechanisms pathway pathways potential promotes promote induced induces inducing regulates
    regulation regulating characterization landscape atlas insights approach large small high type
    types specific distinct common early late independent across subsets subset population
    populations activity activation dysregulated dysregulation new evidence among under over both
    case cases control controls healthy individuals subjects associations association""".split()
)


def find_clusters(graph: nx.Graph, max_clusters: int = 7) -> tuple[dict[str, int], list[dict]]:
    """Group densely connected nodes (Louvain communities, weighted by shared papers).

    Returns (cluster index per node, one summary per cluster), clusters ordered by number of papers.
    Only the `max_clusters` largest groups of at least MIN_CLUSTER nodes get an index (0, 1, ...); the
    rest get -1 ("Other"). Each summary has a name: the cluster's most prolific node plus the words
    that set its paper titles apart from the rest of the network.
    """
    if graph.number_of_nodes() == 0:
        return {}, []
    communities = nx.community.louvain_communities(graph, weight="weight", seed=1)
    communities = [c for c in communities if len(c) >= MIN_CLUSTER]
    papers_of = lambda c: len({t for v in c for t in graph.nodes[v]["titles"]})  # noqa: E731
    communities = sorted(communities, key=lambda c: (papers_of(c), len(c)), reverse=True)[:max_clusters]

    all_titles = {t for _, d in graph.nodes(data=True) for t in d["titles"]}
    overall = Counter(w for t in all_titles for w in _title_words(t))
    cluster_of = {v: -1 for v in graph}
    summaries = []
    for i, members in enumerate(communities):
        for v in members:
            cluster_of[v] = i
        ranked = sorted(members, key=lambda v: (graph.nodes[v]["papers"], graph.degree(v)), reverse=True)
        titles = {t for v in members for t in graph.nodes[v]["titles"]}
        words = Counter(w for t in titles for w in _title_words(t))
        # Distinctive = common in this cluster's titles, rarer in the rest of the network (in >= 2 titles).
        outside = max(1, len(all_titles) - len(titles))

        def score(w: str) -> float:
            p_in = words[w] / len(titles)
            p_out = (overall[w] - words[w] + 0.5) / outside
            return p_in * math.log(p_in / p_out)

        scored = sorted((w for w, n in words.items() if n >= 2 and score(w) > 0), key=score, reverse=True)
        keywords = scored[:3]
        lead = ranked[0]
        summaries.append(
            {
                "cluster": i,
                "name": lead + (f" · {', '.join(keywords)}" if keywords else ""),
                "lead": lead,
                "keywords": keywords,
                "nodes": len(members),
                "papers": len(titles),
                "top_members": ranked[:5],
            }
        )
    return cluster_of, summaries


def _title_words(title: str) -> set[str]:
    import re

    words = re.findall(r"[a-z][a-z0-9-]{3,}", (title or "").lower())
    return {w for w in words if w not in STOPWORDS}
