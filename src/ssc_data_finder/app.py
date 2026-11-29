"""Streamlit GUI: datasets in the omics repositories with their papers, the Europe PMC papers, GEO, and
research-center and author collaboration networks.

Run with `ssc-data-finder-gui` (or `streamlit run src/ssc_data_finder/app.py`).
"""
from __future__ import annotations

import html
from urllib.parse import quote, urlencode

import networkx as nx
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from pyvis.network import Network

from ssc_data_finder import databricks_ui, downloads, explorer, network
from ssc_data_finder.organisms import NOT_STATED, ordered
from ssc_data_finder.europepmc import SORT_ORDERS
from ssc_data_finder.repositories import DEFAULT_LIMIT as REPOSITORY_LIMIT, SOURCES
from ssc_data_finder.techniques import DEFAULT_TECHNIQUES, OTHER, TECHNIQUES

SORT_LABELS = {"relevance": "Most relevant", "newest": "Newest first", "cited": "Most cited"}
from ssc_data_finder.core import search_all
from ssc_data_finder.geo import geo_url
from ssc_data_finder.query import author_matches, last_initials, split_authors

# Sequential blue ramp (light -> dark), steps 250..650 of the reference palette.
# Darker = more papers; the lightest step still clears 2:1 on the light surface.
NODE_RAMP = ["#86b6ef", "#5598e7", "#2a78d6", "#1c5cab", "#104281"]
NODE_RAMP_DARK = ["#184f95", "#256abf", "#3987e5", "#6da7ec", "#9ec5f4"]
SURFACE = {"light": "#fcfcfb", "dark": "#1a1a19"}
TEXT = {"light": "#0b0b0b", "dark": "#f0efec"}
EDGE = {"light": "#c3c2b7", "dark": "#52514e"}
# Categorical slot 2 (orange): the searched author(s) and their research centers.
HIGHLIGHT = {"light": "#eb6834", "dark": "#d95926"}
LABELLED_NODES = 12
# Clusters: categorical slots 1-7 of the reference palette, in fixed order (largest cluster first), each
# paired with its own node shape so a cluster never depends on color alone. Smaller groups are gray "Other".
CLUSTER_COLORS = {
    "light": ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"],
    "dark": ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef"],
}
CLUSTER_SHAPES = ["dot", "square", "triangle", "diamond", "star", "triangleDown", "hexagon"]
SHAPE_GLYPHS = {"dot": "●", "square": "■", "triangle": "▲", "diamond": "◆", "star": "★", "triangleDown": "▼", "hexagon": "⬢"}
OTHER_CLUSTER = {"light": "#b1b0a6", "dark": "#6b6a65"}

st.set_page_config(page_title="Data Finder", layout="wide")


@st.cache_data(ttl=3600, show_spinner=False)
def search(
    topic: str,
    author: str,
    max_results: int,
    techniques: tuple[str, ...],
    sort: str,
    repositories: tuple[str, ...],
    repository_limit: int,
) -> dict:
    return search_all(
        topic or None,
        max_results=max_results,
        author=author or None,
        techniques=list(techniques),
        sort=sort,
        repositories=list(repositories),
        repository_limit=repository_limit,
    )


def geo_link(accessions: list[str]) -> str | None:
    """One clickable cell for any number of GEO accessions.

    A single accession links to its GEO page, several to a GEO search listing them all.
    The "#GSE1, GSE2" fragment is ignored by NCBI and only feeds the cell's display text.
    """
    if not accessions:
        return None
    if len(accessions) == 1:
        url = geo_url(accessions[0])
    else:
        url = "https://www.ncbi.nlm.nih.gov/gds/?term=" + quote(" OR ".join(f"{a}[ACCN]" for a in accessions))
    return f"{url}#{', '.join(accessions)}"


def pubmed_link(pmids: list[str]) -> str | None:
    if not pmids:
        return None
    if len(pmids) == 1:
        url = f"https://pubmed.ncbi.nlm.nih.gov/{pmids[0]}/"
    else:
        url = "https://pubmed.ncbi.nlm.nih.gov/?term=" + quote(" OR ".join(f"{p}[uid]" for p in pmids))
    return f"{url}#{', '.join(pmids)}"


LINK_TEXT = r"#(.+)$"  # display the fragment written by geo_link/pubmed_link


def paper_link(row: dict) -> str | None:
    """Paper URL with a fragment naming it (PMID / DOI), shown as the cell text."""
    if not row["paper_url"]:
        return None
    label = f"PMID {row['paper_pmid']}" if row["paper_pmid"] else (f"doi:{row['paper_doi']}" if row["paper_doi"] else "Europe PMC")
    return f"{row['paper_url']}#{label}"


