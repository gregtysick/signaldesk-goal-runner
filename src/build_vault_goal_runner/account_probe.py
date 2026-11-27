"""Read Codex account/rate-limit/model metadata, with no model turn or login change.

The account binding is a deterministic local fingerprint of account/read's
ChatGPT email field. It is pseudonymous, not secret: email addresses can be
guessed. No credential files are inspected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import subprocess
import threading
import time


def account_binding(account):
    if not isinstance(account, dict) or account.get("type") != "chatgpt":
        return None
    email = account.get("email")
    if not isinstance(email, str) or email != email.strip() or email.count("@") != 1:
        return None
    local, domain = email.split("@")
    if not local or not domain or any(c.isspace() or ord(c) < 32 for c in email):
        return None
    # Domain separation permits the format to change without confusing grants.
    value = "bvgr-account-email-v1\0" + email.casefold()
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def probe(executable, *, cwd=None, env=None):
    job = None
    if os.name == "nt":
        from .windows_job import MetadataJob
        job = MetadataJob()
    # app-server does not support --ignore-user-config. Explicit route overrides
    # match exec, but other user configuration can still affect this process.
    process = subprocess.Popen([str(executable), "-c", 'forced_login_method="chatgpt"',
                                "-c", 'model_provider="openai"', "app-server"],
                               cwd=cwd, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    messages = queue.Queue()

    def reader():
        for line in process.stdout:
            try: messages.put(json.loads(line))
            except ValueError: pass

    threading.Thread(target=reader, daemon=True).start()

    def send(value):
        process.stdin.write(json.dumps(value) + "\n"); process.stdin.flush()

    def rpc(ident, method, params=None):
        request = {"id": ident, "method": method}
        if params is not None: request["params"] = params
        send(request)
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try: response = messages.get(timeout=max(.01, end - time.monotonic()))
            except queue.Empty: break
            if response.get("id") == ident:
                # Provider errors may contain identity or credential material.
                if "error" in response: raise RuntimeError(f"read-only metadata RPC failed: {method}")
                return response["result"]
        raise RuntimeError(f"read-only metadata RPC timed out: {method}")

    try:
        if job is not None: job.attach(process)
        rpc(1, "initialize", {"clientInfo": {"name": "build_vault_goal_runner", "version": "0.0.2"}})
        send({"method": "initialized"})
        account = rpc(2, "account/read", {"refreshToken": False})
        limits = rpc(3, "account/rateLimits/read")
        models = rpc(4, "model/list", {"limit": 100})
        identity = account.get("account") or {}
        return {"observed_at": time.time(), "auth_type": identity.get("type"), "plan": identity.get("planType"),
                "account_binding": account_binding(identity),
                "limits": {k: limits.get(k) for k in ("ordinaryUsageAllowed", "rateLimits", "rateLimitsByLimitId")}, "models": [{k: row.get(k) for k in ("id", "model", "supportedReasoningEfforts")} for row in models.get("data", [])],
                "models_next_cursor": models.get("nextCursor")}
    finally:
        process.terminate()
        try: process.wait(timeout=5)
        except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
        if job is not None: job.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    args = parser.parse_args()
    print(json.dumps(probe(args.executable), indent=2))
