"""Read-only Multica discovery and exact-input Verifier protocol.

Uses the existing authenticated CLI. This module cannot create, assign, cancel,
or start agents/issues. Qualification evidence is separate from heartbeat state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


class IntegrationError(RuntimeError):
    pass


def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _uuid(value):
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise IntegrationError("canonical UUID required") from None
    return value


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _slug(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is None:
        raise IntegrationError("safe profile slug required")
    return value


def _revision(value):
    if not ((type(value) is int and value >= 0) or (type(value) is str and value.strip())):
        raise IntegrationError("nonnegative integer or nonempty string issue revision required")
    return value


def _same_revision(left, right):
    return type(left) is type(right) and left == right


def _issue(value, workspace_id):
    if not isinstance(value, dict):
        raise IntegrationError("invalid issue record")
    _uuid(value.get("id"))
    if value.get("workspace_id") != workspace_id:
        raise IntegrationError("issue/workspace binding mismatch")
    _revision(value.get("revision"))
    if not isinstance(value.get("status"), str) or not value["status"].strip():
        raise IntegrationError("issue status required")
    if value.get("project_id") is not None:
        _uuid(value["project_id"])
    return value


def agent_fingerprint(agent):
    """No custom environment or credential/config contents are exported."""
    fields = ("id", "name", "runtime_id", "model", "thinking_level", "service_tier",
              "permission_mode", "max_concurrent_tasks")
    public = {key: agent.get(key) for key in fields}
    instructions = agent.get("instructions")
    public["instructions_sha256"] = hashlib.sha256(instructions.encode()).hexdigest() if isinstance(instructions, str) else None
    args = agent.get("custom_args")
    public["custom_args_sha256"] = checksum(args)
    public["profile_selector"] = (args[1] if isinstance(args, list) and len(args) == 2
                                  and args[0] in ("-p", "--profile") and isinstance(args[1], str)
                                  and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", args[1]) else None)
    public["configuration_sha256"] = checksum(public)
    return public


class ReadOnlyClient:
    READS = {("workspace", "list"), ("agent", "list"), ("agent", "get"), ("agent", "tasks"),
             ("runtime", "list"), ("project", "get"), ("issue", "get"), ("issue", "runs"), ("issue", "run-messages")}

    def __init__(self, executable, workspace_id, profile=None):
        self.executable = Path(executable)
        if not self.executable.is_absolute() or not self.executable.is_file():
            raise IntegrationError("existing absolute CLI executable required")
        self.workspace_id = _uuid(workspace_id)
        self.profile = _slug(profile) if profile is not None else None

    def _command(self, args, label):
        prefix = [str(self.executable)]
        if self.profile is not None:
            prefix.extend(["--profile", self.profile])
        prefix.extend(["--workspace-id", self.workspace_id])
        try:
            result = subprocess.run(prefix + args, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise IntegrationError("Multica metadata read failed") from exc
        if result.returncode:
            raise IntegrationError(f"Multica {label} read failed (exit {result.returncode})")
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise IntegrationError("Multica returned invalid JSON") from None

    def read(self, group, operation, ident=None):
        if (group, operation) not in self.READS:
            raise IntegrationError("mutation is not supported by the read-only client")
        needs_id = (group, operation) not in {("workspace", "list"), ("agent", "list"), ("runtime", "list")}
        if needs_id:
            _uuid(ident)
        elif ident is not None:
            raise IntegrationError("unexpected read selector")
        args = [group, operation]
        if ident is not None:
            args.append(ident)
        return self._command(args + ["--output", "json"], f"{group}/{operation}")

    def issue_inventory(self, *, max_pages=1000):
        """Return a complete inventory only after an explicit terminal page.

        The API must return a stable total and records with id, workspace_id,
        revision and status. A bounded scan cannot prove snapshot isolation;
        callers should recheck revisions before acting on any recommendation.
        """
        if type(max_pages) is not int or max_pages < 1:
            raise IntegrationError("positive page bound required")
        issues, ids, pages = [], set(), set()
        total = None
        offset = 0
        for _ in range(max_pages):
            page = self._command(["issue", "list", "--limit", "100", "--offset", str(offset), "--output", "json"], "issue/list")
            if (not isinstance(page, dict) or type(page.get("has_more")) is not bool
                    or not isinstance(page.get("issues"), list) or type(page.get("total")) is not int
                    or page["total"] < 0 or len(page["issues"]) > 100):
                raise IntegrationError("invalid inventory page")
            for key, expected in (("offset", offset), ("limit", 100)):
                if key in page and (type(page[key]) is not int or page[key] != expected):
                    raise IntegrationError("inventory pagination mismatch")
            if total is None:
                total = page["total"]
            elif total != page["total"]:
                raise IntegrationError("unstable inventory total")
            try:
                page_hash = checksum(page["issues"])
            except (TypeError, ValueError):
                raise IntegrationError("invalid inventory page") from None
            if page_hash in pages:
                raise IntegrationError("duplicate inventory page")
            pages.add(page_hash)
            for item in page["issues"]:
                _issue(item, self.workspace_id)
                if item["id"] in ids:
                    raise IntegrationError("duplicate issue or unstable revision")
                ids.add(item["id"])
                issues.append(dict(item))
            if len(issues) > total:
                raise IntegrationError("inventory exceeds total")
            if page["has_more"] and not page["issues"]:
                raise IntegrationError("inventory pagination cannot advance")
            offset += len(page["issues"])
            if not page["has_more"]:
                if len(issues) != total:
                    raise IntegrationError("incomplete inventory")
                return {"workspace_id": self.workspace_id, "complete": True, "total": total, "issues": issues}
        raise IntegrationError("inventory page bound reached")

    def snapshot(self, project_id):
        workspaces = self.read("workspace", "list")
        if not isinstance(workspaces, list) or len([w for w in workspaces if w.get("id") == self.workspace_id]) != 1:
            raise IntegrationError("workspace identity missing or ambiguous")
        workspace = next(w for w in workspaces if w.get("id") == self.workspace_id)
        project = self.read("project", "get", project_id)
        if project.get("workspace_id") != self.workspace_id or project.get("id") != project_id:
            raise IntegrationError("project/workspace binding mismatch")
        runtimes = self.read("runtime", "list")
        agents = self.read("agent", "list")
        if not isinstance(runtimes, list) or not isinstance(agents, list):
            raise IntegrationError("invalid agent/runtime listing")
        rows = []
        for summary in agents:
            ident = _uuid(summary["id"])
            details = self.read("agent", "get", ident)
            if details.get("id") != ident or details.get("workspace_id") != self.workspace_id:
                raise IntegrationError("agent/workspace binding mismatch")
            tasks = self.read("agent", "tasks", ident)
            if not isinstance(tasks, list):
                raise IntegrationError("invalid task listing")
            row = agent_fingerprint(details)
            row["recent_tasks"] = [{k: task.get(k) for k in ("id", "issue_id", "status", "created_at", "completed_at")}
                                   for task in tasks[:3]]
            row["busy"] = any(task.get("status") in ("running", "queued", "cancelling", "stopping") for task in tasks)
            row["qualified"] = False  # runtime metadata never constitutes qualification
            rows.append(row)
        return {"observed_at": time.time(), "cli_sha256": hashlib.sha256(self.executable.read_bytes()).hexdigest(),
                "workspace": {"id": workspace["id"], "name": workspace.get("name")},
                "project": {k: project.get(k) for k in ("id", "title", "status", "lead_id", "lead_type")},
                "runtimes": [{k: r.get(k) for k in ("id", "name", "status", "last_seen_at")} for r in runtimes],
                "agents": rows, "read_only": True}


def review_packet(task_id, implementer_id, reviewer_id, source_revision, artifact_hashes, required_checks, *, context):
    for value in (task_id, implementer_id, reviewer_id):
        if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9:_-]{1,100}", value) is None:
            raise IntegrationError("stable task/actor reference required")
    if implementer_id == reviewer_id:
        raise IntegrationError("implementer cannot be its own Verifier")
    if not isinstance(source_revision, str) or re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", source_revision) is None:
        raise IntegrationError("exact source revision required")
    if not isinstance(artifact_hashes, dict) or not artifact_hashes or any(not isinstance(k, str) or not k or not _sha(v) for k, v in artifact_hashes.items()):
        raise IntegrationError("exact nonempty artifact set required")
    if any("\\" in name or ":" in name or any(p in ("", ".", "..") for p in name.split("/")) for name in artifact_hashes):
        raise IntegrationError("artifact paths must stay relative to the frozen worktree")
    if (not isinstance(required_checks, list) or not required_checks
            or any(not isinstance(c, str) or not c for c in required_checks)
            or len(set(required_checks)) != len(required_checks)):
        raise IntegrationError("explicit required checks required")
    if (not isinstance(context, dict) or not _sha(context.get("manifest_sha256"))
            or any(not isinstance(context.get(k), str) or not context[k].strip()
                   for k in ("plan_ref", "implementer_run_id", "worktree_ref", "receipt_root"))
            or not isinstance(context.get("test_write_roots"), list)
            or any(not isinstance(p, str) or not p.strip() for p in context["test_write_roots"])
            or type(context.get("repair_count")) is not int or type(context.get("repair_limit")) is not int
            or not 0 <= context["repair_count"] <= context["repair_limit"]):
        raise IntegrationError("approved task, frozen worktree, write scope, retry history and receipt context required")
    packet = {"protocol": "build-vault-review/1", "request_id": str(uuid.uuid4()), "task_id": task_id,
              "implementer_id": implementer_id, "reviewer_id": reviewer_id, "source_revision": source_revision,
              "artifact_hashes": dict(artifact_hashes), "required_checks": list(required_checks),
              "context": dict(context), "review_only": True, "worktree_read_only": True, "implementation_changes_allowed": False}
    return {**packet, "packet_sha256": checksum(packet)}


@dataclass(frozen=True)
class ObservedCheck:
    """Trusted collector input from actual runtime/test observations, never LLM output."""
    task_id: str
    reviewer_id: str
    run_id: str
    source_revision: str
    artifact_hashes: dict
    passed: bool
    evidence: bytes


def accept_review(packet, result, *, observed_agent_id, observed_run_id, observed_evidence=None):
    """Bind review to actual runtime/test observations supplied outside model output."""
    body = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if checksum(body) != packet.get("packet_sha256"):
        raise IntegrationError("review packet changed")
    if observed_agent_id != packet["reviewer_id"] or observed_agent_id == packet["implementer_id"]:
        raise IntegrationError("actual reviewing actor is not independent/expected")
    _uuid(observed_run_id)
    if observed_run_id == packet["context"]["implementer_run_id"]:
        raise IntegrationError("implementer context cannot serve as the reviewing execution")
    expected = {"task_id": packet["task_id"], "packet_sha256": packet["packet_sha256"],
                "source_revision": packet["source_revision"], "artifact_hashes": packet["artifact_hashes"],
                "reviewer_id": observed_agent_id, "review_run_id": observed_run_id}
    if not isinstance(result, dict) or any(result.get(key) != value for key, value in expected.items()):
        raise IntegrationError("review does not match this task/run/artifact set")
    verdict = result.get("verdict")
    if verdict not in ("PASS", "FAIL", "NEEDS-REVIEW") or not isinstance(result.get("findings"), list):
        raise IntegrationError("structured verdict/findings required")
    checks = result.get("checks")
    if not isinstance(checks, list) or any(not isinstance(c, dict) for c in checks):
        raise IntegrationError("structured check evidence required")
    names = [c.get("check") for c in checks]
    if any(not isinstance(n, str) for n in names) or len(set(names)) != len(names):
        raise IntegrationError("check identity is missing or ambiguous")
    if verdict == "PASS":
        by_name = {c["check"]: c for c in checks}
        if any(name not in by_name or by_name[name].get("status") != "PASS" or not _sha(by_name[name].get("evidence_sha256")) for name in packet["required_checks"]):
            raise IntegrationError("required passing check evidence is absent")
        if not isinstance(observed_evidence, dict):
            raise IntegrationError("independently observed evidence is required")
        for name in packet["required_checks"]:
            actual = observed_evidence.get(name)
            if (not isinstance(actual, ObservedCheck) or actual.passed is not True
                    or not isinstance(actual.evidence, bytes) or not actual.evidence
                    or actual.task_id != packet["task_id"] or actual.reviewer_id != observed_agent_id
                    or actual.run_id != observed_run_id or actual.source_revision != packet["source_revision"]
                    or actual.artifact_hashes != packet["artifact_hashes"]
                    or hashlib.sha256(actual.evidence).hexdigest() != by_name[name]["evidence_sha256"]):
                raise IntegrationError("check evidence does not match trusted observed bytes/outcome/source/run")
        if any(not isinstance(f, dict) or f.get("severity") not in ("info", "low") for f in result["findings"]):
            raise IntegrationError("PASS conflicts with unresolved findings")
    return verdict == "PASS"


TERMINAL_RUNS = frozenset(("completed", "succeeded", "failed", "cancelled"))
TERMINAL_ISSUES = frozenset(("done", "cancelled", "canceled"))


def housekeeping_sweep(inventory, observations, authorized, *, workspace_id, project_id, event_id):
    """Build an offline report from trusted caller-supplied observations.

    authorized maps issue IDs to exact revisions. observations maps IDs to
    records containing revision, runs_complete, runs, and optional acceptance or
    supersession evidence. Acceptance is a trusted collector assertion with
    independent actor/run IDs and matching nonempty effect hashes. Supersession
    requires an explicit false unique_unresolved_obligation. This helper does
    not establish the trust of caller inputs or execute recommendations.
    """
    _uuid(workspace_id)
    _uuid(project_id)
    if not isinstance(event_id, str) or not event_id.strip():
        raise IntegrationError("stable event ID required")
    if (not isinstance(inventory, dict) or inventory.get("complete") is not True
            or inventory.get("workspace_id") != workspace_id or not isinstance(inventory.get("issues"), list)
            or type(inventory.get("total")) is not int or inventory["total"] != len(inventory["issues"])):
        raise IntegrationError("complete workspace inventory required")
    if not isinstance(observations, dict) or not isinstance(authorized, dict):
        raise IntegrationError("observation and authorization maps required")
    for ident, revision in authorized.items():
        _uuid(ident)
        _revision(revision)
    for ident, obs in observations.items():
        _uuid(ident)
        if not isinstance(obs, dict):
            raise IntegrationError("invalid observation")
    ids, report = set(), []
    for issue in inventory["issues"]:
        _issue(issue, workspace_id)
        ident = issue["id"]
        if ident in ids:
            raise IntegrationError("duplicate inventory issue")
        ids.add(ident)
        if issue["status"].lower() in TERMINAL_ISSUES:
            continue
        entry = {"id": ident, "workspace_id": workspace_id, "project_id": issue.get("project_id"),
                 "revision": issue["revision"], "status": issue["status"], "recommendation": None}
        obs = observations.get(ident)
        if issue.get("project_id") != project_id:
            reason = "outside authorized project; handoff to responsible owner"
        elif ident not in authorized:
            reason = "outside authorized issue set; handoff to responsible owner"
        elif not _same_revision(authorized[ident], issue["revision"]):
            reason = "stale authorized revision; refresh and hand off"
        elif not isinstance(obs, dict) or not _same_revision(obs.get("revision"), issue["revision"]):
            reason = "missing or stale observation; hand off"
        elif obs.get("runs_complete") is not True or not isinstance(obs.get("runs"), list):
            reason = "run inventory incomplete; hand off"
        elif any(not isinstance(run, dict) or not isinstance(run.get("status"), str)
                 or run["status"] not in TERMINAL_RUNS for run in obs["runs"]):
            reason = "run outcome uncertain or nonterminal; hand off"
        elif issue["status"].lower() == "blocked":
            reason = "blocked work retained; hand off blocker"
        elif issue["status"].lower() not in ("open", "todo", "in_progress", "in_review"):
            reason = "issue status uncertain; hand off"
        else:
            acceptance = obs.get("acceptance")
            supersession = obs.get("supersession")
            if isinstance(acceptance, dict):
                hashes = acceptance.get("effect_hashes")
                actors = (acceptance.get("implementer_id"), acceptance.get("reviewer_id"))
                runs = (acceptance.get("implementer_run_id"), acceptance.get("review_run_id"))
                run_ids = {run.get("id") for run in obs["runs"] if isinstance(run.get("id"), str)}
                valid = (acceptance.get("trusted") is True and acceptance.get("accepted") is True
                         and _same_revision(acceptance.get("revision"), issue["revision"])
                         and all(isinstance(x, str) and x.strip() for x in actors + runs)
                         and actors[0] != actors[1] and runs[0] != runs[1]
                         and all(x in run_ids for x in runs)
                         and isinstance(hashes, dict) and bool(hashes)
                         and all(isinstance(k, str) and k and _sha(v) for k, v in hashes.items())
                         and acceptance.get("observed_effect_hashes") == hashes)
                if valid:
                    entry["recommendation"] = "done"
                    reason = "accepted exact revision with independent proof and terminal runs"
                else:
                    reason = "acceptance proof incomplete or mismatched; hand off"
            elif (isinstance(supersession, dict) and supersession.get("trusted") is True
                  and _same_revision(supersession.get("revision"), issue["revision"])
                  and supersession.get("is_test") is True and supersession.get("superseded") is True
                  and supersession.get("unique_unresolved_obligation") is False):
                entry["recommendation"] = "cancelled"
                reason = "superseded test with no unique unresolved obligation and terminal runs"
            else:
                reason = "unaccepted work retained; hand off"
        entry["reason"] = reason
        report.append(entry)
    report.sort(key=lambda item: item["id"])
    try:
        input_hash = checksum({"inventory": inventory, "observations": observations, "authorized": authorized,
                               "workspace_id": workspace_id, "project_id": project_id, "event_id": event_id})
        body = {"event_id": event_id, "input_sha256": input_hash, "workspace_id": workspace_id,
                "project_id": project_id, "issues": report, "read_only": True, "complete": True}
        return {**body, "receipt_sha256": checksum(body)}
    except (TypeError, ValueError):
        raise IntegrationError("inputs must be JSON serializable") from None


def housekeeping_checkpoint(runtime, *, now, event_id, receipt):
    """Return an updated copy of the existing runtime dict and due flags.

    Caller supplies trusted epoch seconds and persists the returned dict. A
    receipt is recorded only for a completed sweep; reconciliation timing is
    advanced alongside that sweep when due. No scheduler or provider is used.
    """
    if not isinstance(runtime, dict) or type(now) not in (int, float) or not 0 <= now < float("inf"):
        raise IntegrationError("runtime and trusted timestamp required")
    if not isinstance(event_id, str) or not event_id.strip() or not isinstance(receipt, dict):
        raise IntegrationError("event and receipt required")
    body = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    try:
        valid_receipt = (receipt.get("event_id") == event_id and _sha(receipt.get("input_sha256"))
                         and receipt.get("complete") is True and receipt.get("read_only") is True
                         and isinstance(receipt.get("issues"), list)
                         and receipt.get("receipt_sha256") == checksum(body))
        _uuid(receipt.get("workspace_id"))
        _uuid(receipt.get("project_id"))
    except (TypeError, ValueError):
        raise IntegrationError("invalid receipt") from None
    if not valid_receipt:
        raise IntegrationError("invalid receipt")
    state = runtime.get("housekeeping", {})
    if not isinstance(state, dict) or not isinstance(state.get("events", {}), dict):
        raise IntegrationError("invalid housekeeping checkpoint")
    events = dict(state.get("events", {}))
    for key, value in events.items():
        if not isinstance(key, str) or not _sha(value):
            raise IntegrationError("invalid checkpoint event")
    previous = events.get(event_id)
    if previous is not None:
        if previous != receipt["receipt_sha256"]:
            raise IntegrationError("conflicting event ID reuse")
        return dict(runtime), {"hourly_due": False, "daily_due": False, "duplicate": True}
    for key in ("last_hourly", "last_daily"):
        value = state.get(key)
        if value is not None and (type(value) not in (int, float) or not 0 <= value <= now):
            raise IntegrationError("invalid checkpoint timestamp")
    hourly = state.get("last_hourly") is None or now - state["last_hourly"] >= 3600
    daily = state.get("last_daily") is None or now - state["last_daily"] >= 86400
    updated = dict(state)
    events[event_id] = receipt["receipt_sha256"]
    updated["events"] = events
    if hourly:
        updated["last_hourly"] = now
    if daily:
        updated["last_daily"] = now
    result = dict(runtime)
    result["housekeeping"] = updated
    return result, {"hourly_due": hourly, "daily_due": daily, "duplicate": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    value = ReadOnlyClient(args.executable, args.workspace, profile=args.profile).snapshot(args.project)
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    if args.save:
        with args.save.open("x", encoding="utf-8") as stream:
            stream.write(text)
        print(str(args.save))
    else:
        print(text)


if __name__ == "__main__":
    main()
