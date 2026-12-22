def schema_for(metadata: dict | None, source: str) -> dict:
    if not isinstance(metadata, dict):
        return {}
    if "fields" in metadata and isinstance(metadata["fields"], dict):
        return metadata
    schema = metadata.get(source)
    return schema if isinstance(schema, dict) else {}


def column_metadata(metadata: dict | None, source: str, field: str) -> dict:
    columns = schema_for(metadata, source).get("fields", {})
    column = columns.get(field) if isinstance(columns, dict) else None
    return column if isinstance(column, dict) else {}


def is_missing(value) -> bool:
    return value is None or isinstance(value, str) and not value.strip()