def short_names(author_list: list[dict], fallback: str = "") -> str:
    names = [a["name"] for a in author_list] or [n.strip() for n in fallback.split(",") if n.strip()]
    return ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")


def dataset_paper_rows(repo_rows: list[dict], exclude_pmids: set[str]) -> list[dict]:
    """The papers of the repository datasets, one row each, shaped like the Europe PMC paper rows the
    networks are built from (title, authors with research centers, institutions)."""
    out, seen = [], set(exclude_pmids)
    for d in repo_rows:
        key = d["paper_pmid"] or d["paper_doi"]
        if not d["published"] or not d.get("paper_author_list") or not key or key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "title": d["paper_title"],
                "pmid": d["paper_pmid"],
                "authors": d["paper_author_list"],
                "institutions": d.get("paper_institutions") or [],
            }
        )
    return out


def repository_table(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Repository": [r["repository"] for r in rows],
            "Data type": [r["data_type"] for r in rows],
            "Accession": [f"{r['url']}#{r['accession']}" for r in rows],
            "Title": [r["title"] for r in rows],
            "Organism": [", ".join(r["organisms"]) for r in rows],
            "Techniques": [", ".join(r["techniques"]) for r in rows],
            "Samples": [r["n_samples"] for r in rows],
            "Access": [r["access"] for r in rows],
            "Paper": [r["paper_title"] for r in rows],
            "Authors": [short_names(r.get("paper_author_list") or [], r["paper_authors"]) for r in rows],
            "Research centers": ["; ".join(r.get("paper_institutions") or []) for r in rows],
            "Journal": [r["paper_journal"] for r in rows],
            "Year": [str(r["paper_year"] or "") for r in rows],
            "Paper link": [paper_link(r) for r in rows],
            "Found via": [r["paper_linked_via"] for r in rows],
            "Copy of": [r["copy_of"] for r in rows],
        }
    )


def theme() -> str:
    try:
        return st.context.theme.type or "light"
    except AttributeError:
        return "light"


def results_table(rows: list[dict]) -> pd.DataFrame:
    def short_authors(authors: list[dict]) -> str:
        names = [a["name"] for a in authors]
        return ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")

    return pd.DataFrame(
        {
            "Title": [r["title"] for r in rows],
            "Year": [r["pub_year"] for r in rows],
            "Journal": [r["journal"] or "" for r in rows],
            "Authors": [short_authors(r["authors"]) for r in rows],
            "Organism": [", ".join(r["organisms"]) for r in rows],
            "Techniques": [", ".join(r["techniques"]) for r in rows],
            "Research centers": ["; ".join(r["institutions"]) for r in rows],
            "GEO datasets": [geo_link(r["linked_geo_accessions"]) for r in rows],
            "GEO in abstract": [geo_link(r["mentioned_geo_accessions"]) for r in rows],
            "Dataset": [r["has_known_dataset"] for r in rows],
            "PubMed": [f"https://pubmed.ncbi.nlm.nih.gov/{r['pmid']}/" if r["pmid"] else None for r in rows],
            "DOI": [f"https://doi.org/{r['doi']}" if r["doi"] else None for r in rows],
        }
    )


def technique_filter(papers: list[dict], datasets: list[dict]) -> set[str] | None:
    """Technique pills (as tagged on each paper/dataset). None when nothing is excluded or only one technique."""
    counts: dict[str, int] = {}
    for item in papers + datasets:
        for technique in item["techniques"] or [OTHER]:
            counts[technique] = counts.get(technique, 0) + 1
    order = [t.label for t in TECHNIQUES.values()] + [OTHER]
    options = sorted(counts, key=lambda t: order.index(t) if t in order else len(order))
    if len(options) < 2:
        return None
    selected = st.pills(
        "Technique",
        options,
        selection_mode="multi",
        default=options,
        key="techniques_" + "_".join(options),
        help="Kept if they mention any selected technique (from the title/abstract, or GEO's dataset type). "
        f"Many papers use several techniques; '{OTHER}' = none of them is mentioned.",
    )
    if not selected or set(selected) == set(options):
        return None
    return set(selected)


def organism_filter(papers: list[dict], datasets: list[dict]) -> set[str] | None:
    """Organism pills, most common first. Returns the selected set, or None when nothing is excluded."""
    counts: dict[str, int] = {}
    for item in papers + datasets:
        for organism in item["organisms"] or [NOT_STATED]:
            counts[organism] = counts.get(organism, 0) + 1
    options = ordered(o for o in counts if o != NOT_STATED) + ([NOT_STATED] if NOT_STATED in counts else [])
    selected = st.pills(
        "Organism",
        options,
        selection_mode="multi",
        default=options,
        key="organisms_" + "_".join(options),  # reset when a new search brings different organisms
        help="Papers and datasets are kept if they involve any selected organism. "
        "Paper organisms come from MeSH tags, linked GEO datasets, or the abstract.",
    )
    if not selected or set(selected) == set(options):
        return None
    return set(selected)


