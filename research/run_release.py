"""Run published synthetic requests with an authorized Chat Completions service.

Run from nexus/ using python -m research.run_release. Requires an explicit case
or suite and a new output directory. The ordinary file planner stays local.
"""
import argparse
import json
import time
from pathlib import Path

import httpx

from nexus.harness.agent import run_agent
from nexus.harness.deepseek import DeepSeekThinking
from nexus.model import ChatModel
from research.replay_release import DIRECTORY, grade, load, workspace


def run_one(task, model):
    w = workspace(task)
    calls = []

    def begin(request):
        if str(request.url) != model.url:
            raise ValueError("Unexpected endpoint")
        calls.append({"left": w.remaining})

    def record(response):
        response.read()
        call = calls[-1]
        call["http"] = response.status_code
        if response.status_code == 200:
            body = response.json()
            answer = body["choices"][0]["message"]
            call.update(model=body.get("model"),
                        decision=[item["function"] for item in answer.get("tool_calls") or []],
                        usage={k: v for k, v in (body.get("usage") or {}).items() if type(v) is int})

    with httpx.Client(timeout=240, trust_env=False, follow_redirects=False,
                      event_hooks={"request": [begin], "response": [record]}) as client:
        chat = DeepSeekThinking(model=model.model, api_key=model.api_key, temperature=0,
                                base_url=model.url.removesuffix("/chat/completions"),
                                extra_body={"thinking": {"type": "enabled"}}, reasoning_effort="high",
                                http_client=client, timeout=240, max_retries=0, use_responses_api=False)
        start = time.monotonic()
        result = run_agent(task["request"], w, chat)
        elapsed = round((time.monotonic() - start) * 1000)
    return dict(status=result.status, reason=result.reason, actual=result.value, history=w.history,
                calls=calls, wall_ms=elapsed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--task")
    choice.add_argument("--suite", choices=["history", "blind"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--record-only", action="store_true",
                        help="Save model runs without loading scoring features from an older checkout.")
    args = parser.parse_args()
    bundle = load(DIRECTORY / "evidence.json.gz")
    if args.task and args.task not in bundle["cases"]:
        parser.error("Unknown published task")
    ids = [args.task] if args.task else bundle["suites"][args.suite]
    model = ChatModel.from_env()
    args.output.mkdir(mode=0o700)
    for key in ids:
        case = bundle["cases"][key]
        run = run_one(case["task"], model)
        path = args.output / (key + ".json")
        with path.open("x", encoding="utf-8") as stream:
            json.dump(run, stream, ensure_ascii=False, indent=2)
        if args.record_only:
            print(key, run["reason"], "recorded", run["wall_ms"], "ms", flush=True)
            continue
        passed = grade(case, run, key in bundle["suites"]["blind"], bundle["ignore"])
        print(key, run["reason"], "pass" if passed else "fail", run["wall_ms"], "ms", flush=True)


if __name__ == "__main__":
    main()
