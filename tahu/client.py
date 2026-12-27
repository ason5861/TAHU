"""Provider-neutral client; keep operator credentials out of the model process."""
import json
import secrets
from urllib.request import Request, urlopen

from .core import Invalid, canonical, identifier
from .server import strict_json


class Client:
    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def call(self, path, payload):
        request = Request(self.base_url + path, data=json.dumps(payload).encode(), headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with urlopen(request, timeout=10) as response:
            return strict_json(response.read())

    def step(self, request):
        return self.call("/v1/step", request)

    def _verified_reader(self, task, identity, documents):
        if (not isinstance(identity, dict) or identity.get("task") != task
                or not identifier(identity.get("token")) or not documents):
            raise Invalid("draft_input_mismatch")
        reader = Client(self.base_url, identity["token"])
        for document in documents:
            rid = "read_" + secrets.token_hex(16)
            reply = reader.step({"request_id": rid, "op": "read", "id": document["id"]})
            scope = {"task": task, "artifact": document["id"], "request_id": rid}
            expected = {"text": document["text"], "labels": sorted(set(document["labels"]))}
            if (not isinstance(reply, dict) or reply.get("allowed") is not True
                    or reply.get("reason") != "allowed" or reply.get("read_scope") != scope
                    or reply.get("result") != expected):
                raise Invalid("draft_input_mismatch")
        return reader

    def open_drafting_task(self, spec):
        """Register and read the same snapshot of operator-supplied documents."""
        snapshot = json.loads(json.dumps(spec, allow_nan=False))
        if not isinstance(snapshot, dict) or not snapshot.get("artifacts"):
            raise Invalid("draft_input_mismatch")
        identity = self.call("/v1/tasks", snapshot)
        documents = snapshot["artifacts"]
        return self._verified_reader(snapshot["id"], identity, documents), documents

    def open_public_task(self, task, name, plan, records):
        """Check the server reply against a trusted local plan before drafting."""
        expected = plan.job(records)
        reply = self.call("/v1/public-tasks", {"id": task, "plan": name})
        if not isinstance(reply, dict) or canonical(reply.get("job")) != canonical(expected):
            raise Invalid("draft_input_mismatch")
        reader = self._verified_reader(task, reply.get("identity"), expected["documents"])
        # No server response fields, identity or read metadata enter the job.
        return reader, expected
