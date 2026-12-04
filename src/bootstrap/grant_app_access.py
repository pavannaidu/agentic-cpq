from __future__ import annotations

import argparse
import json
import sys

from common import get_spark, get_workspace_context, grant_permission, guidance_volume_path, runtime_file_path
from uc_permissions import has_effective_privilege

SCRIPT_FILE = runtime_file_path(globals())
SHARED_ROOT = SCRIPT_FILE.parents[1] / "shared"
if SHARED_ROOT.exists() and str(SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(SHARED_ROOT))

from agentic_cpq_demo.demo_data import TABLE_NAMES


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Grant the Databricks App principal access to UC and the unified Genie Agent."
    )
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--schema", required=True)
    parser.add_argument("--guidance-volume", required=True)
    parser.add_argument("--genie-space-id", required=True)
    parser.add_argument("--app-client-id", required=True)
    return parser.parse_args()


def _grant_uc_permissions(
    spark,
    catalog: str,
    schema: str,
    guidance_volume: str,
    principal: str,
) -> None:
    workspace = get_workspace_context(spark)
    grants = [
        ("catalog", catalog, "USE_CATALOG", f"GRANT USE CATALOG ON CATALOG `{catalog}` TO `{principal}`"),
        ("schema", f"{catalog}.{schema}", "USE_SCHEMA", f"GRANT USE SCHEMA ON SCHEMA `{catalog}`.`{schema}` TO `{principal}`"),
        *[("table", f"{catalog}.{schema}.{table_name}", "SELECT", f"GRANT SELECT ON TABLE `{catalog}`.`{schema}`.`{table_name}` TO `{principal}`") for table_name in TABLE_NAMES],
        ("volume", f"{catalog}.{schema}.{guidance_volume}", "READ_VOLUME", f"GRANT READ VOLUME ON VOLUME `{catalog}`.`{schema}`.`{guidance_volume}` TO `{principal}`"),
    ]
    for securable_type, full_name, privilege, statement in grants:
        if not has_effective_privilege(workspace, securable_type=securable_type, full_name=full_name, principal=principal, privilege=privilege):
            spark.sql(statement)


def main() -> None:
    args = parse_args()
    genie_space_id = args.genie_space_id.strip()
    if not genie_space_id:
        raise ValueError("A non-empty --genie-space-id is required.")

    spark = get_spark()
    _grant_uc_permissions(
        spark,
        args.catalog,
        args.schema,
        args.guidance_volume,
        args.app_client_id,
    )
    grant_permission(
        spark,
        object_type="genie",
        object_id=genie_space_id,
        service_principal_name=args.app_client_id,
        permission_level="CAN_RUN",
    )

    print(
        json.dumps(
            {
                "status": "ok",
                "app_client_id": args.app_client_id,
                "granted_tables": list(TABLE_NAMES),
                "genie_space_id": genie_space_id,
                "genie_permission": "CAN_RUN",
                "guidance_volume": {
                    "full_name": f"{args.catalog}.{args.schema}.{args.guidance_volume}",
                    "path": f"{guidance_volume_path(args.catalog, args.schema, args.guidance_volume)}/",
                    "permission": "READ_VOLUME",
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