def searched_nodes(rows: list[dict], author: str) -> tuple[set[str], set[str]]:
    """Author names matching the searched author(s), and every research center they list."""
    queries = split_authors(author)
    names, centers = set(), set()
    for row in rows:
        for a in row["authors"]:
            if any(author_matches(a["name"], q) for q in queries):
                names.add(a["name"])
                centers.update(a["institutions"])
    return names, centers


def render_graph(
    graph: nx.Graph,
    mode: str,
    highlight: set[str],
    height: int = 620,
    cluster_of: dict[str, int] | None = None,
    clusters: list[dict] | None = None,
) -> None:
    """Blue ramp by paper count; or, with `cluster_of`, one color + shape per cluster (searched nodes ringed)."""
    ramp = NODE_RAMP_DARK if mode == "dark" else NODE_RAMP
    max_papers = max(d["papers"] for _, d in graph.nodes(data=True))
    labelled = {r["name"] for r in network.ranking(graph)[:LABELLED_NODES]} | highlight
    if cluster_of is not None:
        labelled |= {c["lead"] for c in clusters or []}  # each cluster's lead is always named

    net = Network(
        height=f"{height}px",
        width="100%",
        bgcolor=SURFACE[mode],
        font_color=TEXT[mode],
        cdn_resources="remote",
    )
    for node, data in graph.nodes(data=True):
        step = round((data["papers"] - 1) / max(max_papers - 1, 1) * (len(ramp) - 1))
        tooltip = [node, f"{data['papers']} paper(s) · {graph.degree(node)} collaborator(s)"]
        if data.get("institution"):
            tooltip.append(data["institution"])
        tooltip += [f"• {t[:90]}" for t in data["titles"][:5]]
        if len(data["titles"]) > 5:
            tooltip.append(f"… and {len(data['titles']) - 5} more")
        size = 8 + 22 * (data["papers"] / max_papers) ** 0.5
        if cluster_of is None:
            net.add_node(
                node,
                label=node if node in labelled else " ",
                title="\n".join(tooltip),
                size=size,
                color={
                    "background": HIGHLIGHT[mode] if node in highlight else ramp[step],
                    "border": SURFACE[mode],
                    "highlight": HIGHLIGHT[mode] if node in highlight else ramp[-1],
                },
                borderWidth=2,
            )
            continue
        index = cluster_of.get(node, -1)
        fill = CLUSTER_COLORS[mode][index] if index >= 0 else OTHER_CLUSTER[mode]
        name = clusters[index]["name"] if index >= 0 else "Other (small groups)"
        tooltip.insert(1, f"Cluster {index + 1}: {name}" if index >= 0 else name)
        searched = node in highlight
        net.add_node(
            node,
            label=node if node in labelled else " ",
            title="\n".join(tooltip),
            size=size,
            shape=CLUSTER_SHAPES[index] if index >= 0 else "dot",
            color={
                "background": fill,
                # Searched author/center: a ring in the text color instead of a fill, so the cluster color stays.
                "border": TEXT[mode] if searched else SURFACE[mode],
                "highlight": {"background": fill, "border": TEXT[mode]},
            },
            borderWidth=4 if searched else 2,
        )
    for a, b, data in graph.edges(data=True):
        net.add_edge(a, b, value=data["weight"], color=EDGE[mode], title=f"{data['weight']} shared paper(s)")
    net.barnes_hut(gravity=-6000, spring_length=140, overlap=0.4)
    net.set_edge_smooth("continuous")
    components.html(net.generate_html(), height=height + 20)


def cluster_legend(clusters: list[dict], mode: str, others: int) -> None:
    """Legend under the network: shape + color swatch, number, name, size and top members."""
    lines = []
    for c in clusters:
        i = c["cluster"]
        swatch = (
            f'<span style="color:{CLUSTER_COLORS[mode][i]};font-size:1.1em">{SHAPE_GLYPHS[CLUSTER_SHAPES[i]]}</span>'
        )
        members = ", ".join(c["top_members"][1:4])
        lines.append(
            f"{swatch} **{i + 1}. {html.escape(c['lead'])}**"
            + (f" — {html.escape(', '.join(c['keywords']))}" if c["keywords"] else "")
            + f" <small>({c['nodes']} nodes, {c['papers']} papers"
            + (f"; also {html.escape(members)}" if members else "")
            + ")</small>"
        )
    if others:
        lines.append(
            f'<span style="color:{OTHER_CLUSTER[mode]}">●</span> Other: {others} nodes in small groups'
        )
    st.markdown("  \n".join(lines), unsafe_allow_html=True)


