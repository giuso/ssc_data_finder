# ssc_data_finder

Search the classic omics repositories — GEO, ArrayExpress, ENA/SRA, CELLxGENE,
Human Cell Atlas, PRIDE, MetaboLights, dbGaP, EGA, GWAS Catalog, Zenodo and more
(see [`omics_repositories.csv`](src/ssc_data_finder/repositories/omics_repositories.csv)) —
for datasets on a topic or by an author, each with a link to the paper it was
published in. Alongside, find the published papers on the topic (Europe PMC),
tagged by technique (single-cell RNA-seq, spatial transcriptomics, bulk RNA-seq,
single-cell ATAC-seq/multiome, microarrays), cross-referenced with GEO, and
explore the research centers, authors and datasets behind them.

It comes as a Python package with three ways in: a **GUI** (Streamlit), a
**command-line tool** and an **importable module**.

## Installation

Requires Python 3.9 or newer.

### From GitHub, straight into an environment

```bash
pip install "ssc-data-finder[gui] @ git+https://github.com/giuso/ssc_data_finder.git"
```

Leave out `[gui]` if you only need the module and the command line.

### From a clone (to run or edit the code)

```bash
git clone https://github.com/giuso/ssc_data_finder.git
cd ssc_data_finder
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pip install -e .
```

`requirements.txt` lists the same dependencies as `pyproject.toml`, including
the GUI and Databricks ones. For the notebook, also run `pip install -e ".[notebook]"`.
To save searches to Databricks from a pip install, add the extra: `[gui,databricks]`.

## GUI

```bash
ssc-data-finder-gui            # opens http://localhost:8501
```

Nothing is searched until you enter a topic and/or author and press **Search**
(a bookmarked search URL runs straight away).

- **Search** (sidebar): a topic, an author, or both. By default every paper on
  the topic is returned, whatever technique it uses; optionally restrict the
  search to chosen **techniques**. Choose the **order** (most relevant, newest
  first, most cited) and how many papers to fetch (up to 2000; about 2-3 minutes
  per 1000). The page says how many papers match in total. Topics are matched as
  an exact phrase in title/abstract/keywords; write your own query with quotes or
  `AND`/`OR`/`NOT`. Authors can be "John Varga" or "Varga J"; separate several
  with `;`. All GEO series of the topic are fetched (up to 500).
- **Repositories** (sidebar): which to search (all by default) and how many
  datasets per repository (200). A search takes 1-2 minutes.
- **Filters** (above the tables): organism (Human, Mouse, ...), **technique**
  (as tagged on each paper/dataset — many use several; "Other / not stated" when
  none is mentioned), publication year, and "only
  papers with a linked GEO dataset". They apply to every table, chart and
  network on the page. For the datasets table also: repository, data type,
  "only datasets with a paper" (on by default) and "hide copies of a study
  already listed" (e.g. ArrayExpress/ENA mirrors of a GEO series; on by default).
- **Datasets in repositories** tab: one row per dataset — repository, data type,
  accession (link), title, organism, techniques, samples, open/controlled access —
  with its paper (title, journal, year, PubMed/DOI link) and how the paper was
  found, plus the paper's authors and research centers (from its PubMed record).
  Below it: what each repository returned (or why it failed), and the
  repositories in the list that have no usable search API, with links to search
  them by hand.
- **Papers** tab: title, journal, authors, organisms, research centers, GEO
  datasets (clickable), PubMed/DOI links, CSV download.
- **GEO datasets** tab: every GEO series found, including those whose paper did
  not come up in Europe PMC, each with a **Downloads** page listing every file
  (format, size, how to load it in R/Python, `wget` commands, raw reads in SRA).
- **GEO dataset explorer** tab: reads the full GEO record of each dataset (cached
  in `~/.cache/ssc_data_finder/geo` for a week). Charts of samples by tissue,
  condition and sex, datasets by technology, instrument, file format, lab and
  year; a harmonised table of all samples; and a detailed view of any one dataset.
  Samples can be filtered by tissue, condition and technology.
