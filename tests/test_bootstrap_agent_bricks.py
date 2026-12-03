from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def _install_fake_common() -> None:
    fake = types.ModuleType("common")
    fake.call_api = lambda *args, **kwargs: {}
    fake.ensure_volume_directory = lambda *args, **kwargs: None
    fake.find_by_title = lambda items, title: next(
        (item for item in items if item.get("title") == title), None
    )
    fake.get_dbutils = lambda _spark: object()
    fake.get_spark = lambda: object()
    fake.guidance_volume_path = (
        lambda catalog, schema, volume: f"/Volumes/{catalog}/{schema}/{volume}"
    )
    fake.runtime_file_path = lambda _globals=None: (
        Path(__file__).resolve().parents[1] / "src" / "bootstrap" / "bootstrap_agent_bricks.py"
    )
    sys.modules["common"] = fake


class BootstrapAgentBricksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _install_fake_common()
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "bootstrap"))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "shared"))
        cls.module = importlib.import_module("bootstrap_agent_bricks")

    def test_existing_genie_is_patched_with_guidance_volume(self) -> None:
        calls = []

        def fake_call_api(_spark, method, path, payload=None, query=None):
            calls.append((method, path, payload, query))
            if method == "GET" and path == "/api/2.0/genie/spaces":
                return {"spaces": [{"id": "genie-id", "title": "agentic-cpq-genie-dev"}]}
            if method == "GET":
                return {"id": "genie-id", "serialized_space": '{"version":2}'}
            return {}

        self.module.call_api = fake_call_api
        serialized = self.module.build_genie_serialized_space("catalog", "schema", "cpq_guidance")
        self.module.ensure_genie_space(
            object(),
            title="agentic-cpq-genie-dev",
            description="Unified seller intelligence",
            warehouse_id="warehouse-id",
            serialized_space=serialized,
        )

        patch = next(call for call in calls if call[0] == "PATCH")
        self.assertEqual(patch[1], "/api/2.0/genie/spaces/genie-id")
        self.assertEqual(
            patch[3],
            {"update_mask": "title,description,warehouse_id,serialized_space"},
        )
        payload = json.loads(patch[2]["serialized_space"])
        self.assertEqual(
            payload["data_sources"]["volumes"],
            [{"path": "/Volumes/catalog/schema/cpq_guidance/"}],
        )
        self.assertEqual({call[0] for call in calls}, {"GET", "PATCH"})
        self.assertIn(
            ("GET", "/api/2.0/genie/spaces/genie-id", None, {"include_serialized_space": "true"}),
            calls,
        )

    def test_merge_preserves_extensions_and_refreshes_managed_records(self) -> None:
        managed = json.loads(self.module.build_genie_serialized_space("catalog", "schema", "cpq_guidance"))
        existing = json.loads(json.dumps(managed))
        existing["future_setting"] = {"enabled": True}
        existing["config"]["future_option"] = "keep"
        existing["data_sources"]["future_source"] = [{"custom": "keep"}]
        table = existing["data_sources"]["tables"][0]
        table["description"] = ["Old managed description"]
        table["column_configs"] = [{"column_name": "account_id", "custom": "keep"}]
        extra_table = {"identifier": "catalog.analytics.live_quotes", "description": ["Live quote extension"]}
        existing["data_sources"]["tables"].append(extra_table)
        existing["data_sources"]["volumes"] = [
            {"path": "/Volumes/catalog/schema/cpq_guidance", "custom": "keep"},
            {"path": "/Volumes/catalog/schema/other_guidance/"},
        ]
        instruction = existing["instructions"]["text_instructions"][0]
        instruction["content"] = ["Old managed instruction"]
        instruction["custom"] = "keep"
        extra_instruction = {"id": "ffffffffffffffffffffffffffffffff", "content": ["Custom quote instructions"]}
        existing["instructions"]["text_instructions"].append(extra_instruction)
        existing["instructions"]["sql_functions"] = [{"id": "function-id", "custom": "keep"}]
        existing["instructions"]["example_question_sqls"][0]["sql"] = ["SELECT 'old'"]
        existing["instructions"]["example_question_sqls"].append(
            {"id": "ffffffffffffffffffffffffffffffff", "question": ["Custom query"], "sql": ["SELECT 42"]}
        )
        existing["benchmarks"]["questions"].append(
            {"id": "ffffffffffffffffffffffffffffffff", "question": ["Custom benchmark"]}
        )
        existing["benchmarks"]["questions"][0]["answer"][0]["custom"] = "keep"

        merged = json.loads(self.module.merge_genie_serialized_space(json.dumps(existing), json.dumps(managed)))

        self.assertEqual(merged["future_setting"], existing["future_setting"])
        self.assertEqual(merged["config"]["future_option"], "keep")
        self.assertEqual(merged["data_sources"]["future_source"], [{"custom": "keep"}])
        tables = {item["identifier"]: item for item in merged["data_sources"]["tables"]}
        self.assertEqual(tables[table["identifier"]]["description"], managed["data_sources"]["tables"][0]["description"])
        self.assertEqual(tables[table["identifier"]]["column_configs"], table["column_configs"])
        self.assertEqual(tables[extra_table["identifier"]], extra_table)
        self.assertEqual(merged["data_sources"]["volumes"], [
            {"path": "/Volumes/catalog/schema/cpq_guidance/", "custom": "keep"},
            {"path": "/Volumes/catalog/schema/other_guidance/"},
        ])
        instructions = {item["id"]: item for item in merged["instructions"]["text_instructions"]}
        self.assertEqual(instructions[instruction["id"]]["content"], managed["instructions"]["text_instructions"][0]["content"])
        self.assertEqual(instructions[instruction["id"]]["custom"], "keep")
        self.assertEqual(instructions[extra_instruction["id"]], extra_instruction)
        self.assertEqual(merged["instructions"]["sql_functions"], existing["instructions"]["sql_functions"])
        examples = {item["id"]: item for item in merged["instructions"]["example_question_sqls"]}
        managed_example = managed["instructions"]["example_question_sqls"][0]
        self.assertEqual(examples[managed_example["id"]]["sql"], managed_example["sql"])
        self.assertEqual(examples["ffffffffffffffffffffffffffffffff"]["sql"], ["SELECT 42"])
        self.assertEqual(merged["benchmarks"], existing["benchmarks"])
        self.assertEqual(table["description"], ["Old managed description"])

    def test_merge_is_idempotent_deduplicates_and_retains_absent_records(self) -> None:
        existing = {"version": 2, "data_sources": {"tables": [
            {"identifier": "catalog.schema.a", "custom": "first"},
            {"identifier": "catalog.schema.a", "description": ["old"]},
            {"identifier": "catalog.schema.retired_managed", "description": ["retain until explicit migration"]},
        ]}}
        managed = {"data_sources": {"tables": [
            {"identifier": "catalog.schema.a", "description": ["new"]},
            {"identifier": "catalog.schema.b"},
        ]}}
        once = self.module.merge_genie_serialized_space(json.dumps(existing), json.dumps(managed))
        twice = self.module.merge_genie_serialized_space(once, json.dumps(managed))
        self.assertEqual(once, twice)
        self.assertEqual(json.loads(once)["data_sources"]["tables"], [
            {"identifier": "catalog.schema.a", "custom": "first", "description": ["new"]},
            {"identifier": "catalog.schema.b"},
            existing["data_sources"]["tables"][-1],
        ])

    def test_merge_rejects_invalid_export_or_incompatible_version(self) -> None:
        for existing in ("not-json", "[]", '{"version":3}'):
            with self.subTest(existing=existing), self.assertRaises(ValueError):
                self.module.merge_genie_serialized_space(existing, '{"version":2}')

    def test_explicit_genie_id_precedes_title_and_passes_etag(self) -> None:
        calls = []

        def fake_call_api(_spark, method, path, payload=None, query=None):
            calls.append((method, path, payload, query))
            if method == "GET":
                return {"space_id": "configured-id", "title": "Old title", "etag": "revision-7",
                        "serialized_space": '{"version":2,"custom":"keep"}'}
            return {}

        self.module.call_api = fake_call_api
        result = self.module.ensure_genie_space(
            object(), title="New title", description="Description", warehouse_id="warehouse-id",
            serialized_space='{"version":2}', genie_space_id="configured-id",
        )
        self.assertEqual([(item[0], item[1]) for item in calls], [
            ("GET", "/api/2.0/genie/spaces/configured-id"),
            ("PATCH", "/api/2.0/genie/spaces/configured-id"),
        ])
        self.assertEqual(calls[1][2]["etag"], "revision-7")
        self.assertEqual(json.loads(calls[1][2]["serialized_space"])["custom"], "keep")
        self.assertEqual(result["id"], "configured-id")
        self.assertEqual(result["title"], "New title")

    def test_unchanged_genie_does_not_patch(self) -> None:
        calls = []
        managed = self.module.build_genie_serialized_space("catalog", "schema", "cpq_guidance")

        def fake_call_api(_spark, method, path, payload=None, query=None):
            calls.append(method)
            return {"space_id": "configured-id", "title": "Title", "description": "Description",
                    "warehouse_id": "warehouse-id", "serialized_space": managed}

        self.module.call_api = fake_call_api
        self.module.ensure_genie_space(
            object(), title="Title", description="Description", warehouse_id="warehouse-id",
            serialized_space=managed, genie_space_id="configured-id",
        )
        self.assertEqual(calls, ["GET"])

    def test_missing_or_invalid_export_never_patches_or_creates(self) -> None:
        for exported in (None, "", "not-json", "[]"):
            calls = []

            def fake_call_api(_spark, method, path, payload=None, query=None):
                calls.append(method)
                return {"space_id": "configured-id", "serialized_space": exported}

            self.module.call_api = fake_call_api
            with self.subTest(exported=exported), self.assertRaises(ValueError):
                self.module.ensure_genie_space(
                    object(), title="Title", description="Description", warehouse_id="warehouse-id",
                    serialized_space='{"version":2}', genie_space_id="configured-id",
                )
            self.assertEqual(calls, ["GET"])

    def test_configured_genie_lookup_failure_never_creates(self) -> None:
        calls = []

        def fake_call_api(_spark, method, path, payload=None, query=None):
            calls.append(method)
            raise RuntimeError("GET failed with 404")

        self.module.call_api = fake_call_api
        with self.assertRaisesRegex(RuntimeError, "404"):
            self.module.ensure_genie_space(
                object(), title="Title", description="Description", warehouse_id="warehouse-id",
                serialized_space='{"version":2}', genie_space_id="configured-id",
            )
        self.assertEqual(calls, ["GET"])

    def test_parse_args_uses_configured_id_and_cli_override(self) -> None:
        arguments = ["bootstrap", "--catalog", "catalog", "--schema", "schema",
                     "--guidance-volume", "guidance", "--warehouse-id", "warehouse",
                     "--environment", "dev", "--agent-prefix", "agentic-cpq"]
        with patch.dict("os.environ", {"AGENTIC_CPQ_GENIE_SPACE_ID": "environment-id"}), patch.object(sys, "argv", arguments):
            self.assertEqual(self.module.parse_args().genie_space_id, "environment-id")
        with patch.dict("os.environ", {"AGENTIC_CPQ_GENIE_SPACE_ID": "environment-id"}), patch.object(sys, "argv", [*arguments, "--genie-space-id", "cli-id"]):
            self.assertEqual(self.module.parse_args().genie_space_id, "cli-id")

    def test_new_genie_post_includes_guidance_volume(self) -> None:
        calls = []

        def fake_call_api(_spark, method, path, payload=None, query=None):
            calls.append((method, path, payload, query))
            if method == "GET":
                return {"spaces": []}
            return {"id": "new-genie-id", "title": "agentic-cpq-genie-dev"}

        self.module.call_api = fake_call_api
        serialized = self.module.build_genie_serialized_space("catalog", "schema", "cpq_guidance")
        created = self.module.ensure_genie_space(
            object(),
            title="agentic-cpq-genie-dev",
            description="Unified seller intelligence",
            warehouse_id="warehouse-id",
            serialized_space=serialized,
        )

        post = next(call for call in calls if call[0] == "POST")
        self.assertEqual(post[1], "/api/2.0/genie/spaces")
        self.assertEqual(post[2]["parent_path"], "/Workspace/Shared")
        self.assertEqual(created["id"], "new-genie-id")
        self.assertEqual(
            json.loads(post[2]["serialized_space"])["data_sources"]["volumes"],
            [{"path": "/Volumes/catalog/schema/cpq_guidance/"}],
        )

    def test_lifecycle_genie_is_created_with_ownership_atomically(self) -> None:
        calls = []
        def api(_spark, method, path, payload=None, query=None):
            calls.append((method, payload))
            return {"spaces": []} if method == "GET" else {"id": "owned-genie"}
        self.module.call_api = api
        marker = "agentic-cpq lifecycle install=fixture ledger=unique-ledger"
        self.module.ensure_genie_space(
            object(), title="fixture", description="Default description", warehouse_id="warehouse",
            serialized_space='{"version":2}', ownership_marker=marker,
        )
        self.assertEqual(next(payload for method, payload in calls if method == "POST")["description"], marker)

    def test_lifecycle_never_adopts_unowned_genie_even_with_matching_title(self) -> None:
        calls = []
        def api(_spark, method, path, payload=None, query=None):
            calls.append(method)
            if path == "/api/2.0/genie/spaces":
                return {"spaces": [{"id": "existing", "title": "fixture"}]}
            return {"id": "existing", "description": "Owned by a different ledger", "serialized_space": '{"version":2}'}
        self.module.call_api = api
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.module.ensure_genie_space(
                object(), title="fixture", description="Default", warehouse_id="warehouse",
                serialized_space='{"version":2}', ownership_marker="different-ledger",
            )
        self.assertEqual(calls, ["GET", "GET"])

    def test_exactly_five_reviewed_guidance_docx_artifacts(self) -> None:
        from guidance_documents import GUIDANCE_DOCUMENT_NAMES

        documents_dir = Path(__file__).resolve().parents[1] / "src" / "bootstrap" / "genie_guidance_docs"
        actual = sorted(path.name for path in documents_dir.glob("*.docx"))

        self.assertEqual(actual, sorted(GUIDANCE_DOCUMENT_NAMES))
        self.assertEqual(len(actual), 5)

    def test_dbutils_local_file_uri_preserves_workspace_user_at_sign(self) -> None:
        seed_demo_data = importlib.import_module("seed_demo_data")
        path = Path(
            "/Workspace/Users/demo.user@example.com/.bundle/agentic-cpq/dev/files/guide.docx"
        )

        uri = seed_demo_data._dbutils_local_file_uri(path)

        self.assertEqual(
            uri,
            "file:/Workspace/Users/demo.user@example.com/.bundle/agentic-cpq/dev/files/guide.docx",
        )
        self.assertNotIn("%40", uri)


if __name__ == "__main__":
    unittest.main()