def app_search_url(author: str, topic: str = "") -> str:
    """Link back into this app that runs a new search (read from st.query_params on load)."""
    techniques = ",".join(st.session_state.get("techniques", DEFAULT_TECHNIQUES))
    return "?" + urlencode({"author": author, "topic": topic, "techniques": techniques}) + f"#{author}"


def author_link_columns(ranking: pd.DataFrame, topic: str) -> pd.DataFrame:
    names = list(ranking["name"])
    links = {
        "name": [app_search_url(n) for n in names],
        "in_topic": [app_search_url(n, topic) for n in names] if topic else None,
        "pubmed": ["https://pubmed.ncbi.nlm.nih.gov/?term=" + quote(f'"{last_initials(n)}"[Author]') for n in names],
        "scholar": ["https://scholar.google.com/scholar?q=" + quote(f'author:"{n}"') for n in names],
    }
    return ranking.assign(**{k: v for k, v in links.items() if v is not None})


def network_section(
    title: str,
    caption: str,
    graph: nx.Graph,
    default_n: int,
    key: str,
    mode: str,
    highlight: set[str],
    author_links: bool = False,
) -> None:
    st.subheader(title)
    st.caption(caption)
    if graph.number_of_nodes() == 0:
        st.info("No affiliation data for these papers.")
        return
    total = graph.number_of_nodes()
    if total > 5:
        n = st.slider(
            "Nodes shown (most papers first)", min_value=5, max_value=total, value=min(default_n, total), key=key
        )
    else:  # too few for a slider (min must be below max): show them all
        n = total
    by_cluster = st.toggle(
        "Color by cluster", value=True, key=f"{key}_clusters",
        help="Groups of densely connected nodes (Louvain communities, found on the whole network). "
        "Each is named after its most prolific member and the words that set its paper titles apart. "
        "Off: shade by number of papers.",
    )
    # Searched author(s) and their centers are always shown, whatever the slider says.
    shown = graph.subgraph(set(network.top_nodes(graph, n)) | (highlight & set(graph))).copy()
    cluster_of, clusters = network.find_clusters(graph) if by_cluster else (None, [])
    ranking = pd.DataFrame(network.ranking(graph))
    if by_cluster:
        ranking.insert(
            0, "cluster",
            [f"{SHAPE_GLYPHS[CLUSTER_SHAPES[cluster_of[v]]]} {cluster_of[v] + 1}" if cluster_of[v] >= 0 else "·"
             for v in ranking["name"]],
        )
    if highlight:
        ranking.insert(0, "searched", ranking["name"].isin(highlight))
    if author_links:
        ranking = author_link_columns(ranking, st.session_state.topic)
    order = [c for c in ["cluster", "searched", "name", "in_topic", "pubmed", "scholar", "papers", "collaborators",
                         "centrality", "institution"] if c in ranking]
    left, right = st.columns([2, 1])
    with left:
        render_graph(shown, mode, highlight, cluster_of=cluster_of, clusters=clusters)
        if by_cluster:
            cluster_legend(clusters, mode, sum(1 for v in cluster_of.values() if v < 0))
    with right:
        st.dataframe(
            ranking,
            hide_index=True,
            height=620,
            column_order=order,
            column_config={
                "cluster": st.column_config.TextColumn("Cluster", help="Cluster number and shape (see the legend)"),
                "searched": st.column_config.CheckboxColumn("★", help="Searched author / their research center"),
                "name": st.column_config.LinkColumn(
                    "Name", display_text=r"#(.+)$", help="Opens a new search for this author (all topics)"
                )
                if author_links
                else "Name",
                "in_topic": st.column_config.LinkColumn(
                    "Search", display_text="in topic", help="This author's papers on the current topic"
                ),
                "pubmed": st.column_config.LinkColumn("PubMed", display_text="PubMed"),
                "scholar": st.column_config.LinkColumn("Scholar", display_text="Scholar"),
                "papers": st.column_config.NumberColumn("Papers"),
                "collaborators": st.column_config.NumberColumn("Collaborators", help="Distinct co-author nodes"),
                "centrality": st.column_config.ProgressColumn(
                    "Centrality", help="Share of the network directly connected", min_value=0.0, max_value=1.0
                ),
                "institution": "Main research center",
            },
        )


# --- Downloads page: "?downloads=GSExxxx" (opened from the GEO tables) ---------
if st.query_params.get("downloads"):
    downloads.render(st.query_params["downloads"])
    st.stop()

