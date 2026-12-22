from decimal import Decimal

from psycopg import sql


NUMERIC_TYPES = {
    "bigint",
    "decimal",
    "double precision",
    "integer",
    "numeric",
    "real",
    "smallint",
}
PROFILE_TABLES = {"loans", "payments"}


def _profile_table(conn, table, loan_type):
    columns = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
        ("warehouse", table),
    ).fetchall()
    if not columns:
        raise RuntimeError(f"Warehouse table {table!r} has no visible columns")

    selections = [sql.SQL("COUNT(*) AS {}").format(sql.Identifier("row_count"))]
    for name, data_type in columns:
        column = sql.Identifier(name)
        selections.append(sql.SQL("COUNT(*) FILTER (WHERE {} IS NULL) AS {}").format(
            column, sql.Identifier(f"{name}__missing_count")))
        if data_type in NUMERIC_TYPES:
            for function, suffix in (
                ("MIN", "min"),
                ("MAX", "max"),
                ("AVG", "avg"),
                ("STDDEV_POP", "stddev"),
            ):
                selections.append(sql.SQL("{}({}) AS {}").format(
                    sql.SQL(function), column, sql.Identifier(f"{name}__{suffix}")))
        else:
            selections.extend((
                sql.SQL("COUNT(DISTINCT {}) AS {}").format(
                    column, sql.Identifier(f"{name}__unique_count")),
                sql.SQL("mode() WITHIN GROUP (ORDER BY {}) AS {}").format(
                    column, sql.Identifier(f"{name}__most_frequent")),
            ))

    query = sql.SQL("SELECT {} FROM {}").format(
        sql.SQL(", ").join(selections),
        sql.Identifier("warehouse", table),
    ) + sql.SQL(" WHERE loan_type = %s")
    cursor = conn.execute(query, (loan_type,))
    values = dict(zip(
        (description.name for description in cursor.description),
        cursor.fetchone(),
    ))
    row_count = values["row_count"]

    fields = {}
    for name, data_type in columns:
        missing_count = values[f"{name}__missing_count"]
        metrics = {
            "missing_count": missing_count,
            "missing_percent": missing_count * 100.0 / row_count if row_count else 0.0,
        }
        if data_type in NUMERIC_TYPES:
            for suffix in ("min", "max", "avg", "stddev"):
                value = values[f"{name}__{suffix}"]
                metrics[suffix] = float(value) if isinstance(value, Decimal) else value
        else:
            metrics["unique_count"] = values[f"{name}__unique_count"]
            metrics["most_frequent"] = values[f"{name}__most_frequent"]
        fields[name] = metrics

    return {"row_count": row_count, "fields": fields}


def profile_dataset(conn, loan_type):
    """Profile loans and payments using aggregates under the caller's RLS scope."""
    return {
        table: _profile_table(conn, table, loan_type)
        for table in sorted(PROFILE_TABLES)
    }
