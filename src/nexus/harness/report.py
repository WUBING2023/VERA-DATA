"""Portable report for the synthetic walkthrough. No model or storage access."""
import json
from pathlib import Path


def render(results):
    payload = json.dumps(results, ensure_ascii=False).replace("<", r"\u003c")
    return Path(__file__).with_name("walkthrough.html").read_text(encoding="utf-8").replace("__CASES__", payload)
