"""GUI pieces for saving searches to Databricks: sidebar settings and the Save button."""
from __future__ import annotations

import streamlit as st

LOGIN_HELP = "databricks auth login --host {host} --profile {profile}"


def _store():
    try:
        from ssc_data_finder.databricks_store import DatabricksStore
    except ImportError:
        return None
    if "databricks_store" not in st.session_state:
        st.session_state.databricks_store = DatabricksStore()
    return st.session_state.databricks_store


def sidebar_settings() -> None:
    """Sidebar expander: connect, pick warehouse/catalog/schema, remember them."""
    with st.sidebar.expander("Databricks", expanded=False):
        store = _store()
        if store is None:
            st.caption("Install the Databricks extra to save searches: `pip install -e \".[databricks]\"`")
            return
        s = store.settings
        s.host = st.text_input("Workspace URL", s.host).strip()
        s.profile = st.text_input("CLI profile", s.profile, help="Created by `databricks auth login --profile ...`").strip()

        if st.button("Connect", width="stretch"):
            store._client = None  # pick up host/profile changes
            try:
                st.session_state.databricks_user = store.whoami()
                st.session_state.databricks_warehouses = store.list_warehouses()
                st.session_state.databricks_catalogs = store.list_catalogs()
            except Exception as exc:
                st.session_state.pop("databricks_user", None)
                st.error(f"Could not connect: {exc}")
                st.caption("Sign in once in a terminal, then press Connect again:")
                st.code(LOGIN_HELP.format(host=s.host, profile=s.profile), language="bash")
                return

        user = st.session_state.get("databricks_user")
        if not user:
            st.caption("Press Connect to sign in and choose where searches are saved.")
            return
        st.caption(f"Signed in as **{user}**")

        warehouses = st.session_state.get("databricks_warehouses", [])
        ids = [w["id"] for w in warehouses]
        labels = {w["id"]: f"{w['name']} ({w['state'].lower()})" for w in warehouses}
        if ids:
            s.warehouse_id = st.selectbox(
                "SQL warehouse",
                ids,
                index=ids.index(s.warehouse_id) if s.warehouse_id in ids else 0,
                format_func=labels.get,
                help="Runs the INSERTs; a stopped warehouse starts on the first save (can take a minute).",
            )
        else:
            st.warning("No SQL warehouse visible to you. Create one in Databricks (SQL → SQL Warehouses).")

        catalogs = st.session_state.get("databricks_catalogs", [])
        if catalogs:
            preferred = s.catalog if s.catalog in catalogs else next((c for c in catalogs if c not in ("system", "samples")), catalogs[0])
            s.catalog = st.selectbox("Catalog", catalogs, index=catalogs.index(preferred))
        s.schema = st.text_input("Schema", s.schema, help="Created if it does not exist (needs CREATE SCHEMA on the catalog).").strip()

        if st.button("Remember these settings", width="stretch"):
            s.save()
            st.success("Saved to ~/.config/ssc_data_finder/databricks.json")


def save_button(full_result: dict, shown_result: dict, search: dict, filters: dict) -> None:
    """'Save this search to Databricks' row; does nothing until clicked."""
    store = _store()
    if store is None:
        return
    left, right = st.columns([2, 5], vertical_alignment="center")
    with left:
        only_shown = st.checkbox(
            "Only what the filters show",
            value=False,
            help="Off (default): save the unfiltered results — every paper, GEO dataset and repository dataset "
            "of the search, published or not (the filters are recorded with it).",
        )
        clicked = st.button("Save this search to Databricks", width="stretch")
    with right:
        if not clicked:
            last = st.session_state.get("databricks_last_save")
            if last:
                st.caption(last)
            return
        if not store.settings.complete:
            st.warning("Set up Databricks in the sidebar first (Databricks → Connect, then choose a warehouse and catalog).")
            return
        result = shown_result if only_shown else full_result
        with st.spinner("Saving to Databricks… (a stopped warehouse can take a minute to start)"):
            try:
                search_id = store.save_search(result, filters=filters, **search)
            except Exception as exc:
                st.error(f"Save failed: {exc}")
                return
        message = (
            f"Saved {len(result.get('repository_datasets', []))} repository datasets, {len(result['papers'])} papers "
            f"and {len(result['datasets'])} GEO datasets as search `{search_id}` → "
            f"[searches]({store.table_url('searches')}) · "
            f"[repository_datasets]({store.table_url('repository_datasets')}) · "
            f"[papers]({store.table_url('papers')}) · [datasets]({store.table_url('datasets')})"
        )
        st.session_state.databricks_last_save = message
        st.success(message)
