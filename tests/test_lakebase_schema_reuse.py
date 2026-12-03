"""Reuse a migrated schema with DML rights; reserve migration DDL for its owner."""

from __future__ import annotations

import copy
import re

import pytest

from server import lakebase


def _catalog_from_ddl():
    """Model the original owner DDL, independently of the validation manifest."""
    catalog = {"columns": [], "constraints": [], "indexes": []}
    for table, body in re.findall(
        r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", lakebase._SCHEMA_SQL, re.DOTALL
    ):
        for raw in body.splitlines():
            line = raw.strip().rstrip(",")
            if not line:
                continue
            table_key = re.match(r"(PRIMARY KEY|UNIQUE) \(([^)]+)\)", line)
            if table_key:
                kind = "p" if table_key[1] == "PRIMARY KEY" else "u"
                columns = [column.strip() for column in table_key[2].split(",")]
            else:
                column = line.split()[0]
                catalog["columns"].append({"table_name": table, "column_name": column})
                kind, columns = "p", [column]
                reference = re.search(r"REFERENCES (\w+)\(([^)]+)\)", line)
                if reference:
                    catalog["constraints"].append({
                        "table_name": table, "kind": "f", "validated": True,
                        "columns": [column], "referenced_schema": lakebase._APP_SCHEMA,
                        "referenced_table": reference[1],
                        "referenced_columns": [part.strip() for part in reference[2].split(",")],
                        "delete_action": "c" if "ON DELETE CASCADE" in line else "a",
                    })
                if "PRIMARY KEY" not in line:
                    continue
            catalog["constraints"].append({
                "table_name": table, "kind": kind, "validated": True, "columns": columns,
                "referenced_schema": None, "referenced_table": None,
                "referenced_columns": [], "delete_action": " ",
            })
    for unique, name, table, columns, tail in re.findall(
        r"CREATE (UNIQUE )?INDEX IF NOT EXISTS (\w+)\s+ON (\w+) \(([^)]+)\)(.*?);",
        lakebase._SCHEMA_SQL, re.DOTALL,
    ):
        catalog["indexes"].append({
            "index_name": name, "table_name": table,
            "columns": [column.strip() for column in columns.split(",")],
            "is_unique": bool(unique), "is_partial": "WHERE" in tail,
            "valid": True, "ready": True,
        })
    return catalog


class _SchemaConnection:
    def __init__(self, catalog, *, allow_ddl=True, ddl_error=None, apply_ddl=True, read_error=None):
        self.catalog = catalog
        self.allow_ddl = allow_ddl
        self.ddl_error = ddl_error
        self.apply_ddl = apply_ddl
        self.read_error = read_error
        self.statements = []
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self

    def execute(self, query, params=None):
        self.statements.append((query, params))
        self.rows = []
        if query.startswith("SELECT"):
            if self.read_error:
                raise self.read_error
            assert params == (lakebase._APP_SCHEMA,)
            if "pg_catalog.pg_constraint" in query:
                self.rows = copy.deepcopy(self.catalog["constraints"])
            elif "pg_catalog.pg_index" in query:
                self.rows = copy.deepcopy(self.catalog["indexes"])
            else:
                assert "pg_catalog.pg_attribute" in query
                self.rows = copy.deepcopy(self.catalog["columns"])
        else:
            if not self.allow_ddl:
                raise AssertionError("The app has DML privileges, not schema-owner privileges")
            if self.ddl_error:
                raise self.ddl_error
            if query == lakebase._SCHEMA_SQL and self.apply_ddl:
                self.catalog = _catalog_from_ddl()

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    @property
    def ddl(self):
        return [query for query, _ in self.statements if not query.startswith("SELECT")]


def _install(monkeypatch, catalog=None, **kwargs):
    connection = _SchemaConnection(_catalog_from_ddl() if catalog is None else catalog, **kwargs)
    monkeypatch.setattr(lakebase, "_connect", lambda: connection)
    return connection