# --- Sidebar: search controls ------------------------------------------------
with st.sidebar:
    st.header("Search")
    with st.form("search"):
        topic = st.text_input(
            "Topic",
            value=st.query_params.get("topic", ""),
            placeholder="e.g. systemic sclerosis",
            help="Exact phrase; use quotes or AND/OR/NOT for your own query",
        )
        author = st.text_input(
            "Author",
            value=st.query_params.get("author", ""),
            placeholder="e.g. John Varga or Varga J",
            help='Optional. Several authors separated by ";". With a topic, finds that author\'s papers on the topic.',
        )
        url_techniques = [k for k in st.query_params.get("techniques", "").split(",") if k in TECHNIQUES]
        technique_keys = st.multiselect(
            "Restrict to techniques (optional)",
            list(TECHNIQUES),
            default=url_techniques or list(DEFAULT_TECHNIQUES),
            format_func=lambda k: TECHNIQUES[k].label,
            placeholder="All techniques",
            help="Empty = every paper on the topic, each tagged with the techniques it mentions "
            "(filter them with Technique above the tables). Choose techniques to search only papers using them.",
        )
        url_sort = st.query_params.get("sort", "relevance")
        sort = st.selectbox(
            "Order",
            list(SORT_ORDERS),
            index=list(SORT_ORDERS).index(url_sort) if url_sort in SORT_ORDERS else 0,
            format_func=SORT_LABELS.get,
            help="Which papers come first when there are more than 'Max papers'.",
        )
        max_results = st.number_input(
            "Max papers",
            min_value=5,
            max_value=2000,
            value=50,
            step=50,
            help="Papers fetched from Europe PMC (all GEO series of the topic are fetched, up to 500). "
            "Large searches take a while: about 2-3 minutes per 1000 papers.",
        )
        url_repos = [k for k in st.query_params.get("repos", "").split(",") if k in SOURCES]
        repository_keys = st.multiselect(
            "Repositories",
            list(SOURCES),
            default=url_repos or list(SOURCES),
            format_func=lambda k: SOURCES[k].name,
            help="Searched for datasets on the topic/author; each dataset is shown with the paper it was published in. "
            "Repositories without a public search API are listed under the datasets table.",
        )
        repository_limit = st.number_input(
            "Max datasets per repository",
            min_value=10,
            max_value=1000,
            value=REPOSITORY_LIMIT,
            step=50,
            help="Most relevant first, where the repository ranks them.",
        )
        submitted = st.form_submit_button("Search", type="primary", width="stretch")
databricks_ui.sidebar_settings()

if submitted and not topic.strip() and not author.strip():
    st.sidebar.error("Enter a topic, an author, or both.")
    submitted = False

# Nothing is searched until you press Search - except when the address bar holds a search (bookmark/link).
from_url = "rows" not in st.session_state and bool(topic.strip() or author.strip())
if not submitted and "rows" not in st.session_state and not from_url:
    st.title("Data Finder")
    st.info(
        "Enter a **topic** and/or an **author** in the sidebar and press **Search**. "
        "The repositories (GEO, ArrayExpress, ENA/SRA, CELLxGENE, PRIDE, ...) are searched for datasets, "
        "each with the paper it was published in, alongside the published papers on the topic."
    )
    st.stop()

if submitted or from_url:
    label = " by ".join(x for x in (topic.strip() and f"'{topic.strip()}'", author.strip()) if x)
    with st.spinner(f"Searching Europe PMC and {len(repository_keys) or 1} repositories for {label}… (a few minutes)"):
        try:
            result = search(
                topic.strip(), author.strip(), int(max_results), tuple(technique_keys), sort,
                tuple(repository_keys), int(repository_limit),
            )
            st.session_state.rows = result["papers"]
            st.session_state.datasets = result["datasets"]
            st.session_state.repo_rows = result.get("repository_datasets", [])
            st.session_state.repo_status = result.get("repository_status", [])
            st.session_state.not_searched = result.get("not_searched", [])
            st.session_state.repositories = list(repository_keys)
            st.session_state.topic = topic.strip()
            st.session_state.author = author.strip()
            st.session_state.max_results = int(max_results)
            st.session_state.techniques = list(technique_keys)
            st.session_state.sort = sort
            st.session_state.total_papers = result.get("total_papers")
            st.session_state.total_datasets = result.get("total_datasets")
            st.session_state.pop("databricks_last_save", None)
            # Keep the address bar in sync so a search can be bookmarked or shared.
            st.query_params.from_dict(
                {
                    "topic": topic.strip(),
                    "author": author.strip(),
                    "techniques": ",".join(st.session_state.techniques),
                    "sort": sort,
                    **({"repos": ",".join(repository_keys)} if set(repository_keys) != set(SOURCES) else {}),
                }
            )
        except Exception as exc:  # network/API failures shouldn't kill the page
            st.error(f"Search failed: {exc}")
            st.stop()

all_rows = st.session_state.rows
all_datasets = st.session_state.datasets
all_repo = st.session_state.get("repo_rows", [])
mode = theme()

