"""Build the restricted Postgres source contract for native Lakebase CDF.

Run the returned SQL inside ONE caller-owned transaction. Installation takes
short source-table locks, installs transactional projection triggers and then
backfills the projections. No operational rows are changed. Functions execute
as the installing role so the application's DML role needs no projection grants.
The installer needs SELECT and TRIGGER on the six source tables, UPDATE/DELETE
rights for the installation locks, and SELECT on the reference accounts table.
Trigger failures roll back their source write.

Only this dedicated schema should be configured as the Lakebase CDF source.
Reference account facts are refreshed during installation and when an account
overlay or its quote workspace changes; source reference sync is not modified.
"""

from __future__ import annotations

import re


_DEFINITIONS = {
    "quote_workspaces": (
        ("draft_order_id", "TEXT PRIMARY KEY"), ("account_id", "TEXT"),
        ("status", "TEXT"), ("subtotal", "NUMERIC(38, 6)"),
        ("grand_total", "NUMERIC(38, 6)"), ("quote_id", "TEXT"),
        ("version", "BIGINT"), ("revision_number", "BIGINT"),
        ("parent_draft_order_id", "TEXT"), ("source_quote_id", "TEXT"),
        ("created_at", "TIMESTAMPTZ"), ("updated_at", "TIMESTAMPTZ"),
        ("quote_name", "TEXT"), ("customer_status", "TEXT"),
        ("customer_status_at", "TIMESTAMPTZ"), ("valid_until", "DATE"),
        ("recorded_approval_status", "TEXT"),
    ),
    "quote_lines": (
        ("id", "BIGINT PRIMARY KEY"), ("draft_order_id", "TEXT"),
        ("position", "INTEGER"), ("sku", "TEXT"), ("title", "TEXT"),
        ("category", "TEXT"), ("quantity", "BIGINT"),
        ("unit_price", "NUMERIC(38, 6)"), ("total_price", "NUMERIC(38, 6)"),
        ("approval_required", "BOOLEAN"), ("warranty_eligible", "BOOLEAN"),
        ("is_addon", "BOOLEAN"), ("covers_sku", "TEXT"),
    ),
    "generated_quotes": (
        ("quote_id", "TEXT PRIMARY KEY"), ("draft_order_id", "TEXT"),
        ("account_id", "TEXT"), ("generated_at", "TIMESTAMPTZ"),
        ("frozen_total", "NUMERIC(38, 6)"), ("revision_number", "BIGINT"),
        ("frozen_approval_status", "TEXT"),
    ),
    "generated_quote_lines": (
        ("quote_id", "TEXT NOT NULL"), ("position", "BIGINT NOT NULL"),
        ("sku", "TEXT"), ("title", "TEXT"), ("category", "TEXT"),
        ("quantity", "BIGINT"), ("unit_price", "NUMERIC(38, 6)"),
        ("total_price", "NUMERIC(38, 6)"), ("approval_required", "BOOLEAN"),
        ("warranty_eligible", "BOOLEAN"), ("is_addon", "BOOLEAN"),
        ("covers_sku", "TEXT"),
    ),
    "approval_requests": (
        ("request_id", "TEXT PRIMARY KEY"), ("draft_order_id", "TEXT"),
        ("account_id", "TEXT"), ("recorded_status", "TEXT"),
        ("required_role", "TEXT"), ("requested_at", "TIMESTAMPTZ"),
        ("decided_at", "TIMESTAMPTZ"),
    ),
    "accounts": (
        ("account_id", "TEXT PRIMARY KEY"), ("name", "TEXT"),
        ("segment", "TEXT"), ("city", "TEXT"), ("state", "TEXT"),
        ("region", "TEXT"), ("account_record_type", "TEXT"),
        ("archived", "BOOLEAN"),
    ),
}

PROJECTIONS = {
    name: {
        "primary_key": ("quote_id", "position") if name == "generated_quote_lines" else (columns[0][0],),
        "columns": tuple(column for column, _ in columns),
    }
    for name, columns in _DEFINITIONS.items()
}

SOURCE_TABLES = (
    "draft_orders", "draft_line_items", "quotes", "sales_order_state",
    "sales_approval_requests", "sales_accounts",
)


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value):
        raise ValueError("Schema names must be lowercase SQL identifiers of at most 63 characters.")
    return f'"{value}"'


