from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def test_fresh_seed_preserves_unverified_nullable_accounts_without_inference(monkeypatch, tmp_path):
    """Fresh synthetic fixtures must not invent dates to satisfy Spark inference."""
    source = ROOT / "src/bootstrap/seed_demo_data.py"
    common = ModuleType("common")
    common.ensure_volume_directory = lambda *_args: None
    common.get_dbutils = lambda _spark: SimpleNamespace(fs=SimpleNamespace(cp=lambda *_args: None, ls=lambda *_args: []))
    common.get_spark = lambda: spark
    common.guidance_volume_path = lambda catalog, schema, volume: f"/Volumes/{catalog}/{schema}/{volume}"
    common.runtime_file_path = lambda _globals: source
    monkeypatch.setitem(sys.modules, "common", common)
    monkeypatch.syspath_prepend(str(ROOT / "src/bootstrap"))
    monkeypatch.syspath_prepend(str(ROOT / "src/shared"))
    spec = importlib.util.spec_from_file_location("seed_demo_data_nullable_test", source)
    seed = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(seed)

    class DataFrame:
        def __init__(self, rows, schema):
            self.rows, self.schema = copy.deepcopy(rows), schema
            self.write = self

        def mode(self, mode):
            if mode == "errorifexists":
                raise RuntimeError("[UNSUPPORTED_OPERATION] errorifexists is not supported.")
            return self

        def option(self, *_args):
            return self

        def saveAsTable(self, name):
            spark.tables[name] = self

        def writeTo(self, name):
            self.target_table = name
            return self

        def using(self, provider):
            assert provider == "delta"
            return self

        def create(self):
            if self.target_table in spark.tables:
                raise FileExistsError(self.target_table)
            spark.tables[self.target_table] = self

    class Spark:
        def __init__(self):
            self.tables = {}
            self.catalog = SimpleNamespace(tableExists=lambda name: name in self.tables)

        def sql(self, _statement):
            pass

        def createDataFrame(self, rows, schema=None):
            if schema is None:
                for column in rows[0]:
                    if all(row.get(column) is None for row in rows):
                        raise ValueError(f"CANNOT_DETERMINE_TYPE: {column}")
            return DataFrame(rows, schema)

    spark = Spark()
    monkeypatch.setattr(seed, "parse_args", lambda: SimpleNamespace(catalog="catalog", schema="demo", guidance_volume="guidance"))
    monkeypatch.setattr(seed, "_guidance_documents_dir", lambda: tmp_path)
    for name in seed.GUIDANCE_DOCUMENT_NAMES:
        (tmp_path / name).write_text("reviewed test document")

    seed.main()

    accounts = spark.tables["`catalog`.`demo`.`accounts`"]
    assert len(accounts.rows) == len(seed.ACCOUNTS)
    assert all(row["provenance_verified_on"] is None for row in accounts.rows)
    fields = dict(field.strip().split() for field in accounts.schema.split(","))
    assert fields["provenance_verified_on"] == "STRING"
    assert fields["installed_base"] == "ARRAY<STRING>"
    assert fields["chair_count"] == "BIGINT"
    assert fields["annual_spend_usd"] == "BIGINT"
    assert fields["demo_record"] == "BOOLEAN"
    assert set(fields) == set(accounts.rows[0])
    prospect = next(row for row in accounts.rows if row["account_record_type"] == "synthetic_demo_prospect")
    assert prospect["chair_count"] is None
    assert prospect["annual_spend_usd"] is None
    assert prospect["installed_base"] == []
