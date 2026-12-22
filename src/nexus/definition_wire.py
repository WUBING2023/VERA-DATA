"""Address variables by physical column in model responses while keeping Definition unchanged."""

import json

from .optimization_contracts import Definition


def unique_members(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate_json_member")
        result[name] = value
    return result


class AddressedDefinition:
    definition = Definition

    @classmethod
    def model_json_schema(cls):
        schema = cls.definition.model_json_schema()
        variable = schema["$defs"]["Variable"]
        variable["properties"].pop("field")
        variable["required"].remove("field")
        schema["properties"]["variables"] = {
            "type": "object", "additionalProperties": {"$ref": "#/$defs/Variable"}, "maxProperties": 128,
            "description": "Use one object member per physical source field, keyed by source.field.",
        }
        schema.setdefault("required", []).append("variables")
        return schema

    @classmethod
    def model_validate_json(cls, content):
        raw = json.loads(content, object_pairs_hook=unique_members)
        if not isinstance(raw, dict) or not isinstance(raw.get("variables"), dict):
            raise ValueError("variables_must_be_addressed_by_column")
        variables = []
        for address, details in raw["variables"].items():
            source, separator, field = address.partition(".")
            if not separator or not source or not field or not isinstance(details, dict) or "field" in details:
                raise ValueError("invalid_column_address")
            variables.append({**details, "field": {"source": source, "field": field}})
        return cls.definition.model_validate({**raw, "variables": variables})
