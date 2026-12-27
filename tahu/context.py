"""Host-owned input minimization, not declassification or draft approval.

Configure a fresh public job BEFORE giving any materials to the model. Never
feed a previous model's memory, request, draft or tool results into this helper.
The host owns record classification, request, hash pins and context isolation.
"""
import hashlib
import re
from dataclasses import dataclass

from .core import Invalid, identifier


@dataclass(frozen=True)
class PublicContextPlan:
    request: str
    records: tuple

    def __post_init__(self):
        if (not isinstance(self.request, str) or not 0 < len(self.request) <= 8000
                or not isinstance(self.records, tuple) or not 0 < len(self.records) <= 50
                or any(not isinstance(pin, tuple) or len(pin) != 2
                       or not identifier(pin[0]) or not isinstance(pin[1], str)
                       or not re.fullmatch(r"[0-9a-f]{64}", pin[1]) for pin in self.records)
                or len({pin[0] for pin in self.records}) != len(self.records)):
            raise Invalid("invalid_public_context_plan")

    def job(self, records):
        """Copy only pinned, classified-public records into a new empty history."""
        if not isinstance(records, list):
            raise Invalid("ambiguous_public_records")
        # Classify the whole snapshot before selecting by ID. A public copy
        # cannot override a missing or more restrictive label on identical text.
        registry = {}
        nonpublic = set()
        for record in records:
            if not isinstance(record, dict):
                raise Invalid("ambiguous_public_records")
            name = record.get("id")
            text = record.get("text")
            if not identifier(name) or name in registry or type(text) is not str:
                raise Invalid("ambiguous_public_records")
            labels = record.get("labels")
            registry[name] = text
            if type(labels) is not list or labels:
                nonpublic.add(text)

        selected = []
        for name, expected_hash in self.records:
            text = registry.get(name)
            if (text is None or text in nonpublic
                    or hashlib.sha256(text.encode()).hexdigest() != expected_hash):
                raise Invalid("public_record_changed_or_not_public")
            selected.append({"id": name, "text": text, "labels": []})
        return {"request": self.request, "documents": selected, "history": [],
                "operator_review_required": False}