def _upsert(schema: str, table: str, select: str) -> str:
    manifest = PROJECTIONS[table]
    columns = manifest["columns"]
    keys = manifest["primary_key"]
    values = [column for column in columns if column not in keys]
    column_list = ", ".join(f'"{column}"' for column in columns)
    updates = ", ".join(f'"{column}" = EXCLUDED."{column}"' for column in values)
    old = ", ".join(f'projected."{column}"' for column in values)
    new = ", ".join(f'EXCLUDED."{column}"' for column in values)
    conflict = ", ".join(f'"{column}"' for column in keys)
    return (
        f'INSERT INTO {schema}."{table}" AS projected ({column_list})\n'
        f"{select}\nON CONFLICT ({conflict}) DO UPDATE SET {updates}\n"
        f"WHERE ({old}) IS DISTINCT FROM ({new});"
    )


def build_source_sql(
    source_schema: str = "cpq",
    analytics_schema: str = "cpq_analytics",
    reference_schema: str = "agentic_cpq_ref",
) -> str:
    """Return an idempotent, atomic installer; this function never connects.

    Uses a five-second lock timeout and a two-minute statement timeout, both
    transaction-local. Unexpected objects in the analytics schema abort before
    any source trigger changes. Monetary fields use bounded decimal values and
    malformed legacy scalar values become NULL instead of breaking app writes.
    """
    src, dst, ref = map(_identifier, (source_schema, analytics_schema, reference_schema))
    if analytics_schema in {source_schema, reference_schema}:
        raise ValueError("The analytics schema must be separate from operational and reference schemas.")
    expected = ", ".join(f"'{name}'" for name in PROJECTIONS)
    statements = [
        "SET LOCAL lock_timeout = '5s';",
        "SET LOCAL statement_timeout = '120s';",
        # Try instead of waiting indefinitely while another installer is active.
        f"""DO $install$ BEGIN
  IF NOT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended(
      pg_catalog.current_database() || ':quote_analytics:{analytics_schema}', 0)) THEN
    RAISE EXCEPTION 'Quote analytics installation is already running';
  END IF;
END $install$;""",
        f"CREATE SCHEMA IF NOT EXISTS {dst};",
        f"REVOKE ALL ON SCHEMA {dst} FROM PUBLIC;",
        f"""DO $install$ BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = '{analytics_schema}' AND c.relkind IN ('r','p','v','m','f')
      AND c.relname NOT IN ({expected})
  ) THEN
    RAISE EXCEPTION 'Analytics schema contains unexpected relations; refusing schema-wide CDF source';
  END IF;
END $install$;""",
        "LOCK TABLE " + ", ".join(f'{src}."{table}"' for table in SOURCE_TABLES)
        + " IN SHARE ROW EXCLUSIVE MODE;",
    ]
    for table, definitions in _DEFINITIONS.items():
        fields = [f'"{column}" {kind}' for column, kind in definitions]
        if table == "generated_quote_lines":
            fields.append('PRIMARY KEY ("quote_id", "position")')
        type_names = {"TEXT": "text", "BIGINT": "bigint", "INTEGER": "integer",
                      "TIMESTAMPTZ": "timestamp with time zone", "DATE": "date", "BOOLEAN": "boolean",
                      "NUMERIC(38, 6)": "numeric(38,6)"}
        column_rows = ", ".join(
            f"('{column}', '{type_names[kind.removesuffix(' PRIMARY KEY').removesuffix(' NOT NULL')]}')"
            for column, kind in definitions
        )
        key_names = ", ".join(f"'{column}'" for column in PROJECTIONS[table]["primary_key"])
        statements.extend([
            f'CREATE TABLE IF NOT EXISTS {dst}."{table}" (\n  ' + ",\n  ".join(fields) + "\n);",
            f"""DO $contract$ BEGIN
  IF EXISTS (
    WITH expected(column_name, column_type) AS (VALUES {column_rows}), actual AS (
      SELECT a.attname::TEXT AS column_name, pg_catalog.format_type(a.atttypid,a.atttypmod) AS column_type
      FROM pg_catalog.pg_attribute a
      WHERE a.attrelid = '{dst}."{table}"'::regclass AND a.attnum > 0 AND NOT a.attisdropped
    )
    SELECT 1 FROM expected e FULL OUTER JOIN actual a USING (column_name)
    WHERE e.column_name IS NULL OR a.column_name IS NULL OR e.column_type <> a.column_type
  ) OR NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_class c WHERE c.oid = '{dst}."{table}"'::regclass
      AND c.relkind = 'r' AND c.relpersistence = 'p' AND NOT c.relrowsecurity
  ) OR ARRAY(
    SELECT a.attname::TEXT FROM pg_catalog.pg_constraint con
    CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY k(attnum,position)
    JOIN pg_catalog.pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
    WHERE con.conrelid = '{dst}."{table}"'::regclass AND con.contype = 'p' ORDER BY k.position
  ) <> ARRAY[{key_names}]::TEXT[] THEN
    RAISE EXCEPTION 'Quote analytics table {table} differs from its safe column/type/key contract';
  END IF;
END $contract$;""",
            f'ALTER TABLE {dst}."{table}" REPLICA IDENTITY FULL;',
            f'REVOKE ALL ON TABLE {dst}."{table}" FROM PUBLIC;',
        ])

    def function(name: str, args: str, returns: str, body: str, *, trigger: bool = False) -> None:
        statements.extend([
            f"""CREATE OR REPLACE FUNCTION {dst}."{name}"({args}) RETURNS {returns}
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog
SET timezone = 'UTC'
SET datestyle = 'ISO, YMD'
AS $function$
BEGIN
{body}
END
$function$;""",
            f'REVOKE ALL ON FUNCTION {dst}."{name}"(' +
            ("" if trigger else ", ".join(arg.strip().split()[-1] for arg in args.split(",") if arg.strip()))
            + ") FROM PUBLIC;",
        ])

    # Defensive casts keep historical optional JSON fields from rejecting new
    # operational writes. PostgreSQL numeric NaN/infinity aren't analytics money.
    for label, sql_type in (("money", "NUMERIC(38, 6)"), ("bigint", "BIGINT"),
                            ("timestamp", "TIMESTAMPTZ"), ("date", "DATE"),
                            ("boolean", "BOOLEAN")):
        finite = "  IF p_value IN ('NaN', 'Infinity', '-Infinity') THEN RETURN NULL; END IF;\n" if label == "money" else ""
        function(f"_try_{label}", "p_value TEXT", sql_type,
                 finite + f"  RETURN NULLIF(p_value, '')::{sql_type};\n"
                 "EXCEPTION WHEN invalid_text_representation OR numeric_value_out_of_range\n"
                 "  OR invalid_datetime_format OR datetime_field_overflow THEN RETURN NULL;")

    workspace_select = f"""SELECT d.draft_order_id, d.account_id, d.status,
  {dst}._try_money(d.subtotal::TEXT), {dst}._try_money(d.grand_total::TEXT), d.quote_id,
  d.version, d.revision_number, d.parent_draft_order_id, d.source_quote_id,
  d.created_at, GREATEST(d.updated_at, s.updated_at),
  s.payload #>> '{{quote_details,quote_name}}',
  COALESCE(s.payload ->> 'customer_status', 'not_sent'),
  {dst}._try_timestamp(s.payload ->> 'customer_status_at'),
  {dst}._try_date(s.payload #>> '{{quote_details,valid_until}}'),
  s.payload #>> '{{approval,status}}'
FROM {src}.draft_orders d
LEFT JOIN {src}.sales_order_state s ON s.draft_order_id = d.draft_order_id
WHERE d.draft_order_id = p_key"""
    function("_refresh_workspace", "p_key TEXT", "VOID", f"""
  {_upsert(dst, 'quote_workspaces', workspace_select)}
  DELETE FROM {dst}.quote_workspaces p WHERE p.draft_order_id = p_key
    AND NOT EXISTS (SELECT 1 FROM {src}.draft_orders d WHERE d.draft_order_id = p_key);
  PERFORM {dst}._refresh_account(d.account_id) FROM {src}.draft_orders d
    WHERE d.draft_order_id = p_key;
""")

    line_select = f"""SELECT l.id, l.draft_order_id, l.position, l.sku, l.title, l.category,
  l.quantity, {dst}._try_money(l.unit_price::TEXT), {dst}._try_money(l.total_price::TEXT),
  l.approval_required, l.warranty_eligible, l.is_addon, l.covers_sku
FROM {src}.draft_line_items l WHERE l.id = p_key"""
    function("_refresh_line", "p_key BIGINT", "VOID", f"""
  {_upsert(dst, 'quote_lines', line_select)}
  DELETE FROM {dst}.quote_lines p WHERE p.id = p_key
    AND NOT EXISTS (SELECT 1 FROM {src}.draft_line_items l WHERE l.id = p_key);
""")

    quote_select = f"""SELECT q.quote_id, q.draft_order_id, q.account_id, q.created_at,
  {dst}._try_money(COALESCE(q.payload #>> '{{commercial_snapshot,grand_total}}',
                           q.payload #>> '{{totals,grand_total}}')),
  {dst}._try_bigint(q.payload #>> '{{commercial_snapshot,revision_number}}'),
  COALESCE(q.payload #>> '{{approval_evidence,status}}',
           q.payload #>> '{{quote_document,pricing_controls,approval_status}}')
FROM {src}.quotes q WHERE q.quote_id = p_key"""
    # The modern snapshot is authoritative, INCLUDING an empty line array.
    # Fall back to legacy document equipment lines only when it is absent.
    lines_array = """CASE
    WHEN jsonb_typeof(q.payload #> '{commercial_snapshot,line_items}') = 'array'
      THEN q.payload #> '{commercial_snapshot,line_items}'
    WHEN jsonb_typeof(q.payload #> '{quote_document,equipment_lines}') = 'array'
      THEN q.payload #> '{quote_document,equipment_lines}'
    ELSE '[]'::jsonb END"""
    generated_line_select = f"""SELECT q.quote_id, item.ordinality - 1,
  COALESCE(item.line ->> 'sku', item.line ->> 'product_code'),
  COALESCE(item.line ->> 'title', item.line ->> 'description'), item.line ->> 'category',
  {dst}._try_bigint(item.line ->> 'quantity'),
  {dst}._try_money(COALESCE(item.line ->> 'unit_price', item.line ->> 'net_price')),
  {dst}._try_money(COALESCE(item.line ->> 'total_price', item.line ->> 'extended_price')),
  {dst}._try_boolean(item.line ->> 'approval_required'),
  {dst}._try_boolean(item.line ->> 'warranty_eligible'),
  {dst}._try_boolean(item.line ->> 'is_addon'), item.line ->> 'covers_sku'
FROM {src}.quotes q CROSS JOIN LATERAL
  jsonb_array_elements({lines_array}) WITH ORDINALITY AS item(line, ordinality)
WHERE q.quote_id = p_key"""
    function("_refresh_quote", "p_key TEXT", "VOID", f"""
  {_upsert(dst, 'generated_quotes', quote_select)}
  {_upsert(dst, 'generated_quote_lines', generated_line_select)}
  DELETE FROM {dst}.generated_quote_lines p WHERE p.quote_id = p_key
    AND NOT EXISTS (
      SELECT 1 FROM {src}.quotes q CROSS JOIN LATERAL
        jsonb_array_elements({lines_array}) WITH ORDINALITY AS item(line, ordinality)
      WHERE q.quote_id = p_key AND item.ordinality - 1 = p.position);
  DELETE FROM {dst}.generated_quotes p WHERE p.quote_id = p_key
    AND NOT EXISTS (SELECT 1 FROM {src}.quotes q WHERE q.quote_id = p_key);
""")

    approval_select = f"""SELECT a.request_id, a.draft_order_id,
  COALESCE(a.payload ->> 'account_id', d.account_id), a.payload ->> 'status',
  a.payload ->> 'required_role',
  COALESCE({dst}._try_timestamp(a.payload ->> 'requested_at'), a.created_at),
  {dst}._try_timestamp(a.payload ->> 'decided_at')
FROM {src}.sales_approval_requests a
LEFT JOIN {src}.draft_orders d ON d.draft_order_id = a.draft_order_id
WHERE a.request_id = p_key"""
    function("_refresh_approval", "p_key TEXT", "VOID", f"""
  {_upsert(dst, 'approval_requests', approval_select)}
  DELETE FROM {dst}.approval_requests p WHERE p.request_id = p_key
    AND NOT EXISTS (SELECT 1 FROM {src}.sales_approval_requests a WHERE a.request_id = p_key);
""")

    account_fields = ",\n  ".join(
        f"CASE WHEN s.payload ? '{field}' THEN s.payload ->> '{field}' "
        f"ELSE to_jsonb(r) ->> '{field}' END"
        for field in ("name", "segment", "city", "state", "region")
    )
    account_select = f"""SELECT COALESCE(s.account_id, r.account_id), {account_fields},
  CASE WHEN s.payload ? 'account_record_type' THEN s.payload ->> 'account_record_type'
    WHEN to_jsonb(r) ? 'account_record_type' THEN to_jsonb(r) ->> 'account_record_type'
    WHEN r.account_id IS NOT NULL THEN 'reference_account' ELSE 'operational_account' END,
  CASE WHEN s.payload ? 'archived' THEN {dst}._try_boolean(s.payload ->> 'archived')
    WHEN to_jsonb(r) ? 'archived' THEN {dst}._try_boolean(to_jsonb(r) ->> 'archived')
    ELSE FALSE END
FROM {src}.sales_accounts s FULL OUTER JOIN {ref}.accounts r ON r.account_id = s.account_id
WHERE COALESCE(s.account_id, r.account_id) = p_key"""
    function("_refresh_account", "p_key TEXT", "VOID", f"""
  {_upsert(dst, 'accounts', account_select)}
  DELETE FROM {dst}.accounts p WHERE p.account_id = p_key
    AND NOT EXISTS (SELECT 1 FROM {src}.sales_accounts s WHERE s.account_id = p_key)
    AND NOT EXISTS (SELECT 1 FROM {ref}.accounts r WHERE r.account_id = p_key);
""")

    # Fixed trigger destinations only. No caller-controlled SQL or search path.
    handlers = {
        "draft_orders": ("_refresh_workspace", "draft_order_id"),
        "sales_order_state": ("_refresh_workspace", "draft_order_id"),
        "draft_line_items": ("_refresh_line", "id"),
        "quotes": ("_refresh_quote", "quote_id"),
        "sales_approval_requests": ("_refresh_approval", "request_id"),
        "sales_accounts": ("_refresh_account", "account_id"),
    }
    for table, (handler, key) in handlers.items():
        fname = f"_on_{table}"
        function(fname, "", "TRIGGER", f"""
  IF TG_TABLE_SCHEMA <> '{source_schema}' OR TG_TABLE_NAME <> '{table}' THEN
    RAISE EXCEPTION 'Unexpected quote analytics trigger source';
  END IF;
  IF TG_OP = 'DELETE' THEN
    PERFORM {dst}."{handler}"(OLD."{key}");
  ELSE
    IF TG_OP = 'UPDATE' AND OLD."{key}" IS DISTINCT FROM NEW."{key}" THEN
      PERFORM {dst}."{handler}"(OLD."{key}");
    END IF;
    PERFORM {dst}."{handler}"(NEW."{key}");
  END IF;
  RETURN NULL;
""", trigger=True)
        statements.extend([
            f"""DO $trigger_contract$ BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_catalog.pg_trigger t
    WHERE t.tgrelid = '{src}."{table}"'::regclass AND t.tgname = 'quote_analytics_project'
      AND t.tgfoid <> '{dst}."{fname}"()'::regprocedure
  ) THEN
    RAISE EXCEPTION 'Existing quote analytics trigger targets another projection; refusing to replace it';
  END IF;
END $trigger_contract$;""",
            f'CREATE OR REPLACE TRIGGER quote_analytics_project AFTER INSERT OR UPDATE OR DELETE ON {src}."{table}" '
            f'FOR EACH ROW EXECUTE FUNCTION {dst}."{fname}"();',
        ])

    # Source locks prevent a write from falling between backfill and trigger
    # installation. Updating only differing fields keeps repeated runs quiet.
    statements.extend([
        f"SELECT {dst}._refresh_account(keys.account_id) FROM ("
        f"SELECT account_id FROM {src}.sales_accounts UNION SELECT account_id FROM {ref}.accounts"
        f" UNION SELECT account_id FROM {dst}.accounts) keys;",
        f"SELECT {dst}._refresh_workspace(keys.draft_order_id) FROM ("
        f"SELECT draft_order_id FROM {src}.draft_orders UNION SELECT draft_order_id FROM {dst}.quote_workspaces) keys;",
        f"SELECT {dst}._refresh_line(keys.id) FROM (SELECT id FROM {src}.draft_line_items"
        f" UNION SELECT id FROM {dst}.quote_lines) keys;",
        f"SELECT {dst}._refresh_quote(keys.quote_id) FROM (SELECT quote_id FROM {src}.quotes"
        f" UNION SELECT quote_id FROM {dst}.generated_quotes UNION SELECT quote_id FROM {dst}.generated_quote_lines) keys;",
        f"SELECT {dst}._refresh_approval(keys.request_id) FROM (SELECT request_id FROM {src}.sales_approval_requests"
        f" UNION SELECT request_id FROM {dst}.approval_requests) keys;",
    ])
    return "\n\n".join(statements) + "\n"
