"""Save searches and their results to Databricks (Unity Catalog tables, written through a SQL warehouse).

Sign in once with the Databricks CLI (browser login, nothing stored in this repo):

    databricks auth login --host https://<workspace>.cloud.databricks.com --profile ssc-data-finder

then, from Python:

    from ssc_data_finder import search_all
    from ssc_data_finder.databricks_store import DatabricksStore

    result = search_all("systemic sclerosis", max_results=50)
    DatabricksStore().save_search(result, topic="systemic sclerosis", max_results=50)

Four tables are created on first save in `<catalog>.<schema>`:
  searches             one row per saved search (who, when, topic, author, filters, counts)
  papers               one row per paper of a search      (joined on search_id)
  datasets             one row per GEO dataset of a search (joined on search_id)
  repository_datasets  one row per dataset found in any repository, with its paper (joined on search_id)
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_HOST = "https://dbc-2c71b55e-af08.cloud.databricks.com"
DEFAULT_PROFILE = "ssc-data-finder"
DEFAULT_SCHEMA = "ssc_data_finder"
SETTINGS_FILE = Path.home() / ".config" / "ssc_data_finder" / "databricks.json"
ROWS_PER_INSERT = 40
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

TABLES = {
    "searches": """
        search_id STRING NOT NULL,
        saved_at TIMESTAMP,
        saved_by STRING,
        topic STRING,
        author STRING,
        max_results INT,
        techniques ARRAY<STRING> COMMENT 'techniques searched',
        filters STRING COMMENT 'JSON: filters active in the GUI when saved',
        n_papers INT,
        n_datasets INT,
        app_version STRING,
        repositories ARRAY<STRING> COMMENT 'repositories searched',
        n_repository_datasets INT
    """,
    "papers": """
        search_id STRING NOT NULL,
        pmid STRING,
        doi STRING,
        title STRING,
        journal STRING,
        pub_year INT,
        authors ARRAY<STRING>,
        authors_detail STRING COMMENT 'JSON: [{name, institutions}]',
        institutions ARRAY<STRING>,
        organisms ARRAY<STRING>,
        techniques ARRAY<STRING> COMMENT 'techniques mentioned in title/abstract',
        mentioned_geo_accessions ARRAY<STRING>,
        linked_geo_accessions ARRAY<STRING>,
        has_known_dataset BOOLEAN
    """,
    "datasets": """
        search_id STRING NOT NULL,
        accession STRING,
        url STRING,
        title STRING,
        organisms ARRAY<STRING>,
        techniques ARRAY<STRING>,
        n_samples INT,
        pubmed_ids ARRAY<STRING>,
        paper_in_results BOOLEAN
    """,
    "repository_datasets": """
        search_id STRING NOT NULL,
        repository STRING,
        data_type STRING,
        accession STRING,
        url STRING,
        title STRING,
        organisms ARRAY<STRING>,
        techniques ARRAY<STRING>,
        n_samples INT,
        release_year INT,
        access STRING COMMENT 'open or controlled',
        submitters ARRAY<STRING>,
        published BOOLEAN COMMENT 'a paper was found for this dataset',
        paper_title STRING,
        paper_journal STRING,
        paper_year INT,
        paper_authors STRING,
        paper_author_list STRING COMMENT 'JSON: [{name, institutions}]',
        paper_institutions ARRAY<STRING> COMMENT 'research centers of the paper',
        paper_pmid STRING,
        paper_doi STRING,
        paper_url STRING,
        paper_linked_via STRING COMMENT 'how the paper was found',
        other_papers ARRAY<STRING>,
        related_accessions ARRAY<STRING>,
        copy_of STRING COMMENT 'primary record of the same study, when also in the results'
    """,
}


@dataclass
class DatabricksSettings:
    """Where to save. Stored in ~/.config/ssc_data_finder/databricks.json (no secrets in it).

    Environment variables override the file: SSC_DATABRICKS_HOST, SSC_DATABRICKS_PROFILE,
    SSC_DATABRICKS_WAREHOUSE_ID, SSC_DATABRICKS_CATALOG, SSC_DATABRICKS_SCHEMA.
    """

    host: str = DEFAULT_HOST
    profile: str = DEFAULT_PROFILE
    warehouse_id: str = ""
    catalog: str = ""
    schema: str = DEFAULT_SCHEMA

    @classmethod
    def load(cls) -> DatabricksSettings:
        settings = cls()
        if SETTINGS_FILE.exists():
            try:
                stored = json.loads(SETTINGS_FILE.read_text())
                settings = cls(**{k: v for k, v in stored.items() if k in asdict(settings)})
            except (ValueError, TypeError):
                pass
        for name in asdict(settings):
            env = os.environ.get(f"SSC_DATABRICKS_{name.upper()}")
            if env:
                setattr(settings, name, env)
        return settings

    def save(self) -> None:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(asdict(self), indent=2))

    @property
    def complete(self) -> bool:
        return bool(self.warehouse_id and self.catalog and self.schema)

    def table(self, name: str) -> str:
        for part in (self.catalog, self.schema):
            if not IDENTIFIER_RE.match(part or ""):
                raise ValueError(f"Invalid catalog/schema name: {part!r} (letters, digits and _ only)")
        return f"`{self.catalog}`.`{self.schema}`.`{name}`"


@dataclass
class DatabricksStore:
    settings: DatabricksSettings = field(default_factory=DatabricksSettings.load)

    def __post_init__(self) -> None:
        self._client = None

    # --- Connection ------------------------------------------------------------

    @property
    def client(self):
        if self._client is None:
            from databricks.sdk import WorkspaceClient  # optional dependency: pip install ".[databricks]"

            self._client = WorkspaceClient(profile=self.settings.profile, host=self.settings.host)
        return self._client

    def whoami(self) -> str:
        """The signed-in user's name; fails with a clear error if not logged in."""
        return self.client.current_user.me().user_name

    def list_warehouses(self) -> list[dict]:
        return [
            {"id": w.id, "name": w.name, "state": w.state.value if w.state else ""}
            for w in self.client.warehouses.list()
        ]

    def list_catalogs(self) -> list[str]:
        return [c.name for c in self.client.catalogs.list() if c.name]

    def table_url(self, name: str) -> str:
        """Catalog Explorer page of one of the tables."""
        return f"{self.settings.host.rstrip('/')}/explore/data/{self.settings.catalog}/{self.settings.schema}/{name}"

    # --- Writing ---------------------------------------------------------------

    def ensure_tables(self) -> None:
        """Create the schema/tables if needed, and add columns that newer versions introduced."""
        self._run(f"CREATE SCHEMA IF NOT EXISTS `{self.settings.catalog}`.`{self.settings.schema}`")
        for name, columns in TABLES.items():
            table = self.settings.table(name)
            self._run(f"CREATE TABLE IF NOT EXISTS {table} ({columns}) COMMENT 'ssc_data_finder: saved {name}'")
            existing = {row[0].lower() for row in self._run(f"DESCRIBE TABLE {table}") if row and row[0]}
            missing = [(col, type_) for col, type_ in _column_defs(columns) if col.lower() not in existing]
            if missing:
                self._run(f"ALTER TABLE {table} ADD COLUMNS ({', '.join(f'{c} {t}' for c, t in missing)})")

    def save_search(
        self,
        result: dict,
        topic: str | None = None,
        author: str | None = None,
        max_results: int | None = None,
        filters: dict | None = None,
        techniques: list[str] | None = None,
    ) -> str:
        """Save one search (`search_all(...)` output) and return its search_id.

        `techniques` defaults to the ones recorded in `result` (search_all adds them).
        """
        if not self.settings.complete:
            raise ValueError("Databricks is not configured: set a SQL warehouse, catalog and schema first.")
        self.ensure_tables()
        search_id = str(uuid.uuid4())
        papers, datasets = result.get("papers", []), result.get("datasets", [])
        repository_datasets = result.get("repository_datasets", [])

        self._insert(
            "searches",
            [
                {
                    "search_id": search_id,
                    "saved_by": self.whoami(),
                    "topic": topic or None,
                    "author": author or None,
                    "max_results": max_results,
                    "techniques": list(techniques or result.get("techniques") or []),
                    "filters": json.dumps(filters) if filters else None,
                    "n_papers": len(papers),
                    "n_datasets": len(datasets),
                    "app_version": _app_version(),
                    "repositories": sorted({s["repository"] for s in result.get("repository_status", []) if s.get("key")}),
                    "n_repository_datasets": len(repository_datasets),
                }
            ],
            extra={"saved_at": "current_timestamp()"},
        )
        self._insert(
            "papers",
            [
                {
                    "search_id": search_id,
                    "pmid": p.get("pmid"),
                    "doi": p.get("doi"),
                    "title": p.get("title"),
                    "journal": p.get("journal"),
                    "pub_year": int(p["pub_year"]) if str(p.get("pub_year") or "").isdigit() else None,
                    "authors": [a["name"] for a in p.get("authors", [])],
                    "authors_detail": json.dumps(p.get("authors", [])),
                    "institutions": p.get("institutions", []),
                    "organisms": p.get("organisms", []),
                    "techniques": p.get("techniques", []),
                    "mentioned_geo_accessions": p.get("mentioned_geo_accessions", []),
                    "linked_geo_accessions": p.get("linked_geo_accessions", []),
                    "has_known_dataset": bool(p.get("has_known_dataset")),
                }
                for p in papers
            ],
        )
        self._insert(
            "datasets",
            [
                {
                    "search_id": search_id,
                    "accession": d.get("accession"),
                    "url": d.get("url"),
                    "title": d.get("title"),
                    "organisms": d.get("organisms", []),
                    "techniques": d.get("techniques", []),
                    "n_samples": d.get("n_samples"),
                    "pubmed_ids": d.get("pubmed_ids", []),
                    "paper_in_results": bool(d.get("paper_in_results")),
                }
                for d in datasets
            ],
        )
        columns = _column_defs(TABLES["repository_datasets"])
        self._insert(
            "repository_datasets",
            [
                {
                    "search_id": search_id,
                    **{
                        col: _cell(d.get(col), type_)
                        for col, type_ in columns
                        if col != "search_id"
                    },
                }
                for d in repository_datasets
            ],
        )
        return search_id

    def recent_searches(self, limit: int = 20) -> list[dict]:
        rows = self._run(
            f"SELECT search_id, saved_at, saved_by, topic, author, n_papers, n_datasets "
            f"FROM {self.settings.table('searches')} ORDER BY saved_at DESC LIMIT {int(limit)}"
        )
        columns = ["search_id", "saved_at", "saved_by", "topic", "author", "n_papers", "n_datasets"]
        return [dict(zip(columns, r)) for r in rows]

    # --- SQL helpers -----------------------------------------------------------

    def _insert(self, table: str, rows: list[dict], extra: dict[str, str] | None = None) -> None:
        """INSERT rows with named parameters (lists become ARRAY<STRING>); `extra` adds SQL expressions."""
        extra = extra or {}
        # Parameter types come from the table definition, not the values: in one VALUES list a column must
        # have one type, and a missing value (NULL) would otherwise be sent as STRING next to INTs.
        declared = dict(_column_defs(TABLES[table])) if table in TABLES else {}
        # Keep each statement to ~600 parameters, so wide tables send fewer rows per INSERT.
        per_insert = max(1, min(ROWS_PER_INSERT, 600 // max(1, len(rows[0]) if rows else 1)))
        for start in range(0, len(rows), per_insert):
            chunk = rows[start : start + per_insert]
            columns = list(chunk[0]) + list(extra)
            params, values_sql = [], []
            for i, row in enumerate(chunk):
                cells = []
                for col, value in row.items():
                    name = f"{col}_{i}"
                    if isinstance(value, list):
                        params.append(_param(name, json.dumps([str(v) for v in value]), "STRING"))
                        cells.append(f"from_json(:{name}, 'ARRAY<STRING>')")
                    else:
                        type_ = declared.get(col) or _sql_type(value)
                        params.append(_param(name, _coerce(value, type_), type_))
                        cells.append(f":{name}")
                cells += list(extra.values())
                values_sql.append("(" + ", ".join(cells) + ")")
            self._run(
                f"INSERT INTO {self.settings.table(table)} ({', '.join(columns)}) VALUES {', '.join(values_sql)}",
                params,
            )

    def _run(self, statement: str, parameters: list | None = None) -> list[list]:
        from databricks.sdk.service.sql import StatementState

        api = self.client.statement_execution
        response = api.execute_statement(
            statement,
            self.settings.warehouse_id,
            parameters=parameters or None,
            wait_timeout="50s",  # long enough for a stopped serverless warehouse to start
        )
        while response.status and response.status.state in (StatementState.PENDING, StatementState.RUNNING):
            time.sleep(2)
            response = api.get_statement(response.statement_id)
        state = response.status.state if response.status else None
        if state != StatementState.SUCCEEDED:
            error = response.status.error.message if response.status and response.status.error else state
            raise RuntimeError(f"Databricks SQL failed: {error}")
        return (response.result.data_array or []) if response.result else []


def _column_defs(columns: str) -> list[tuple[str, str]]:
    """(name, type) pairs from a TABLES definition, without NOT NULL / COMMENT."""
    out = []
    for line in columns.strip().splitlines():
        m = re.match(r"\s*(\w+)\s+([A-Z]+(?:<[A-Z]+>)?)", line)
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def _cell(value, type_: str):
    """A repository_datasets value in the shape its column expects."""
    if type_.startswith("ARRAY"):
        return list(value or [])
    if type_ == "INT":
        return int(value) if str(value or "").strip().isdigit() else None
    if type_ == "BOOLEAN":
        return bool(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value) if value else None
    return None if value in (None, "") else str(value)


def _coerce(value, type_: str):
    """Make a value fit its column type (e.g. "16" -> 16 for INT, junk -> NULL)."""
    if value is None:
        return None
    if type_ == "INT":
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if type_ == "BOOLEAN":
        return bool(value)
    return value


def _param(name: str, value, type_: str):
    from databricks.sdk.service.sql import StatementParameterListItem

    if isinstance(value, bool):
        value = "true" if value else "false"
    return StatementParameterListItem(name=name, value=None if value is None else str(value), type=type_)


def _sql_type(value) -> str:
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, int):
        return "INT"
    return "STRING"


def _app_version() -> str:
    try:
        from importlib.metadata import version

        return version("ssc-data-finder")
    except Exception:
        return "unknown"
