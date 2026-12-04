from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def seeded(monkeypatch, tmp_path):
    source = ROOT / "src/bootstrap/seed_demo_data.py"
    common = ModuleType("common")
    common.ensure_volume_directory = lambda *_args: None
    common.get_dbutils = lambda _spark: SimpleNamespace(fs=files)
    common.get_spark = lambda: spark
    common.guidance_volume_path = lambda catalog, schema, volume: f"/Volumes/{catalog}/{schema}/{volume}"
    common.runtime_file_path = lambda _globals: source
    monkeypatch.setitem(sys.modules, "common", common)
    monkeypatch.syspath_prepend(str(ROOT / "src/bootstrap"))
    monkeypatch.syspath_prepend(str(ROOT / "src/shared"))
    spec = importlib.util.spec_from_file_location("seed_idempotence_test", source)
    seed = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(seed)

    class DataFrame:
        def __init__(self, rows, schema):
            self.rows, self.schema = copy.deepcopy(rows), schema
            self.write = self
            self.write_mode = None

        def mode(self, value):
            if value == "errorifexists":
                raise RuntimeError("[UNSUPPORTED_OPERATION] errorifexists is not supported.")
            self.write_mode = value
            return self

        def option(self, *_args):
            return self

        def saveAsTable(self, name):
            spark.writes.append((name, self.write_mode))
            spark.tables[name] = self.rows

        def writeTo(self, name):
            self.target_table = name
            return self

        def using(self, provider):
            self.provider = provider
            return self

        def create(self):
            if self.target_table in spark.tables:
                raise FileExistsError(self.target_table)
            spark.providers.append(self.provider)
            spark.writes.append((self.target_table, "create"))
            spark.tables[self.target_table] = self.rows

    class Spark:
        def __init__(self):
            self.tables, self.statements, self.writes, self.create_calls = {}, [], [], []
            self.providers = []
            self.catalog = SimpleNamespace(tableExists=lambda name: name in self.tables)

        def sql(self, statement):
            self.statements.append(statement)

        def createDataFrame(self, rows, schema=None):
            self.create_calls.append(schema)
            if schema is None and any(all(row.get(column) is None for row in rows) for column in rows[0]):
                raise ValueError("CANNOT_DETERMINE_TYPE")
            return DataFrame(rows, schema)

    class Files:
        def __init__(self):
            self.entries, self.copies = {}, []

        def ls(self, _root):
            return [SimpleNamespace(name=name) for name in self.entries]

        def cp(self, source, target, recurse):
            self.copies.append((source, target, recurse))
            self.entries[target.rsplit("/", 1)[-1]] = Path(source.removeprefix("file:")).read_bytes()

    spark, files = Spark(), Files()
    arguments = SimpleNamespace(catalog="catalog", schema="demo", guidance_volume="guidance", reset_demo_data=False)
    parse_args = seed.parse_args
    monkeypatch.setattr(seed, "parse_args", lambda: arguments)
    monkeypatch.setattr(seed, "_guidance_documents_dir", lambda: tmp_path)
    for name in seed.GUIDANCE_DOCUMENT_NAMES:
        (tmp_path / name).write_text("reviewed fixture")
    return SimpleNamespace(seed=seed, spark=spark, files=files, arguments=arguments, documents=tmp_path, parse_args=parse_args)


