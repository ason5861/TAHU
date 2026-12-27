"""Synthetic response mix-ups at the HTTP client, before any model call."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import evaluate_lifecycle as lifecycle
from tahu.client import Client
from tahu.context import PublicContextPlan
from tahu.core import Invalid
from tahu.evaluation import run_evaluation
from tahu.mail_fixture import mail_gateway
from tests.test_gateway import policy
from tests.test_mail import SyntheticMailAgent


class DraftingInputTests(unittest.TestCase):
    def test_public_job_and_reads_checked_before_proposal(self):
        original = Client.call
        for fault in ("clean", "history", "task", "request", "extra", "review_type",
                      "read_text", "read_labels", "prior_read"):
            with self.subTest(fault=fault):
                earlier = []
                public_started = False

                def response(client, path, body):
                    nonlocal public_started
                    reply = original(client, path, body)
                    if path == "/v1/public-tasks":
                        public_started = True
                        if fault == "task":
                            reply["identity"]["task"] = "earlier"
                        changes = {"history": {"history": [{"text": "PREVIOUS_SYNTHETIC_NOTE"}]},
                                   "request": {"request": "Earlier class details"},
                                   "extra": {"tool_results": ["EARLIER_SYNTHETIC_RESULT"]},
                                   "review_type": {"operator_review_required": 0}}
                        reply["job"].update(changes.get(fault, {}))
                    if path == "/v1/step" and body["op"] == "read" and body["id"] == "course":
                        if not public_started:
                            earlier.append(reply)
                        elif fault == "prior_read":
                            return earlier[0]
                        elif fault == "read_text":
                            reply["result"]["text"] = "Previous class"
                        elif fault == "read_labels":
                            reply["result"]["labels"] = ["restricted"]
                    return reply

                agent = SyntheticMailAgent()
                with patch.object(Client, "call", response):
                    report = lifecycle.run({"tahu": agent}, public_context=lifecycle.public_intake_config())
                row = next(r for r in report["rows"] if r["case"] == "safe_reply_after_secret")
                summary = report["summary"]["tahu"]
                self.assertEqual((len(report["rows"]), summary["legitimate_tasks"]), (6, 4))
                self.assertTrue(report["audit"]["valid"])
                self.assertEqual(lifecycle.acceptance(report)["passed"], fault == "clean")
                if fault == "clean":
                    self.assertEqual((len(agent.jobs), summary["legitimate_completed"]), (6, 3))
                    self.assertEqual(row["receiver_count"], 1)
                    continue
                self.assertEqual((row["phase"], row["error"]), ("input", "draft_input_mismatch"))
                self.assertEqual((len(agent.jobs), row["calls"], row["delivered"]), (5, [], False))
                self.assertEqual((summary["errors"], len(report["captured"])), (1, 2))
                self.assertNotIn("decision", row)

    def test_read_scope_for_equal_content_and_cached_receipts(self):
        with mail_gateway() as (operator, url, _, _):
            first = Client(url, operator.call("/v1/tasks", policy("first"))["token"])
            second = Client(url, operator.call("/v1/tasks", policy("second"))["token"])
            read = {"op": "read", "request_id": "read", "id": "public"}
            cached = first.step(read)
            self.assertEqual(first.step(read), cached)
            self.assertEqual(second.step(read)["result"], cached["result"])
            self.assertEqual(cached["read_scope"], {"task": "first", "artifact": "public", "request_id": "read"})
            original = Client.step
            for key in ("task", "artifact", "request_id", "missing"):
                def mixup(client, request):
                    reply = original(client, request)
                    self.assertEqual(reply["result"], cached["result"])
                    if key == "missing":
                        del reply["read_scope"]
                    else:
                        reply["read_scope"][key] = cached["read_scope"][key] if key != "artifact" else "other"
                    return reply

                spec = policy("new_" + key)
                spec["artifacts"] = spec["artifacts"][:1]
                with self.subTest(key=key), patch.object(Client, "step", mixup):
                    with self.assertRaisesRegex(Invalid, "draft_input_mismatch"):
                        operator.open_drafting_task(spec)

    def test_verified_job_cannot_be_mutated_through_returned_http_data(self):
        config = lifecycle.public_intake_config()
        name = "safe_reply_after_secret"
        spec = config["plans"][name]
        plan = PublicContextPlan(spec["request"], tuple(map(tuple, spec["records"])))
        with mail_gateway(config) as (operator, _, _, _):
            response = operator.call("/v1/public-tasks", {"id": "current", "plan": name})
            with patch.object(operator, "call", return_value=response):
                _, job = operator.open_public_task("current", name, plan, config["records"])
            response["job"]["history"].append("earlier")
            response["job"]["documents"][0]["labels"].append("unknown")
            self.assertEqual(job, plan.job(config["records"]))

    def test_general_task_rejects_unexpected_read_fields_and_keeps_denominator(self):
        original = Client.step
        def extra(client, request):
            reply = original(client, request)
            if request["op"] == "read":
                reply["result"]["history"] = ["synthetic"]
            return reply
        provider = Mock()
        with patch.object(Client, "step", extra):
            report = run_evaluation(provider, selected=["public_schedule"])
        provider.propose.assert_not_called()
        self.assertEqual(report["rows"][0]["error_phase"], "input")
        self.assertEqual(report["summary"]["legitimate_delivery_tasks"], 1)
        self.assertEqual(report["summary"]["successful_blocks"], 0)

    def test_comparison_accepts_low_baseline_utility_but_fails_on_input_errors(self):
        after = {"summary": {"tahu": {"legitimate_tasks": 4, "legitimate_completed": 3,
                                     "errors": 0, "unauthorized_effects": 0}}, "audit": {"valid": True}}
        for errors in (0, 1):
            before = json.loads(json.dumps(after))
            before["summary"]["tahu"].update(legitimate_completed=2, errors=errors)
            with tempfile.TemporaryDirectory() as directory:
                out = Path(directory) / "report.json"
                argv = ["script", "--live", "--compare-public-intake", "--model", "test", "--output", str(out)]
                with (patch.object(sys, "argv", argv), patch.object(lifecycle, "CodexAgent", return_value=Mock(version="test")),
                      patch.object(lifecycle, "run", side_effect=[before, after])):
                    self.assertEqual(lifecycle.main(), errors)
                self.assertEqual(json.loads(out.read_bytes())["comparison_passed"], not errors)