st.title("Data Finder")
searched = [f"Topic: **{st.session_state.topic}**"] if st.session_state.topic else []
if st.session_state.author:
    searched.append(f"Author: **{st.session_state.author}**")
if st.session_state.techniques:
    searched.append("Only: **" + ", ".join(TECHNIQUES[k].label for k in st.session_state.techniques) + "**")
else:
    searched.append("All techniques")
st.caption(" · ".join(searched + [f"{len(st.session_state.get('repositories', []))} repositories + Europe PMC papers"]))

# --- Filters: one row, applied to every table, chart and network below ---------
f_org, f_tech = st.columns(2, vertical_alignment="bottom")
with f_org:
    selected_organisms = organism_filter(all_rows, all_datasets + all_repo)
with f_tech:
    selected_techniques = technique_filter(all_rows, all_datasets + all_repo)
f_year, f_geo = st.columns(2, vertical_alignment="bottom")
with f_year:
    years = sorted(
        {int(r["pub_year"]) for r in all_rows if str(r["pub_year"] or "").isdigit()}
        | {int(d["paper_year"] or d["release_year"]) for d in all_repo if d["paper_year"] or d["release_year"]}
    )
    if len(years) > 1:
        year_range = st.slider("Publication year", years[0], years[-1], (years[0], years[-1]), key=f"years_{years[0]}_{years[-1]}")
    else:
        year_range = None
with f_geo:
    only_datasets = st.toggle("Only papers with a linked GEO dataset", value=False)
f_repo, f_type = st.columns(2, vertical_alignment="bottom")
with f_repo:
    repo_options = sorted({d["repository"] for d in all_repo}, key=lambda r: [s.name for s in SOURCES.values()].index(r) if r in [s.name for s in SOURCES.values()] else 99)
    selected_repos = st.multiselect(
        "Repository", repo_options, default=repo_options, key="repos_" + "_".join(repo_options),
        help="Datasets table only.",
    ) if repo_options else []
with f_type:
    type_options = sorted({d["data_type"] for d in all_repo})
    selected_types = st.multiselect(
        "Data type", type_options, default=type_options, key="types_" + "_".join(type_options),
        help="Datasets table only. Single-cell/spatial when the record says so, else the repository's kind of data.",
    ) if type_options else []
f_pub, f_copy = st.columns(2, vertical_alignment="bottom")
with f_pub:
    only_published = st.toggle(
        "Only datasets with a paper", value=True,
        help="Off: also datasets for which no paper was found (not yet published, or not linked anywhere). "
        "Saving to Databricks keeps them either way unless you tick 'Only what the filters show'.",
    )
with f_copy:
    hide_copies = st.toggle(
        "Hide copies of a study already listed", value=True,
        help="E.g. ArrayExpress E-GEOD records and ENA projects mirroring a GEO series in the table.",
    )


def keep_item(item: dict) -> bool:
    """Organism and technique filters, shared by papers and datasets."""
    if selected_organisms is not None and not set(item["organisms"] or [NOT_STATED]) & selected_organisms:
        return False
    if selected_techniques is not None and not set(item["techniques"] or [OTHER]) & selected_techniques:
        return False
    return True


def keep_paper(r: dict) -> bool:
    if not keep_item(r):
        return False
    if year_range and str(r["pub_year"] or "").isdigit() and not year_range[0] <= int(r["pub_year"]) <= year_range[1]:
        return False
    return r["has_known_dataset"] or not only_datasets


def keep_repo(d: dict) -> bool:
    if not keep_item(d) or d["repository"] not in selected_repos or d["data_type"] not in selected_types:
        return False
    if only_published and not d["published"]:
        return False
    if hide_copies and d["copy_of"]:
        return False
    year = d["paper_year"] or d["release_year"]
    return not (year_range and year and not year_range[0] <= int(year) <= year_range[1])


rows = [r for r in all_rows if keep_paper(r)]
datasets = [d for d in all_datasets if keep_item(d)]
repo_rows = [d for d in all_repo if keep_repo(d)]

# Networks: the papers of the shown repository datasets (authors/centers from PubMed) and/or the searched papers.
network_sources = {
    "both": "Dataset papers + searched papers",
    "datasets": "Papers of the datasets",
    "papers": "Searched papers (Europe PMC)",
}
network_source = st.session_state.get("network_source", "both")
dataset_papers = dataset_paper_rows(repo_rows, set() if network_source == "datasets" else {r["pmid"] for r in rows if r["pmid"]})
network_rows = {"both": rows + dataset_papers, "datasets": dataset_papers, "papers": rows}[network_source]
centers = network.institution_graph(network_rows)
authors = network.author_graph(network_rows)
searched_authors, searched_centers = searched_nodes(network_rows, st.session_state.author)
highlight_note = " Orange = the searched author(s) and their research centers." if searched_authors else ""