def test_fully_migrated_schema_needs_no_owner_only_ddl(monkeypatch):
    connection = _install(monkeypatch, allow_ddl=False)
    lakebase.init_schema()
    assert connection.ddl == []
    assert len(connection.statements) == 3


def test_first_boot_keeps_original_owner_schema_creation(monkeypatch):
    connection = _install(monkeypatch, {"columns": [], "constraints": [], "indexes": []})
    lakebase.init_schema()
    assert connection.ddl == [
        f"CREATE SCHEMA IF NOT EXISTS {lakebase._APP_SCHEMA}", lakebase._SCHEMA_SQL,
    ]
    assert connection.statements[-1][0].startswith("SELECT")


@pytest.mark.parametrize("missing", ["column", "table", "index", "invalid-index", "not-ready-index"])
def test_required_migrations_still_run_owner_ddl(monkeypatch, missing):
    catalog = _catalog_from_ddl()
    if missing == "column":
        catalog["columns"] = [row for row in catalog["columns"] if row != {
            "table_name": "draft_orders", "column_name": "genie_conversation_id",
        }]
    elif missing == "table":
        catalog["columns"] = [row for row in catalog["columns"] if row["table_name"] != "agent_invocation_results"]
        catalog["constraints"] = [row for row in catalog["constraints"] if row["table_name"] != "agent_invocation_results"]
    else:
        selected = next(row for row in catalog["indexes"] if row["index_name"] == "agent_actions_confirmation_once")
        if missing == "index":
            catalog["indexes"].remove(selected)
        else:
            selected["valid" if missing == "invalid-index" else "ready"] = False
    connection = _install(monkeypatch, catalog)
    lakebase.init_schema()
    assert connection.ddl[-1] == lakebase._SCHEMA_SQL


def test_owner_privilege_errors_are_not_hidden_when_a_migration_is_needed(monkeypatch):
    catalog = _catalog_from_ddl()
    catalog["columns"] = [row for row in catalog["columns"] if row["column_name"] != "approval_reason"]
    failure = lakebase.psycopg.errors.InsufficientPrivilege("must be owner of table draft_line_items")
    connection = _install(monkeypatch, catalog, ddl_error=failure)
    with pytest.raises(lakebase.psycopg.errors.InsufficientPrivilege) as raised:
        lakebase.init_schema()
    assert raised.value is failure
    assert connection.ddl


@pytest.mark.parametrize("missing", ["primary-key", "unique-key", "foreign-key", "cascade", "index-uniqueness"])
def test_incomplete_keys_and_indexes_cannot_be_silently_reused(monkeypatch, missing):
    catalog = _catalog_from_ddl()
    if missing == "index-uniqueness":
        catalog["indexes"][0]["is_unique"] = False
    else:
        kind = {"primary-key": "p", "unique-key": "u", "foreign-key": "f", "cascade": "f"}[missing]
        selected = next(row for row in catalog["constraints"] if row["kind"] == kind)
        if missing == "cascade":
            selected["delete_action"] = "a"
        else:
            catalog["constraints"].remove(selected)
    # CREATE TABLE IF NOT EXISTS cannot repair missing keys on an existing
    # table. Detect that the old DDL did not fix it and require owner migration.
    connection = _install(monkeypatch, catalog, apply_ddl=False)
    with pytest.raises(RuntimeError, match="apply its required migrations as the schema owner"):
        lakebase.init_schema()
    assert connection.ddl[-1] == lakebase._SCHEMA_SQL


def test_catalog_failures_propagate_without_attempting_ddl(monkeypatch):
    failure = RuntimeError("Catalog lookup unavailable")
    connection = _install(monkeypatch, read_error=failure)
    with pytest.raises(RuntimeError) as raised:
        lakebase.init_schema()
    assert raised.value is failure
    assert connection.ddl == []


def test_validation_manifest_covers_every_column_in_the_owner_ddl():
    columns = {}
    for row in _catalog_from_ddl()["columns"]:
        columns.setdefault(row["table_name"], set()).add(row["column_name"])
    assert columns == lakebase._SCHEMA_COLUMNS
