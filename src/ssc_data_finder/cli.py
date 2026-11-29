"""CLI: find published papers (single-cell RNA-seq, spatial, bulk, ...) and cross-reference GEO datasets."""
from __future__ import annotations

import csv
import json
import sys

import click

from ssc_data_finder.core import search_all
from ssc_data_finder.europepmc import SORT_ORDERS
from ssc_data_finder.repositories import DEFAULT_LIMIT, SOURCES
from ssc_data_finder.techniques import TECHNIQUES


@click.command()
@click.option("--topic", default=None, help='Topic/keyword to search, e.g. "systemic sclerosis"')
@click.option("--author", default=None, help='Author name, e.g. "John Varga" or "Varga J"; several separated by ";"')
@click.option(
    "--technique",
    "techniques",
    multiple=True,
    type=click.Choice(list(TECHNIQUES)),
    help="Only papers/datasets using these technique(s); repeat for several. Default: all papers. "
    + "; ".join(f"{k} = {t.label}" for k, t in TECHNIQUES.items()),
)
@click.option(
    "--sort",
    type=click.Choice(list(SORT_ORDERS)),
    default="relevance",
    show_default=True,
    help="Which papers come first when more match than --max-results.",
)
@click.option("--max-results", default=25, show_default=True, help="Max papers/datasets to fetch per source.")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "json", "csv"]),
    default="table",
    show_default=True,
)
@click.option("--output", type=click.Path(), default=None, help="Write results to this file instead of stdout.")
@click.option(
    "--repositories",
    default=None,
    help='Also search the omics repositories: "all" or a comma-separated list of: ' + ", ".join(SOURCES) + ".",
)
@click.option("--repository-limit", default=DEFAULT_LIMIT, show_default=True, help="Max datasets per repository.")
@click.option(
    "--datasets-output",
    type=click.Path(),
    default=None,
    help="Write the repository datasets (one row per dataset, with its paper; unfiltered) to this CSV file.",
)
@click.option(
    "--save-databricks",
    is_flag=True,
    help="Also save the search and its results to Databricks (configure it first in the GUI or via SSC_DATABRICKS_* variables).",
)
def main(
    topic: str | None,
    author: str | None,
    techniques: tuple[str, ...],
    sort: str,
    max_results: int,
    output_format: str,
    output: str | None,
    repositories: str | None,
    repository_limit: int,
    datasets_output: str | None,
    save_databricks: bool,
) -> None:
    """Find papers on a topic and/or by an author, cross-reference GEO, and optionally search the omics repositories."""
    if not topic and not author:
        raise click.UsageError("Give --topic, --author, or both.")
    label = " by ".join(x for x in (topic and f"'{topic}'", author) if x)
    names = ", ".join(TECHNIQUES[k].label for k in techniques) if techniques else "all techniques"
    click.echo(f"Searching Europe PMC and GEO ({names}) for {label}...", err=True)
    if datasets_output and not repositories:
        repositories = "all"
    result = search_all(
        topic,
        max_results=max_results,
        author=author,
        techniques=list(techniques) or None,
        sort=sort,
        repositories=repositories,
        repository_limit=repository_limit,
    )
    click.echo(f"{len(result['papers'])} of {result['total_papers']} matching papers ({sort}).", err=True)
    if repositories:
        repo_rows = result["repository_datasets"]
        click.echo(
            f"{len(repo_rows)} repository datasets, {sum(r['published'] for r in repo_rows)} with a paper:", err=True
        )
        for s in result["repository_status"]:
            click.echo(f"  {s['repository']:<30} {s['found']:>5}  {s['error'] or s['note']}", err=True)
        if datasets_output:
            with open(datasets_output, "w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=list(repo_rows[0].keys()) if repo_rows else [])
                writer.writeheader()
                for r in repo_rows:
                    writer.writerow({k: ";".join(map(str, v)) if isinstance(v, list) else v for k, v in r.items()})
            click.echo(f"Wrote {len(repo_rows)} repository datasets to {datasets_output}", err=True)
    rows = result["papers"]
    if save_databricks:
        from ssc_data_finder.databricks_store import DatabricksStore

        store = DatabricksStore()
        search_id = store.save_search(result, topic=topic, author=author, max_results=max_results)
        click.echo(f"Saved to Databricks as search {search_id}: {store.table_url('searches')}", err=True)

    if output_format == "json":
        text = json.dumps(rows, indent=2)
    elif output_format == "csv":
        buf = sys.stdout if output is None else open(output, "w", newline="")
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()) if rows else [])
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    **row,
                    "mentioned_geo_accessions": ";".join(row["mentioned_geo_accessions"]),
                    "linked_geo_accessions": ";".join(row["linked_geo_accessions"]),
                    "authors": ";".join(a["name"] for a in row["authors"]),
                    "institutions": ";".join(row["institutions"]),
                    "organisms": ";".join(row["organisms"]),
                    "techniques": ";".join(row["techniques"]),
                }
            )
        if output is not None:
            buf.close()
            click.echo(f"Wrote {len(rows)} rows to {output}", err=True)
        return
    else:
        lines = [f"Found {len(rows)} papers for {label}:\n"]
        for row in rows:
            flag = "[dataset]" if row["has_known_dataset"] else ""
            lines.append(f"- {row['title']} ({row['pub_year']}, {row['journal']}) {flag}")
            if row["pmid"]:
                lines.append(f"    PMID: {row['pmid']}")
            if row["techniques"]:
                lines.append(f"    Techniques: {', '.join(row['techniques'])}")
            if row["linked_geo_accessions"]:
                lines.append(f"    GEO: {', '.join(row['linked_geo_accessions'])}")
        text = "\n".join(lines)

    if output:
        with open(output, "w") as f:
            f.write(text)
        click.echo(f"Wrote results to {output}", err=True)
    else:
        click.echo(text)


if __name__ == "__main__":
    main()