def test_second_run_preserves_custom_reference_rows_prices_quotes_and_guidance(seeded):
    seeded.seed.main()
    accounts = "`catalog`.`demo`.`accounts`"
    products = "`catalog`.`demo`.`products`"
    quote = "`catalog`.`demo`.`quote_workspaces`"
    seeded.spark.tables[accounts].append({"id": 999, "account_id": "custom-account", "name": "Custom account"})
    seeded.spark.tables[products][0]["list_price"] = 12345
    seeded.spark.tables[quote] = [{"draft_order_id": "saved-quote", "version": 8}]
    seeded.files.entries[seeded.seed.GUIDANCE_DOCUMENT_NAMES[0]] = b"customer-reviewed guidance"
    before_tables, before_files = copy.deepcopy(seeded.spark.tables), copy.deepcopy(seeded.files.entries)
    seeded.spark.writes.clear(); seeded.spark.create_calls.clear(); seeded.spark.statements.clear(); seeded.files.copies.clear()

    seeded.seed.main()

    assert seeded.spark.tables == before_tables
    assert seeded.files.entries == before_files
    assert seeded.spark.writes == []
    assert seeded.spark.create_calls == []
    assert seeded.files.copies == []
    assert not any("ALTER TABLE" in statement for statement in seeded.spark.statements)


def test_fresh_serverless_seed_uses_atomic_delta_create_without_unsupported_v1_mode(seeded):
    seeded.seed.main()
    assert seeded.spark.writes
    assert all(mode == "create" for _, mode in seeded.spark.writes)
    assert seeded.spark.providers == ["delta"] * len(seeded.spark.writes)


def test_partial_install_creates_only_missing_table_and_keeps_other_data(seeded):
    seeded.seed.main()
    missing = "`catalog`.`demo`.`products`"
    del seeded.spark.tables[missing]
    before = copy.deepcopy(seeded.spark.tables)
    seeded.spark.writes.clear()

    seeded.seed.main()

    assert seeded.spark.writes == [(missing, "create")]
    assert {name: rows for name, rows in seeded.spark.tables.items() if name != missing} == before


def test_explicit_reset_replaces_fixtures_but_never_operational_quotes(seeded):
    seeded.seed.main()
    accounts = "`catalog`.`demo`.`accounts`"
    quote = "`catalog`.`demo`.`quote_workspaces`"
    seeded.spark.tables[accounts].append({"id": 999, "account_id": "custom-account"})
    seeded.spark.tables[quote] = [{"draft_order_id": "saved-quote", "version": 8}]
    seeded.files.entries[seeded.seed.GUIDANCE_DOCUMENT_NAMES[0]] = b"edited fixture"
    seeded.spark.writes.clear(); seeded.files.copies.clear()
    seeded.arguments.reset_demo_data = True

    seeded.seed.main()

    assert len(seeded.spark.tables[accounts]) == len(seeded.seed.ACCOUNTS)
    assert all(mode == "overwrite" for _, mode in seeded.spark.writes)
    assert len(seeded.files.copies) == len(seeded.seed.GUIDANCE_DOCUMENT_NAMES)
    assert seeded.spark.tables[quote] == [{"draft_order_id": "saved-quote", "version": 8}]


def test_missing_guidance_fails_before_any_remote_write(seeded):
    (seeded.documents / seeded.seed.GUIDANCE_DOCUMENT_NAMES[0]).unlink()
    with pytest.raises(FileNotFoundError):
        seeded.seed.main()
    assert seeded.spark.statements == []
    assert seeded.spark.writes == []
    assert seeded.files.copies == []


def test_create_race_fails_without_overwriting_concurrently_created_table(seeded):
    target = "`catalog`.`demo`.`products`"
    seeded.spark.tables[target] = [{"id": 1, "sku": "concurrent-custom-product"}]
    seeded.spark.catalog.tableExists = lambda _name: False
    with pytest.raises(FileExistsError):
        seeded.seed.main()
    assert seeded.spark.tables[target] == [{"id": 1, "sku": "concurrent-custom-product"}]
    assert seeded.spark.writes == []


def test_destructive_reset_requires_explicit_cli_flag(seeded, monkeypatch):
    arguments = ["seed_demo_data.py", "--catalog", "catalog", "--schema", "demo", "--guidance-volume", "guidance"]
    monkeypatch.setattr(sys, "argv", arguments)
    assert seeded.parse_args().reset_demo_data is False
    monkeypatch.setattr(sys, "argv", [*arguments, "--reset-demo-data"])
    assert seeded.parse_args().reset_demo_data is True
