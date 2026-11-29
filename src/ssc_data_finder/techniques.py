"""Experimental techniques a search can target, with the terms that find them in papers and in GEO.

Add a technique by adding an entry to TECHNIQUES; everything else (GUI, CLI, Python, Databricks) picks it up.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Technique:
    key: str
    label: str
    # Phrases searched in Europe PMC (papers) and GEO (dataset titles/descriptions).
    phrases: tuple[str, ...]
    # Optional GEO "DataSet Type" filter, e.g. bulk RNA-seq = "Expression profiling by high throughput sequencing".
    geo_dataset_type: str | None = None
    # Regex used to tag a paper/dataset with this technique from its title + abstract/summary.
    pattern: str = ""

    def matches(self, text: str) -> bool:
        return bool(re.search(self.pattern, text or "", re.IGNORECASE))


TECHNIQUES: dict[str, Technique] = {
    t.key: t
    for t in [
        Technique(
            key="scrna",
            label="Single-cell RNA-seq",
            phrases=(
                "single-cell RNA sequencing",
                "single cell RNA sequencing",
                "single-cell RNA-seq",
                "scRNA-seq",
                "single-cell transcriptomics",
                "single-nucleus RNA sequencing",
                "single-nucleus RNA-seq",
                "snRNA-seq",
            ),
            pattern=r"single[- ](cell|nucle(us|i))[- ]RNA|sc-?RNA-?seq|sn-?RNA-?seq|single[- ]cell transcriptom",
        ),
        Technique(
            key="spatial",
            label="Spatial transcriptomics",
            phrases=(
                "spatial transcriptomics",
                "spatial transcriptomic",
                "spatial transcriptome",
                "spatial gene expression",
                "Visium",
                "Xenium",
                "CosMx",
                "GeoMx",
                "MERFISH",
                "Slide-seq",
                "Stereo-seq",
            ),
            pattern=r"spatial(ly resolved)? (transcriptom|gene expression|RNA)|visium|xenium|cosmx|geomx|merfish|slide-?seq|stereo-?seq",
        ),
        Technique(
            key="bulk",
            label="Bulk RNA-seq",
            phrases=("bulk RNA sequencing", "bulk RNA-seq", "bulk transcriptomic", "RNA-seq", "RNA sequencing"),
            geo_dataset_type="Expression profiling by high throughput sequencing",
            # Any RNA-seq that is not explicitly single-cell/single-nucleus/spatial.
            pattern=r"bulk[- ]RNA|bulk transcriptom|(?<!sc)(?<!sn)(?<!single-cell )(?<!single cell )\bRNA-?seq\b|(?<!single-cell )(?<!single cell )(?<!single-nucleus )\bRNA sequencing",
        ),
        Technique(
            key="scatac",
            label="Single-cell ATAC-seq / multiome",
            phrases=("single-cell ATAC-seq", "scATAC-seq", "snATAC-seq", "single-cell chromatin accessibility", "single-cell multiome"),
            pattern=r"sc-?ATAC|sn-?ATAC|single[- ](cell|nucleus) ATAC|single[- ]cell chromatin accessibility|multiome",
        ),
        Technique(
            key="microarray",
            label="Expression microarray",
            phrases=("microarray", "gene expression array", "expression profiling by array"),
            geo_dataset_type="Expression profiling by array",
            pattern=r"microarray|expression array|affymetrix|genechip|beadchip",
        ),
    ]
}

# No restriction by default: a search returns every paper/dataset on the topic, each tagged with
# the techniques it mentions (see `detect`), and the GUI filters on those tags.
DEFAULT_TECHNIQUES: tuple[str, ...] = ()
OTHER = "Other / not stated"  # tag for results that mention none of the techniques


def resolve(techniques) -> list[Technique]:
    """Keys (or labels) -> Technique objects; None/empty means no restriction (empty list)."""
    if isinstance(techniques, str):
        techniques = [t for t in re.split(r"[,;]", techniques) if t.strip()]
    keys = list(techniques or DEFAULT_TECHNIQUES)
    by_label = {t.label.lower(): t for t in TECHNIQUES.values()}
    out = []
    for k in keys:
        t = TECHNIQUES.get(str(k).strip().lower()) or by_label.get(str(k).strip().lower())
        if t is None:
            raise ValueError(f"Unknown technique {k!r}; choose from: {', '.join(TECHNIQUES)}")
        if t not in out:
            out.append(t)
    return out


def europepmc_clause(techniques) -> str:
    """Query clause restricting to `techniques`; empty string when there is no restriction."""
    chosen = resolve(techniques)
    if not chosen:
        return ""
    return "(" + " OR ".join(f'"{p}"' for t in chosen for p in t.phrases) + ")"


def geo_clause(techniques) -> str:
    """GEO term restricting to `techniques`; empty string when there is no restriction."""
    if not resolve(techniques):
        return ""
    parts = []
    for t in resolve(techniques):
        if t.geo_dataset_type:
            parts.append(f'"{t.geo_dataset_type}"[DataSet Type]')
        else:
            parts.append("(" + " OR ".join(f'"{p}"' for p in t.phrases) + ")")
    return "(" + " OR ".join(parts) + ")"


def detect(text: str, techniques=None) -> list[str]:
    """Labels of the (searched) techniques mentioned in `text`, e.g. a title + abstract."""
    return [t.label for t in resolve(techniques or list(TECHNIQUES)) if t.matches(text)]
