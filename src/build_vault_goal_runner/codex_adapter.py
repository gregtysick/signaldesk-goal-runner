"""Codex exec adapter. No credential changes, API fallback, or account rotation.

The reviewed dispatch-grant file is deliberately separate from init: creating a
pilot is not evidence that model budget/provider qualification has passed.
Metadata and exec share the route overrides, environment, auth home and cwd.
The app-server cannot ignore user config, while exec does; nor can this adapter
atomically bind the observed login to a later exec process. Independent review
and zero-spend evidence remain required before real goal runs.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from math import isfinite
from pathlib import Path

from .pilot import digest, read_json, save
from .state import StateError


class CapacityUnavailable(StateError):
    """A known subscription limit: wait without launching a model turn."""
    def __init__(self, retry_at):
        if type(retry_at) not in (int, float) or not isfinite(retry_at):
            raise StateError("invalid capacity retry time")
        super().__init__("subscription capacity unavailable; waiting for provider reset")
        self.retry_at = retry_at


def sanitized_env():
    return {k: v for k, v in os.environ.items() if k.upper() not in
            {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "CODEX_ACCESS_TOKEN"}}


def valid_binding(value):
    return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None


def qualify(root, profile, pin, *, cwd=None, env=None):
    grant_path = root / "dispatch-grant.json"
    if not grant_path.is_file():
        raise StateError("Codex dispatch grant missing: subscription-only budget qualification required")
    grant = read_json(grant_path)
    if (grant.get("manifest_sha256") != pin or grant.get("incremental_spend_ceiling") != 0
            or grant.get("subscription_only") is not True or grant.get("independent_review") != "PASS"
            or not grant.get("approval_source") or not grant.get("review_evidence")
            or time.time() >= grant.get("expires_at", 0) or profile["id"] not in grant.get("profiles", [])
            or not valid_binding(grant.get("account_binding"))):
        raise StateError("Codex dispatch qualification invalid or expired")
    if os.name != "nt":
        raise StateError("this Codex process adapter is qualified only for Windows")
    # Verify executable before even the metadata invocation.
    command(profile, root / "unused-schema.json")
    from .account_probe import probe
    observation = probe(profile["executable"], cwd=cwd if cwd is not None else root,
                        env=env if env is not None else sanitized_env())
    if (not valid_binding(observation.get("account_binding"))
            or observation["account_binding"] != grant["account_binding"]):
        raise StateError("Codex account binding missing or changed; no dispatch")
    limits = observation.get("limits") or {}
    bucket = limits.get("rateLimits") or {}
    credits = bucket.get("credits") or {}
    windows = [bucket.get("primary"), bucket.get("secondary")]
    if (observation.get("auth_type") != "chatgpt" or observation.get("plan") != grant.get("plan")
            or type(limits.get("ordinaryUsageAllowed")) is not bool
            or credits.get("hasCredits") is not False or credits.get("unlimited") is not False
            or str(credits.get("balance")) not in ("0", "0.0")
            or any(not isinstance(w, dict) or type(w.get("usedPercent")) not in (int, float)
                   or not 0 <= w["usedPercent"] <= 100 for w in windows)):
        raise StateError("subscription quota or zero-paid-credit preflight unavailable; no dispatch")
    if (limits.get("ordinaryUsageAllowed") is not True or bucket.get("rateLimitReachedType") is not None
            or any(w["usedPercent"] >= 100 for w in windows)):
        resets = [w["resetsAt"] for w in windows if w["usedPercent"] >= 100 and type(w.get("resetsAt")) in (int, float)
                  and isfinite(w["resetsAt"]) and time.time() < w["resetsAt"] <= time.time()+32*86400]
        raise CapacityUnavailable(max([time.time()+300, *resets]))
    choices = [m for m in observation["models"] if m.get("model") == profile["model"]]
    if len(choices) != 1 or profile["reasoning"] not in [r["reasoningEffort"] for r in choices[0].get("supportedReasoningEfforts", [])]:
        raise StateError("requested model/reasoning is unavailable")
    return observation


def command(profile, schema):
    executable = Path(profile["executable"])
    if not executable.is_absolute() or executable.suffix.lower() != ".exe" or not executable.is_file():
        raise StateError("pin the native Codex executable; shell shims are unsupported")
    if digest(executable.read_bytes()) != profile["executable_sha256"]:
        raise StateError("Codex executable changed; requalification required")
    return [str(executable), "exec", "--ignore-user-config", "--sandbox", "read-only",
            "--ephemeral", "--skip-git-repo-check", "--json", "--color", "never",
            "--disable", "apps", "--disable", "plugins", "--disable", "shell_tool",
            "--disable", "multi_agent", "--disable", "multi_agent_v2", "-c", 'web_search="disabled"',
            "--model", profile["model"], "-c", 'forced_login_method="chatgpt"',
            "-c", 'model_provider="openai"', "-c", 'approval_policy="never"',
            "-c", "model_reasoning_effort=" + json.dumps(profile["reasoning"]),
            "--output-schema", str(schema), "-"]


def execute(request, run_dir):
    profile = request["profile"]
    if request["role"] == "worker":
        properties = {"files": {"type": "object", "properties": {n: {"type": "string"} for n in request["task"]["outputs"]},
                                "required": request["task"]["outputs"], "additionalProperties": False}}
        prompt = "Implement only the bounded task below. Return complete UTF-8 file contents in the JSON schema. Do not use tools. Do not alter files or settings."
    else:
        properties = {"accepted": {"type": "boolean"}, "findings": {"type": "string"}}
        prompt = "Independently review the exact files against task acceptance criteria. Fail defects and incomplete work. Return your decision and actionable findings. Do not use tools."
    schema = {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}
    save(run_dir / "schema.json", schema)
    env = sanitized_env()
    cmd = command(profile, run_dir / "schema.json")
    raw_request = {k: request[k] for k in ("goal", "task", "files", "feedback")}
    (run_dir / "prompt.txt").write_bytes((prompt + "\n" + json.dumps(raw_request)).encode())
    from .windows_job import run
    # Repeat the full grant and account check immediately before model launch.
    observation = qualify(run_dir.parents[1], profile, request["manifest_sha256"], cwd=run_dir, env=env)
    save(run_dir / "account-before.json", observation)
    try:
        code = run(cmd, cwd=run_dir, env=env, stdin_path=run_dir / "prompt.txt", stdout_path=run_dir / "codex.jsonl",
                   stderr_path=run_dir / "codex.stderr", timeout=profile.get("timeout_seconds", 90))
    except subprocess.TimeoutExpired:
        raise StateError("Codex process tree stopped at timeout; provider usage requires reconciliation")
    if code != 0:
        raise StateError(f"Codex exit {code}; see retained logs")
    events = [json.loads(line) for line in (run_dir / "codex.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    if any(e.get("type") in ("error", "turn.failed") for e in events) or not any(e.get("type") == "turn.completed" for e in events):
        raise StateError("Codex turn not successfully completed")
    if any(e.get("type", "").startswith("item.") and e.get("item", {}).get("type") not in ("agent_message", "reasoning") for e in events):
        raise StateError("unexpected tool activity; reconcile effects before further calls")
    for event in events:
        if event.get("type") == "turn.completed":
            usage = event.get("usage")
            if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("input_tokens", "output_tokens")):
                raise StateError("Codex usage is missing or unaccounted; reconcile before further calls")
            if any(type(value) is not int or value < 0 for key, value in usage.items() if key.endswith("_tokens")):
                raise StateError("invalid Codex token accounting")
    messages = [e["item"]["text"] for e in events if e.get("type") == "item.completed" and e.get("item", {}).get("type") == "agent_message"]
    if not messages:
        raise StateError("Codex returned no structured result")
    answer = json.loads(messages[-1])
    if request["role"] == "reviewer":
        answer["artifacts"] = {n: digest(v.encode()) for n, v in request["files"].items()}
    save(run_dir / "usage.json", [e for e in events if e.get("type") == "turn.completed"])
    return answer