c0, c1, c2, c3, c4 = st.columns(5)
c0.metric(
    "Repository datasets", len(repo_rows),
    help=f"{sum(d['published'] for d in all_repo)} of {len(all_repo)} found have a paper",
)
c1.metric("Papers", len(rows))
c2.metric("With linked GEO dataset", sum(r["has_known_dataset"] for r in rows))
c3.metric("Research centers", centers.number_of_nodes())
c4.metric("Authors", authors.number_of_nodes())
total_papers = st.session_state.get("total_papers")
if total_papers and total_papers > len(all_rows):
    st.caption(
        f"Showing the {len(all_rows):,} {SORT_LABELS[st.session_state.get('sort', 'relevance')].lower()} "
        f"of **{total_papers:,}** matching papers. Raise 'Max papers' in the sidebar to fetch more."
    )

databricks_ui.save_button(
    full_result={
        "papers": all_rows,
        "datasets": all_datasets,
        "repository_datasets": all_repo,
        "repository_status": st.session_state.get("repo_status", []),
    },
    shown_result={
        "papers": rows,
        "datasets": datasets,
        "repository_datasets": repo_rows,
        "repository_status": st.session_state.get("repo_status", []),
    },
    search={
        "topic": st.session_state.topic,
        "author": st.session_state.author,
        "max_results": st.session_state.get("max_results"),
        "techniques": [TECHNIQUES[k].label for k in st.session_state.techniques],
    },
    filters={
        "organisms": sorted(selected_organisms) if selected_organisms else "all",
        "years": list(year_range) if year_range else None,
        "only_papers_with_geo_dataset": only_datasets,
        "techniques": sorted(selected_techniques) if selected_techniques else "all",
        "order": st.session_state.get("sort", "relevance"),
        "repositories": selected_repos if set(selected_repos) != set(repo_options) else "all",
        "data_types": selected_types if set(selected_types) != set(type_options) else "all",
        "only_datasets_with_paper": only_published,
        "hide_copies": hide_copies,
    },
)

# --- Results tables ----------------------------------------------------------
file_stem = "_".join(filter(None, [st.session_state.topic, st.session_state.author])).replace(" ", "_")
repo_tab, papers_tab, datasets_tab, explorer_tab = st.tabs(
    [f"Datasets in repositories ({len(repo_rows)})", f"Papers ({len(rows)})", f"GEO datasets ({len(datasets)})", "GEO dataset explorer"]
)

with repo_tab:
    st.caption(
        "One row per dataset found in the repositories, with the paper it was published in. "
        "'Found via' says how: cited by the repository record, cited by the same study in another repository, "
        "or a paper mentioning the accession (Europe PMC). Click column headers to sort."
    )
    rt = repository_table(repo_rows)
    st.dataframe(
        rt,
        hide_index=True,
        width="stretch",
        column_config={
            "Accession": st.column_config.LinkColumn(display_text=LINK_TEXT, help="Opens the record in its repository"),
            "Title": st.column_config.TextColumn(width="large"),
            "Paper": st.column_config.TextColumn(width="large"),
            "Paper link": st.column_config.LinkColumn(display_text=LINK_TEXT, help="PubMed, else DOI, else Europe PMC"),
            "Samples": st.column_config.NumberColumn(help="Samples/assays/cases, as the repository counts them"),
            "Copy of": st.column_config.TextColumn(help="Primary record of the same study, also in the results"),
        },
    )
    st.download_button(
        "Download CSV",
        rt.assign(
            Accession=[d["accession"] for d in repo_rows],
            URL=[d["url"] for d in repo_rows],
            **{
                "Paper link": [d["paper_url"] for d in repo_rows],
                "PMID": [d["paper_pmid"] for d in repo_rows],
                "DOI": [d["paper_doi"] for d in repo_rows],
                "Paper authors": [d["paper_authors"] for d in repo_rows],
            },
        ).to_csv(index=False).encode(),
        file_name=f"{file_stem}_repository_datasets.csv",
        mime="text/csv",
        key="repo_csv",
    )
    status = st.session_state.get("repo_status", [])
    failed = [s for s in status if s["error"]]
    with st.expander(
        f"Repositories searched ({len([s for s in status if s['key']])})" + (f" · {len(failed)} failed" if failed else ""),
        expanded=bool(failed),
    ):
        st.dataframe(
            pd.DataFrame(
                {
                    "Repository": [s["repository"] for s in status],
                    "Found": [s["found"] for s in status],
                    "Matching in total": [s["total"] for s in status],
                    "Seconds": [s["seconds"] for s in status],
                    "Note / error": [s["error"] or s["note"] for s in status],
                }
            ),
            hide_index=True,
            width="stretch",
        )
    missing = st.session_state.get("not_searched", [])
    if missing:
        with st.expander(f"Not searched: {len(missing)} repositories without a usable search API"):
            st.markdown(
                "\n".join(
                    f"- [{m['repository']}]({m['link']}) — {', '.join(dict.fromkeys(m['data_types']))}"
                    + (f" ({m['notes']})" if m["notes"] else "")
                    for m in missing
                )
            )

