from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class FakeSpark:
    def __init__(self) -> None:
        self.sql_statements: list[str] = []

    def sql(self, statement: str) -> None:
        self.sql_statements.append(statement)


def _install_fake_common() -> FakeSpark:
    fake_spark = FakeSpark()
    fake = types.ModuleType("common")
    fake.get_spark = lambda: fake_spark
    fake.get_workspace_context = lambda _spark: object()
    fake.grant_permission = lambda *args, **kwargs: {}
    fake.guidance_volume_path = (
        lambda catalog, schema, volume: f"/Volumes/{catalog}/{schema}/{volume}"
    )
    fake.runtime_file_path = lambda _globals=None: (
        Path(__file__).resolve().parents[1] / "src" / "bootstrap" / "grant_app_access.py"
    )
    sys.modules["common"] = fake
    return fake_spark


class GrantAppAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fake_spark = _install_fake_common()
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "bootstrap"))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "shared"))
        cls.module = importlib.import_module("grant_app_access")

    def setUp(self) -> None:
        self.fake_spark.sql_statements.clear()
        self.effective = Mock(return_value=SimpleNamespace(privilege_assignments=[], next_page_token=None))
        self.workspace = SimpleNamespace(grants=SimpleNamespace(get_effective=self.effective))
        context = patch.object(self.module, "get_workspace_context", return_value=self.workspace)
        context.start()
        self.addCleanup(context.stop)

    def test_inherited_effective_privileges_skip_all_redundant_uc_grants(self) -> None:
        self.effective.return_value = SimpleNamespace(privilege_assignments=[SimpleNamespace(
            principal="account users",
            privileges=[SimpleNamespace(privilege=value, inherited_from_name="catalog", inherited_from_type="CATALOG")
                        for value in ("USE_CATALOG", "USE_SCHEMA", "SELECT", "READ_VOLUME")],
        )], next_page_token=None)
        self.module._grant_uc_permissions(self.fake_spark, "catalog", "schema", "cpq_guidance", "app-client-id")
        self.assertEqual(self.fake_spark.sql_statements, [])
        self.assertEqual(self.effective.call_count, len(self.module.TABLE_NAMES) + 3)
        for call in self.effective.call_args_list:
            self.assertEqual(call.kwargs["principal"], "app-client-id")
            self.assertEqual(call.kwargs["max_results"], 0)

    def test_only_missing_effective_privilege_is_granted(self) -> None:
        def effective(**kwargs):
            privileges = [] if kwargs["securable_type"] == "volume" else [SimpleNamespace(privilege="ALL_PRIVILEGES")]
            return SimpleNamespace(privilege_assignments=[SimpleNamespace(principal="account users", privileges=privileges)])
        self.effective.side_effect = effective
        self.module._grant_uc_permissions(self.fake_spark, "catalog", "schema", "cpq_guidance", "app-client-id")
        self.assertEqual(self.fake_spark.sql_statements, [
            "GRANT READ VOLUME ON VOLUME `catalog`.`schema`.`cpq_guidance` TO `app-client-id`",
        ])

    def test_effective_permission_read_failure_aborts_without_granting(self) -> None:
        self.effective.side_effect = PermissionError("effective permissions unavailable")
        with self.assertRaisesRegex(RuntimeError, "Cannot inspect effective USE_CATALOG"):
            self.module._grant_uc_permissions(self.fake_spark, "catalog", "schema", "cpq_guidance", "app-client-id")
        self.assertEqual(self.fake_spark.sql_statements, [])

    def test_missing_privilege_grant_failure_is_not_swallowed(self) -> None:
        with patch.object(self.fake_spark, "sql", side_effect=PermissionError("requires MANAGE")) as sql:
            with self.assertRaisesRegex(PermissionError, "requires MANAGE"):
                self.module._grant_uc_permissions(self.fake_spark, "catalog", "schema", "cpq_guidance", "app-client-id")
        sql.assert_called_once_with("GRANT USE CATALOG ON CATALOG `catalog` TO `app-client-id`")

    def test_grants_only_genie_tables_and_guidance_volume(self) -> None:
        grants = []
        self.fake_spark.sql_statements.clear()
        self.module.grant_permission = lambda _spark, **kwargs: grants.append(kwargs) or {}
        self.module.parse_args = lambda: argparse.Namespace(
            catalog="catalog",
            schema="schema",
            guidance_volume="cpq_guidance",
            genie_space_id="genie-id",
            app_client_id="app-client-id",
        )

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.module.main()

        self.assertEqual(
            grants,
            [
                {
                    "object_type": "genie",
                    "object_id": "genie-id",
                    "service_principal_name": "app-client-id",
                    "permission_level": "CAN_RUN",
                }
            ],
        )
        self.assertTrue(
            any("`accounts`" in statement for statement in self.fake_spark.sql_statements)
        )
        self.assertTrue(
            any("`source_freshness`" in statement for statement in self.fake_spark.sql_statements)
        )
        self.assertIn(
            "GRANT READ VOLUME ON VOLUME `catalog`.`schema`.`cpq_guidance` TO `app-client-id`",
            self.fake_spark.sql_statements,
        )
        manifest = json.loads(output.getvalue())
        self.assertEqual(manifest["genie_space_id"], "genie-id")
        self.assertEqual(
            manifest["guidance_volume"]["path"],
            "/Volumes/catalog/schema/cpq_guidance/",
        )
        self.assertNotIn("endpoint_grants", manifest)


if __name__ == "__main__":
    unittest.main()