- **Research centers** and **Authors** networks, built from the papers of the
  datasets, the searched papers, or both (choose above the networks). Nodes are
  colored by **cluster** (groups of densely connected nodes, Louvain communities):
  each of the 7 largest gets a color, a node shape and a name — its most prolific
  member plus the words that set its paper titles apart (e.g. "University Hospital
  Zurich — fibrosis, accessibility, skin"); the legend lists them and the ranking
  table gives each node's cluster. Turn "Color by cluster" off to shade by papers instead.
  Nodes are institutions/authors,
  linked when they share a paper; size and shade show the number of papers. The
  ranking table next to each network lists papers, collaborators and centrality.
  Author names link to a new search for that author, plus PubMed and Google
  Scholar. A searched author and their centers are highlighted in orange.

The address bar always reflects the current search, so searches can be
bookmarked: `http://localhost:8501/?topic=systemic+sclerosis&author=John+Varga&techniques=scrna,spatial&sort=newest`.
`http://localhost:8501/?downloads=GSE264508` opens the downloads page of any GEO series.

## Repository search

| Repository | Searched via | Paper from |
|---|---|---|
| GEO | NCBI E-utilities (shared with the paper search) | PubMed IDs on the record, NCBI links |
| ArrayExpress, ENA/SRA (INSDC projects), EGA, PRIDE, MetaboLights, BioImage Archive | EBI Search | PubMed IDs/DOIs on the record |
| dbGaP | NCBI E-utilities | NCBI links to PubMed |
| CZ CELLxGENE, Human Cell Atlas, Single Cell Expression Atlas, Expression Atlas, cBioPortal, GDC | their catalogue, downloaded and matched locally (cached a day in `~/.cache/ssc_data_finder/catalogues`) | DOI / PubMed ID in the catalogue |
| GWAS Catalog | REST API v2 (trait search) | PubMed ID |
| ENCODE, MGnify, Metabolomics Workbench | their search APIs | references on the record |
| Zenodo, Figshare | their search APIs (datasets only) | the paper the record supplements |

Every dataset is checked for a paper, in this order:

1. the repository record cites it (PubMed ID or DOI; details from PubMed / Europe PMC);
2. the same study in another repository cites it (e.g. an ENA project or ArrayExpress
   E-GEOD copy of a GEO series that lists its PMID);
3. a paper in Europe PMC mentions the accession and has a similar title. Papers that
   only re-use the data are not counted as the dataset's paper.

Datasets with no paper found are kept (not yet published, or not linked anywhere):
the GUI hides them by default, and they are saved to Databricks with the rest.
Topics with quotes or `AND`/`OR` are matched loosely by the repositories with a
simple text search. Searching by author alone works for the repositories that
record authors (GEO, ArrayExpress, ENA, EGA, PRIDE, MetaboLights, CELLxGENE, HCA,
Zenodo, Figshare); results are kept when a submitter or paper author matches.

## Saving searches to Databricks

Searches and their results can be saved to Unity Catalog tables in a Databricks
workspace, written through a SQL warehouse. Nothing is saved unless you ask.

1. Sign in once (opens the browser; no token is stored in the repo):

   ```bash
   databricks auth login --host https://dbc-2c71b55e-af08.cloud.databricks.com --profile ssc-data-finder
   ```

2. In the GUI sidebar open **Databricks** → **Connect**, choose the SQL warehouse
   and catalog (the schema, `ssc_data_finder` by default, is created if needed),
   then **Remember these settings** (kept in `~/.config/ssc_data_finder/databricks.json`).
3. Click **Save this search to Databricks** under the counts. By default the
   unfiltered results are saved — every repository dataset (with or without a
   paper), paper and GEO dataset — with the active filters recorded; tick
   "Only what the filters show" to save just the filtered rows.

Four tables are created on the first save, joined on `search_id`:

| Table | One row per | Main columns |
|---|---|---|
| `searches` | saved search | `saved_at`, `saved_by`, `topic`, `author`, `max_results`, `techniques`, `repositories`, `filters` (JSON), `n_papers`, `n_datasets`, `n_repository_datasets` |
| `repository_datasets` | dataset of a search, any repository | `repository`, `data_type`, `accession`, `url`, `title`, `organisms`, `techniques`, `access`, `published`, `paper_title`, `paper_journal`, `paper_year`, `paper_institutions`, `paper_author_list` (JSON), `paper_pmid`, `paper_doi`, `paper_url`, `paper_linked_via`, `copy_of` |
| `papers` | paper of a search | `pmid`, `doi`, `title`, `journal`, `pub_year`, `authors`, `institutions`, `organisms`, `techniques`, `linked_geo_accessions`, `has_known_dataset` |
| `datasets` | GEO dataset of a search | `accession`, `title`, `organisms`, `techniques`, `n_samples`, `pubmed_ids`, `paper_in_results` |

Columns added in newer versions are added to existing tables automatically on the next save.

```sql
-- Published datasets of the latest saved search, by repository
SELECT repository, accession, title, paper_title, paper_url
FROM ssc_data_finder.repository_datasets
WHERE search_id = (SELECT search_id FROM ssc_data_finder.searches ORDER BY saved_at DESC LIMIT 1)
  AND published AND copy_of IS NULL

-- Papers with a GEO dataset across all saved searches
SELECT s.topic, s.saved_at, p.title, p.linked_geo_accessions
FROM ssc_data_finder.papers p JOIN ssc_data_finder.searches s USING (search_id)
WHERE p.has_known_dataset
```

From the command line add `--save-databricks`; from Python:

```python
from ssc_data_finder import search_all
from ssc_data_finder.databricks_store import DatabricksStore

result = search_all("systemic sclerosis", max_results=50, repositories="all")
DatabricksStore().save_search(result, topic="systemic sclerosis", max_results=50)
```

Settings can also come from environment variables: `SSC_DATABRICKS_HOST`,
`SSC_DATABRICKS_PROFILE`, `SSC_DATABRICKS_WAREHOUSE_ID`, `SSC_DATABRICKS_CATALOG`,
`SSC_DATABRICKS_SCHEMA`.

## Command line

```bash
ssc-data-finder --topic "systemic sclerosis"
ssc-data-finder --topic "systemic sclerosis" --max-results 50 --format csv --output results.csv
ssc-data-finder --topic "systemic sclerosis" --format json
ssc-data-finder --author "John Varga"                              # all their papers
ssc-data-finder --topic "systemic sclerosis" --author "Varga J"    # their papers on the topic
ssc-data-finder --topic "systemic sclerosis" --technique spatial --technique bulk   # only these techniques
ssc-data-finder --topic "systemic sclerosis" --sort cited --max-results 200
ssc-data-finder --topic "systemic sclerosis" --repositories all --datasets-output datasets.csv
ssc-data-finder --author "John Varga" --repositories geo,arrayexpress,pride --save-databricks
```

`--repositories` takes `all` or a comma-separated list of: `geo`, `arrayexpress`,
`ena`, `cellxgene`, `hca`, `scxa`, `gxa`, `bioimages`, `pride`, `metabolights`,
`mwb`, `mgnify`, `encode`, `dbgap`, `ega`, `gwas`, `gdc`, `cbioportal`, `zenodo`,
`figshare`. `--datasets-output` writes the repository datasets (unfiltered) to CSV.

### Techniques

| Key | Technique | Found by |
|---|---|---|
| `scrna` | Single-cell RNA-seq (incl. single-nucleus) | phrases such as "scRNA-seq", "single-nucleus RNA-seq" |
| `spatial` | Spatial transcriptomics | "spatial transcriptomics", Visium, Xenium, CosMx, GeoMx, MERFISH, Slide-seq, Stereo-seq |
| `bulk` | Bulk RNA-seq | "bulk RNA-seq", "RNA-seq", "RNA sequencing"; in GEO the "Expression profiling by high throughput sequencing" type |
| `scatac` | Single-cell ATAC-seq / multiome | "scATAC-seq", "snATAC-seq", "single-cell multiome", ... |
| `microarray` | Expression microarray | "microarray"; in GEO the "Expression profiling by array" type |

Every paper and dataset is tagged with the techniques its title/abstract (or
GEO summary/type) mentions — "Other / not stated" when none — so you can search
everything and filter by technique afterwards. Restricting the search to
techniques (several are combined with OR) instead returns only papers that
mention them anywhere, including the full text. Add a technique by adding an
entry to `techniques.py`.

## Python module

```python
import pandas as pd
from ssc_data_finder import search_all, run_search, fetch_details, institution_graph, author_graph, ranking

result = search_all("systemic sclerosis", max_results=50)        # also: author="John Varga"
spatial = search_all("systemic sclerosis", techniques=["spatial", "bulk"])   # only these techniques
result["total_papers"], result["total_datasets"]                  # how many match in total
newest = search_all("systemic sclerosis", max_results=500, sort="newest")    # also "cited"
papers = pd.DataFrame(result["papers"])                          # one row per paper
datasets = pd.DataFrame(result["datasets"])                      # one row per GEO series

papers[papers["has_known_dataset"]][["title", "linked_geo_accessions", "organisms"]]

# Most active research centers and authors
pd.DataFrame(ranking(institution_graph(result["papers"]))).head(10)
pd.DataFrame(ranking(author_graph(result["papers"]))).head(10)

# Full GEO record of one dataset: samples, characteristics, files
gse = fetch_details("GSE264508")
gse.title, gse.institute, gse.technologies, gse.file_formats
gse.values("disease")                                            # Counter of samples per condition
[(f.name, f.format, f.url) for f in gse.supplementary_files]
```

`run_search(...)` returns just the paper rows (same as `search_all(...)["papers"]`).

```python
from ssc_data_finder import search_all, search_repositories

result = search_all("systemic sclerosis", repositories="all")     # papers + GEO + every repository
datasets = pd.DataFrame(result["repository_datasets"])             # one row per dataset, with its paper
datasets[datasets["published"]][["repository", "accession", "title", "paper_title", "paper_url"]]
pd.DataFrame(result["repository_status"])                          # found / errors per repository

only = search_repositories("systemic sclerosis", repositories=["pride", "ega"])   # repositories only
```

### What "linked dataset" means

Each paper row has the GEO accessions mentioned in its abstract
(`mentioned_geo_accessions`) and the GEO series linked to it
(`linked_geo_accessions`, `has_known_dataset`). A series counts as linked when

- NCBI links it to the paper's PMID (the dataset was deposited with the paper),
- the GEO record lists the paper's PMID,
- the abstract mentions an accession the GEO search also found, or
- the GEO series has (nearly) the same title as the paper.

A paper's `organisms` come from its MeSH tags and its linked datasets, falling
back to words in the abstract ("patients", "mice", ...).

## How it works

- `europepmc.py` — queries the [Europe PMC REST API](https://europepmc.org/RestfulWebService)
  for papers matching the topic/author AND the chosen techniques; parses
  authors, affiliations (normalised to institutions) and MeSH organisms.
- `geo.py` — queries [NCBI E-utilities](https://www.ncbi.nlm.nih.gov/geo/info/geo_paccess.html)
  (`esearch`/`esummary`/`elink` on the `gds` database) for GEO series matching
  the same search and for the series linked to each paper.
- `geo_details.py` — fetches and parses full GEO series/sample records (SOFT text)
  and FTP folder listings (file sizes).
- `core.py` — runs the searches and cross-references papers and datasets.
- `repositories/` — the repository search: `sources.py` (one search per repository),
  `papers.py` (finds each dataset's paper), `omics_repositories.csv` (the list).
- `network.py` — builds the research-center and author graphs (networkx).
- `techniques.py` — the techniques that can be searched, and their search terms.
- `organisms.py`, `query.py` — shared helpers (organism names, query building).
- `databricks_store.py` — saves searches and results to Databricks tables.
- `app.py`, `explorer.py`, `downloads.py`, `databricks_ui.py`, `gui.py` — the Streamlit GUI.
- `cli.py` — the command-line tool.

Institution names are extracted heuristically from free-text affiliations, and
GEO sample characteristics are free text, so the same center or condition can
occasionally appear under two spellings.

NCBI E-utilities allows a higher rate limit with an API key — set
`NCBI_API_KEY` and wire it through if you hit rate limits on larger searches.
