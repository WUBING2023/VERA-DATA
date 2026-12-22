"""The optional Pi tool-argument boundary. Nexus owns execution and approvals."""

import json
import os
import subprocess
from pathlib import Path

from .store import canonical


def available():
    return os.environ.get("NEXUS_PI_RUNTIME") == "1"


def tool_spec(name, schema):
    return {"type": "function", "function": {"name": name, "description": "Submit the typed result to Nexus.",
                                             "parameters": schema}}


def submitted_arguments(message, name):
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != 1:
        return None
    call = calls[0]
    if not isinstance(call, dict) or call.get("type") != "function":
        return None
    tool = call.get("function")
    if not isinstance(tool, dict) or tool.get("name") != name:
        return None
    return tool.get("arguments")


def validate(schema, arguments):
    """Run a fixed offline checker. No provider keys or tool execution cross this boundary."""
    from .model import ModelError

    def unique_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate object key")
        return result

    try:
        json.loads(arguments, object_pairs_hook=unique_fields)
    except (TypeError, ValueError):
        raise ModelError("结构化提交的参数不是有效 JSON。", code="model_json_syntax") from None
    default = Path(__file__).resolve().parents[2] / "runtime" / "pi"
    bridge = (Path(os.environ.get("NEXUS_PI_HOME") or default) / "validate.mjs").resolve()
    env = {name: value for name, value in os.environ.items()
           if name.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    try:
        process = subprocess.run(["node", str(bridge)], check=True, capture_output=True, encoding="utf-8",
                                 input=canonical({"schema": schema, "arguments": arguments}),
                                 timeout=5, env=env)
        valid = json.loads(process.stdout)["valid"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ModelError("Pi 参数校验运行时不可用。", code="tool_validator_unavailable") from None
    if valid is not True:
        raise ModelError("结构化提交未通过 Pi 参数校验。", code="model_contract_invalid")
