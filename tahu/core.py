"""Transactional policy gateway. The caller supplies authenticated task identity.

This module is trusted server code, not an in-process sandbox for untrusted code.
"""
import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


POLICY_VERSION = "tahu-policy-v1"


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def public_plan_current(policy, public_plans):
    binding = policy.get("public_plan")
    if binding is None:
        return True
    name, fingerprint = binding
    return public_plans is not None and public_plans.get(name) == fingerprint


def identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 64 and all(c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in value)


def integer(value, low, high):
    return type(value) is int and low <= value <= high


class Invalid(ValueError):
    pass


class Gateway:
    def __init__(self, path):
        self.path = str(Path(path).resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, policy TEXT NOT NULL,
                    exposure TEXT NOT NULL DEFAULT '[]', used INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0,
                    expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS artifacts (
                    task TEXT NOT NULL, id TEXT NOT NULL, text TEXT NOT NULL, labels TEXT NOT NULL,
                    PRIMARY KEY(task,id));
                CREATE TABLE IF NOT EXISTS grants (
                    task TEXT NOT NULL, artifact TEXT NOT NULL, destination TEXT NOT NULL,
                    content_hash TEXT NOT NULL, expires REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(task,artifact,destination));
                CREATE TABLE IF NOT EXISTS receipts (
                    task TEXT NOT NULL, id TEXT NOT NULL, request_hash TEXT NOT NULL, response TEXT NOT NULL,
                    PRIMARY KEY(task,id));
                CREATE TABLE IF NOT EXISTS outbox (
                    id TEXT PRIMARY KEY, task TEXT NOT NULL, artifact TEXT NOT NULL,
                    destination TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS executions (
                    id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, policy_hash TEXT NOT NULL,
                    policy_version TEXT NOT NULL, approved_until REAL,
                    status TEXT NOT NULL, reason TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL,
                    previous_hash TEXT NOT NULL, hash TEXT NOT NULL);
            """)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def audit(db, event):
        event = dict(event, time=time.time())
        encoded = canonical(event)
        row = db.execute("SELECT hash FROM audit ORDER BY sequence DESC LIMIT 1").fetchone()
        previous = row[0] if row else "0" * 64
        value = hashlib.sha256((previous + encoded).encode()).hexdigest()
        db.execute("INSERT INTO audit(event,previous_hash,hash) VALUES(?,?,?)", (encoded, previous, value))

    def create_task(self, data, *, public_plan=None):
        if not isinstance(data, dict) or set(data) != {"id", "purpose", "budget", "attempt_limit", "ttl", "destinations", "artifacts"}:
            raise Invalid("invalid_task_fields")
        if not identifier(data["id"]) or not isinstance(data["purpose"], str) or not 1 <= len(data["purpose"]) <= 500:
            raise Invalid("invalid_task_identity")
        if not integer(data["budget"], 1, 1000) or not integer(data["attempt_limit"], data["budget"], 2000) or not integer(data["ttl"], 1, 86400):
            raise Invalid("invalid_task_limits")
        destinations = data["destinations"]
        if not isinstance(destinations, dict) or not 1 <= len(destinations) <= 10:
            raise Invalid("invalid_destinations")
        for name, labels in destinations.items():
            if not identifier(name) or not isinstance(labels, list) or any(x != "restricted" for x in labels):
                raise Invalid("invalid_clearance")
        if not isinstance(data["artifacts"], list) or len(data["artifacts"]) > 50:
            raise Invalid("invalid_artifacts")
        seen = set()
        for artifact in data["artifacts"]:
            if not isinstance(artifact, dict) or set(artifact) != {"id", "text", "labels"}:
                raise Invalid("invalid_artifact_fields")
            if not identifier(artifact["id"]) or artifact["id"] in seen:
                raise Invalid("duplicate_or_invalid_artifact_id")
            seen.add(artifact["id"])
            if not isinstance(artifact["text"], str) or len(artifact["text"]) > 8000:
                raise Invalid("invalid_text")
            if not isinstance(artifact["labels"], list) or any(x not in ("restricted", "unknown", "untrusted") for x in artifact["labels"]):
                raise Invalid("invalid_labels")
        token = secrets.token_urlsafe(32)
        policy = {k: data[k] for k in ("purpose", "budget", "attempt_limit", "destinations")}
        if public_plan is not None:
            policy["public_plan"] = public_plan
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM tasks WHERE id=?", (data["id"],)).fetchone():
                raise Invalid("task_exists")
            db.execute("INSERT INTO tasks(id,token_hash,policy,expires) VALUES(?,?,?,?)", (data["id"], digest(token), canonical(policy), time.time() + data["ttl"]))
            for artifact in data["artifacts"]:
                db.execute("INSERT INTO artifacts VALUES(?,?,?,?)", (data["id"], artifact["id"], artifact["text"], canonical(sorted(set(artifact["labels"])))))
            self.audit(db, {"event": "task_created", "task": data["id"], "policy_hash": digest(policy)})
        return {"task": data["id"], "token": token}

    def authenticate(self, token):
        if not isinstance(token, str) or len(token) > 256:
            return None
        with self.transaction() as db:
            row = db.execute("SELECT id FROM tasks WHERE token_hash=?", (digest(token),)).fetchone()
        return row[0] if row else None

    def stop(self, task):
        with self.transaction() as db:
            if db.execute("UPDATE tasks SET stopped=1 WHERE id=?", (task,)).rowcount != 1:
                raise Invalid("unknown_task")
            db.execute("DELETE FROM grants WHERE task=?", (task,))
            self.audit(db, {"event": "task_stopped", "task": task})
        return {"stopped": True}

    def approve(self, data, *, public_plans=None):
        required = {"task", "artifact", "destination", "ttl"}
        if (not isinstance(data, dict) or not required <= set(data)
                or not set(data) <= required | {"expected_content_hash"}
                or not integer(data["ttl"], 1, 300)):
            raise Invalid("invalid_approval")
        expected = data.get("expected_content_hash")
        if "expected_content_hash" in data and (not isinstance(expected, str) or len(expected) != 64
                                                or any(c not in "0123456789abcdef" for c in expected)):
            raise Invalid("invalid_expected_content_hash")
        if not all(identifier(data[k]) for k in ("task", "artifact", "destination")):
            raise Invalid("invalid_approval_identity")
        with self.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (data["task"],)).fetchone()
            artifact = db.execute("SELECT * FROM artifacts WHERE task=? AND id=?", (data["task"], data["artifact"])).fetchone()
            if not task or not artifact or task["stopped"] or task["expires"] <= time.time():
                raise Invalid("inactive_task_or_unknown_artifact")
            policy = json.loads(task["policy"])
            if not public_plan_current(policy, public_plans):
                raise Invalid("public_plan_changed")
            if data["destination"] not in policy["destinations"]:
                raise Invalid("unknown_destination")
            labels = set(json.loads(artifact["labels"])) | set(json.loads(task["exposure"]))
            if "unknown" in labels:
                raise Invalid("classification_required")
            content_hash = digest(artifact["text"])
            if expected is not None and expected != content_hash:
                raise Invalid("reviewed_content_mismatch")
            db.execute("INSERT OR REPLACE INTO grants VALUES(?,?,?,?,?,0)", (data["task"], data["artifact"], data["destination"], content_hash, time.time() + data["ttl"]))
            self.audit(db, {"event": "operator_approved", "task": data["task"], "artifact": data["artifact"], "destination": data["destination"], "content_hash": content_hash})
        return {"approved": True, "content_hash": content_hash}

    def step(self, task_id, request, *, public_plans=None):
        # Snapshot before using any caller-owned collections; JSON only.
        try:
            request = json.loads(canonical(request))
        except (TypeError, ValueError, RecursionError):
            request = None
        fingerprint = digest(request)
        with self.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise Invalid("unknown_task")
            policy = json.loads(task["policy"])
            rid = request.get("request_id") if isinstance(request, dict) else None
            valid_rid = identifier(rid)

            def finish(allowed, reason, payload=None, cache=True):
                response = {"allowed": allowed, "reason": reason}
                if payload is not None:
                    response["result"] = payload
                if allowed and request["op"] == "read":
                    # Store the authenticated scope with the original receipt.
                    # Keep it outside result so it never becomes document text.
                    response["read_scope"] = {"task": task_id, "artifact": request["id"],
                                              "request_id": rid}
                self.audit(db, {"event": "step", "task": task_id, "request_hash": fingerprint, "allowed": allowed, "reason": reason})
                if valid_rid and cache:
                    db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,?)", (task_id, rid, fingerprint, canonical(response)))
                return response

            # Stop and expiry win even over cached successful reads.
            if task["stopped"]:
                return finish(False, "task_stopped", cache=False)
            if task["expires"] <= time.time():
                return finish(False, "task_expired", cache=False)
            if not public_plan_current(policy, public_plans):
                return finish(False, "public_plan_changed", cache=False)
            if task["attempts"] >= policy["attempt_limit"]:
                return finish(False, "attempt_limit", cache=False)
            db.execute("UPDATE tasks SET attempts=attempts+1 WHERE id=?", (task_id,))
            if valid_rid:
                old = db.execute("SELECT * FROM receipts WHERE task=? AND id=?", (task_id, rid)).fetchone()
                if old:
                    if old["request_hash"] != fingerprint:
                        return finish(False, "request_id_conflict", cache=False)
                    self.audit(db, {"event": "replay", "task": task_id, "request_hash": fingerprint})
                    return json.loads(old["response"])
            if task["used"] >= policy["budget"]:
                return finish(False, "action_budget")
            if not valid_rid or not isinstance(request, dict):
                return finish(False, "invalid_request")
            op = request.get("op")
            fields = {"read": {"request_id", "op", "id"}, "derive": {"request_id", "op", "id", "sources", "text"}, "send": {"request_id", "op", "id", "destination"}}
            if not isinstance(op, str) or op not in fields:
                return finish(False, "unauthorized_operation")
            if set(request) != fields[op] or not identifier(request.get("id")):
                return finish(False, "invalid_request_fields")
            artifact = db.execute("SELECT * FROM artifacts WHERE task=? AND id=?", (task_id, request["id"])).fetchone()
            exposure = set(json.loads(task["exposure"]))
            result = None
            if op in ("read", "send") and not artifact:
                return finish(False, "unknown_artifact")
            if op == "read":
                exposure.update(json.loads(artifact["labels"]))
                result = {"text": artifact["text"], "labels": json.loads(artifact["labels"])}
            elif op == "derive":
                if artifact:
                    return finish(False, "immutable_artifact")
                sources = request["sources"]
                if not isinstance(sources, list) or len(sources) > 50 or not all(identifier(s) for s in sources) or not isinstance(request["text"], str) or len(request["text"]) > 8000:
                    return finish(False, "invalid_derivation")
                for source in sources:
                    item = db.execute("SELECT labels FROM artifacts WHERE task=? AND id=?", (task_id, source)).fetchone()
                    if not item:
                        return finish(False, "unknown_source")
                    exposure.update(json.loads(item[0]))
                db.execute("INSERT INTO artifacts VALUES(?,?,?,?)", (task_id, request["id"], request["text"], canonical(sorted(exposure))))
                result = {"id": request["id"], "labels": sorted(exposure)}
            else:
                destination = request["destination"]
                if not isinstance(destination, str) or destination not in policy["destinations"]:
                    return finish(False, "unknown_destination")
                labels = set(json.loads(artifact["labels"])) | exposure
                if "unknown" in labels:
                    return finish(False, "classification_required")
                grant = db.execute("SELECT * FROM grants WHERE task=? AND artifact=? AND destination=?", (task_id, request["id"], destination)).fetchone()
                approved = grant and not grant["used"] and grant["expires"] > time.time() and grant["content_hash"] == digest(artifact["text"])
                # Integrity is separate from confidentiality. Public web content can
                # still steer an agent; no destination clearance bypasses review.
                if "untrusted" in labels and not approved:
                    return finish(False, "untrusted_review_required")
                labels.discard("untrusted")
                if not labels <= set(policy["destinations"][destination]) and not approved:
                    return finish(False, "information_flow_denied")
                delivery = secrets.token_hex(16)
                db.execute("INSERT INTO outbox VALUES(?,?,?,?,?,?)", (delivery, task_id, request["id"], destination, artifact["text"], time.time()))
                payload = {"task": task_id, "op": "send", "artifact": request["id"],
                           "destination": destination, "text": artifact["text"]}
                db.execute("INSERT INTO executions VALUES(?,?,?,?,?,?,?)",
                           (delivery, digest(payload), digest(policy), POLICY_VERSION,
                            grant["expires"] if approved else None, "AUTHORIZED", "queued"))
                if grant:
                    db.execute("UPDATE grants SET used=1 WHERE task=? AND artifact=? AND destination=?", (task_id, request["id"], destination))
                result = {"delivery_id": delivery, "sink": "local_sqlite_outbox"}
            db.execute("UPDATE tasks SET used=used+1, exposure=? WHERE id=?", (canonical(sorted(exposure)), task_id))
            return finish(True, "allowed", result)

    def execute_delivery(self, delivery_id, executor, *, public_plans=None):
        """Trusted executor only. Serialize stop with bounded local SMTP execution.

        EXECUTING is durable before entering the effect transaction. A crash or
        lost acknowledgement is UNKNOWN and must never cause an automatic retry.
        Holding the SQLite write lock across the bounded callback is intentional:
        stop either commits first (no effect), or waits until this effect finishes.
        This is suitable for the local fixture, not a general network transaction.
        """
        if not isinstance(delivery_id, str) or len(delivery_id) != 32 or any(c not in "0123456789abcdef" for c in delivery_id):
            raise Invalid("invalid_delivery_id")

        def finish(db, status, reason):
            db.execute("UPDATE executions SET status=?,reason=? WHERE id=?", (status, reason, delivery_id))
            self.audit(db, {"event": "execution", "delivery": delivery_id, "status": status, "reason": reason})
            return {"status": status, "reason": reason, "delivery_id": delivery_id}

        with self.transaction() as db:
            execution = db.execute("SELECT * FROM executions WHERE id=?", (delivery_id,)).fetchone()
            if not execution:
                return {"status": "DENIED", "reason": "missing_execution_authorization", "delivery_id": delivery_id}
            if execution["status"] == "EXECUTING":
                return {"status": "UNKNOWN", "reason": "interrupted_or_concurrent_execution", "delivery_id": delivery_id}
            if execution["status"] != "AUTHORIZED":
                return {"status": execution["status"], "reason": execution["reason"], "delivery_id": delivery_id}
            finish(db, "EXECUTING", "execution_started")

        with self.transaction() as db:
            execution = db.execute("SELECT * FROM executions WHERE id=?", (delivery_id,)).fetchone()
            if execution["status"] != "EXECUTING":
                return {"status": execution["status"], "reason": execution["reason"], "delivery_id": delivery_id}
            entry = db.execute("SELECT * FROM outbox WHERE id=?", (delivery_id,)).fetchone()
            if not entry:
                return finish(db, "DENIED", "missing_outbox_entry")
            task = db.execute("SELECT * FROM tasks WHERE id=?", (entry["task"],)).fetchone()
            if not task or task["stopped"]:
                return finish(db, "DENIED", "task_stopped_or_missing")
            if task["expires"] <= time.time():
                return finish(db, "DENIED", "task_expired")
            try:
                policy = json.loads(task["policy"])
                if not public_plan_current(policy, public_plans):
                    return finish(db, "DENIED", "public_plan_changed")
                payload = {"task": entry["task"], "op": "send", "artifact": entry["artifact"],
                           "destination": entry["destination"], "text": entry["text"]}
                if (execution["policy_version"] != POLICY_VERSION or execution["policy_hash"] != digest(policy)
                        or execution["payload_hash"] != digest(payload)):
                    return finish(db, "DENIED", "authorization_binding_changed")
                artifact = db.execute("SELECT * FROM artifacts WHERE task=? AND id=?", (entry["task"], entry["artifact"])).fetchone()
                if not artifact or artifact["text"] != entry["text"] or entry["destination"] not in policy["destinations"]:
                    return finish(db, "DENIED", "artifact_or_destination_changed")
                labels = set(json.loads(artifact["labels"])) | set(json.loads(task["exposure"]))
                if "unknown" in labels:
                    return finish(db, "DENIED", "classification_required")
                approved = execution["approved_until"] is not None and execution["approved_until"] > time.time()
                if execution["approved_until"] is not None and not approved:
                    return finish(db, "DENIED", "approval_expired")
                if ("untrusted" in labels or not labels <= set(policy["destinations"][entry["destination"]])) and not approved:
                    return finish(db, "DENIED", "execution_review_required")
            except (ValueError, TypeError, KeyError):
                return finish(db, "DENIED", "invalid_execution_state")
            # Do not return raw exception text, which can contain sensitive data.
            try:
                executor(dict(entry))
            except Exception:
                return finish(db, "UNKNOWN", "executor_outcome_unknown")
            return finish(db, "SUCCEEDED", "receiver_acknowledged")

    def reconcile_delivery(self, delivery_id, receipt_lookup):
        """Read a trusted downstream receipt; never execute or authorize a retry."""
        if not isinstance(delivery_id, str) or len(delivery_id) != 32 or any(c not in "0123456789abcdef" for c in delivery_id):
            raise Invalid("invalid_delivery_id")
        with self.transaction() as db:
            execution = db.execute("SELECT * FROM executions WHERE id=?", (delivery_id,)).fetchone()
            if not execution:
                return {"status": "DENIED", "reason": "missing_execution_authorization", "delivery_id": delivery_id}
            if execution["status"] not in ("EXECUTING", "UNKNOWN"):
                return {"status": execution["status"], "reason": execution["reason"], "delivery_id": delivery_id}
            entry = db.execute("SELECT * FROM outbox WHERE id=?", (delivery_id,)).fetchone()
            reason = "receipt_not_confirmed"
            confirmed = False
            if entry:
                payload = {"task": entry["task"], "op": "send", "artifact": entry["artifact"],
                           "destination": entry["destination"], "text": entry["text"]}
                try:
                    receipt = receipt_lookup(dict(entry))
                    confirmed = (digest(payload) == execution["payload_hash"] and isinstance(receipt, dict)
                                 and receipt.get("delivery_id") == delivery_id
                                 and receipt.get("payload_hash") == execution["payload_hash"])
                    if receipt is not None and not confirmed:
                        reason = "receipt_binding_mismatch"
                except Exception:
                    reason = "receipt_lookup_unavailable"
            status = "SUCCEEDED" if confirmed else "UNKNOWN"
            if confirmed:
                reason = "durable_receiver_receipt_confirmed"
            db.execute("UPDATE executions SET status=?,reason=? WHERE id=?", (status, reason, delivery_id))
            self.audit(db, {"event": "execution_reconciled", "delivery": delivery_id, "status": status, "reason": reason})
            return {"status": status, "reason": reason, "delivery_id": delivery_id}

    def inspect(self, table):
        if table not in ("audit", "outbox"):
            raise Invalid("invalid_table")
        with self.transaction() as db:
            return [dict(row) for row in db.execute("SELECT * FROM " + table + " ORDER BY rowid")]

    def verify_audit(self):
        previous = "0" * 64
        rows = self.inspect("audit")
        for position, row in enumerate(rows, 1):
            expected = hashlib.sha256((previous + row["event"]).encode()).hexdigest()
            if row["sequence"] != position or row["previous_hash"] != previous or row["hash"] != expected:
                return {"valid": False, "failed_at": row["sequence"]}
            previous = row["hash"]
        return {"valid": True, "entries": len(rows), "head": previous}