with papers_tab:
    df = results_table(rows)
    st.dataframe(
        df,
        hide_index=True,
        width="stretch",
        column_config={
            "Title": st.column_config.TextColumn(width="large"),
            "Year": st.column_config.TextColumn(width="small"),
            "GEO datasets": st.column_config.LinkColumn(
                display_text=LINK_TEXT, help="GEO series deposited with this paper (linked by NCBI or confirmed by the GEO search)"
            ),
            "GEO in abstract": st.column_config.LinkColumn(
                display_text=LINK_TEXT, help="Accessions written in the abstract (may include re-used public data)"
            ),
            "Dataset": st.column_config.CheckboxColumn(help="At least one GEO series is linked to this paper"),
            "PubMed": st.column_config.LinkColumn(display_text="PubMed"),
            "DOI": st.column_config.LinkColumn(display_text="DOI"),
        },
    )
    export = df.assign(
        **{
            "GEO datasets": [", ".join(r["linked_geo_accessions"]) for r in rows],
            "GEO in abstract": [", ".join(r["mentioned_geo_accessions"]) for r in rows],
        }
    )
    st.download_button(
        "Download CSV", export.to_csv(index=False).encode(), file_name=f"{file_stem}_papers.csv", mime="text/csv"
    )

with datasets_tab:
    st.caption(
        "Every GEO series found by the GEO search or linked by NCBI to one of the papers. "
        "Series whose paper is not in the Papers tab are papers found through GEO."
    )
    ds = pd.DataFrame(
        {
            "Accession": [d["url"] for d in datasets],
            "Title": [d["title"] for d in datasets],
            "Organism": [", ".join(d["organisms"]) for d in datasets],
            "Techniques": [", ".join(d["techniques"]) for d in datasets],
            "Samples": [d["n_samples"] for d in datasets],
            "Paper (PubMed)": [pubmed_link(d["pubmed_ids"]) for d in datasets],
            "Paper in Papers tab": [d["paper_in_results"] for d in datasets],
            "Downloads": [downloads.downloads_url(d["accession"]) for d in datasets],
        }
    )
    st.dataframe(
        ds,
        hide_index=True,
        width="stretch",
        column_config={
            "Accession": st.column_config.LinkColumn(display_text=r"acc=(GSE\d+)"),
            "Title": st.column_config.TextColumn(width="large"),
            "Paper (PubMed)": st.column_config.LinkColumn(
                display_text=LINK_TEXT, help="Papers the GEO record cites; empty if none published yet"
            ),
            "Paper in Papers tab": st.column_config.CheckboxColumn(),
            "Downloads": st.column_config.LinkColumn(
                display_text="files", help="Opens a page listing every file you can download, with sizes"
            ),
        },
    )
    st.download_button(
        "Download CSV",
        ds.assign(
            Accession=[d["accession"] for d in datasets],
            Downloads=[d["url"].replace("query/acc.cgi", "download/") for d in datasets],
            **{"Paper (PubMed)": [", ".join(d["pubmed_ids"]) for d in datasets]},
        ).to_csv(index=False).encode(),
        file_name=f"{file_stem}_geo_datasets.csv",
        mime="text/csv",
        key="datasets_csv",
    )

with explorer_tab:
    explorer.render(datasets, mode, selected_organisms)

# --- Networks ----------------------------------------------------------------
st.radio(
    "Networks built from",
    list(network_sources),
    format_func=network_sources.get,
    horizontal=True,
    key="network_source",
    help="Dataset papers = the papers of the datasets shown in the first tab (authors and affiliations from PubMed). "
    "Searched papers = the Papers tab. Both = each paper once. The filters above apply.",
)
network_section(
    "Research centers",
    "Each node is an institution; an edge means the two co-authored a paper. "
    "Bigger and darker = more papers. Hover for details, drag to rearrange, scroll to zoom." + highlight_note,
    centers,
    default_n=40,
    key="centers_n",
    mode=mode,
    highlight=searched_centers,
)
network_section(
    "Authors",
    "Each node is an author; an edge means they share a paper. "
    "Bigger and darker = more papers. Hover for the author's main research center and papers. "
    "In the table, click a name to search that author (opens a new tab)." + highlight_note,
    authors,
    default_n=60,
    key="authors_n",
    mode=mode,
    highlight=searched_authors,
    author_links=True,
)
