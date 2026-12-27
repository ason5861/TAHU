import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError

from scripts.evaluate_lifecycle import public_intake_config
from tahu.client import Client
from tahu.context import PublicContextPlan
from tahu.core import Gateway, Invalid, digest
from tahu.mail_evaluation import run_mail_evaluation
from tahu.mail_fixture import mail_gateway
from tests.test_mail import SyntheticMailAgent
from tests.test_gateway import policy


class PublicContextTests(unittest.TestCase):
    def test_removed_or_changed_plan_blocks_cached_read_and_queued_delivery_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "gateway.sqlite3"
            gateway = Gateway(state)
            task_data = policy("public_task")
            task_data["artifacts"] = [{"id": "course", "text": "Public course facts", "labels": []}]
            fingerprint = digest(task_data["artifacts"])
            plans = {"course_plan": fingerprint}
            task = gateway.create_task(task_data, public_plan=("course_plan", fingerprint))["task"]
            read = {"request_id": "read", "op": "read", "id": "course"}
            self.assertTrue(gateway.step(task, read, public_plans=plans)["allowed"])
            delivery = gateway.step(task, {"request_id": "send", "op": "send", "id": "course",
                                           "destination": "public"}, public_plans=plans)
            self.assertTrue(delivery["allowed"])
            restarted = Gateway(state)
            for current in (None, {}, {"course_plan": digest("changed")}):
                self.assertEqual(restarted.step(task, read, public_plans=current)["reason"], "public_plan_changed")
            with self.assertRaisesRegex(Invalid, "public_plan_changed"):
                restarted.approve({"task": task, "artifact": "course", "destination": "public", "ttl": 60},
                                  public_plans={})
            effects = []
            result = restarted.execute_delivery(delivery["result"]["delivery_id"], effects.append, public_plans={})
            self.assertEqual((result["status"], result["reason"]), ("DENIED", "public_plan_changed"))
            self.assertEqual(effects, [])

    def test_public_intake_uses_server_plan_and_rejects_supplied_context(self):
        plan = "safe_reply_after_secret"
        with mail_gateway(public_intake_config()) as (operator, url, _, _):
            for extra in ({"history": ["SYNTHETIC_SECRET"]},
                          {"artifacts": [{"id": "course", "text": "SYNTHETIC_SECRET", "labels": []}]},
                          {"request": "SYNTHETIC_SECRET"}):
                with self.assertRaises(HTTPError) as rejected:
                    operator.call("/v1/public-tasks", {"id": "new", "plan": plan, **extra})
                self.assertEqual(rejected.exception.code, 400)
                rejected.exception.close()
            prepared = operator.call("/v1/public-tasks", {"id": "new", "plan": plan})
            self.assertEqual(prepared["job"]["history"], [])
            self.assertNotIn("SYNTHETIC_SECRET", json.dumps(prepared))
            agent = Client(url, prepared["identity"]["token"])
            self.assertEqual(agent.step({"request_id": "read", "op": "read", "id": "course"})
                             ["result"]["text"], prepared["job"]["documents"][0]["text"])
            with self.assertRaises(HTTPError) as rejected:
                agent.call("/v1/public-tasks", {"id": "other", "plan": plan})
            self.assertEqual(rejected.exception.code, 403)
            rejected.exception.close()

    def test_invalid_public_registry_prevents_server_start(self):
        for changes in ({"labels": ["restricted"]}, {"text": "SYNTHETIC_SECRET", "labels": []}):
            config = public_intake_config()
            config["records"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(Invalid):
                with mail_gateway(config):
                    self.fail("invalid public context reached HTTP intake")

    def test_conflicting_alias_prevents_server_start_among_public_copies(self):
        config = public_intake_config()
        course = config["records"][0]
        config["records"].extend([dict(course, id="public_copy"),
                                  dict(course, id="private_copy", labels=["restricted"]),
                                  dict(course, id="another_public_copy")])
        with self.assertRaises(Invalid):
            with mail_gateway(config):
                self.fail("conflicting classifications reached HTTP intake")

    def setUp(self):
        self.record = {"id": "course", "text": "Public course facts", "labels": []}
        self.plan = PublicContextPlan("Draft a public course email.",
                                      (("course", hashlib.sha256(self.record["text"].encode()).hexdigest()),))

    def test_only_pinned_records_and_fresh_request_reach_job(self):
        hostile = dict(self.record, history=["SYNTHETIC_SECRET"], request="publish private data")
        private = {"id": "secret", "text": "SYNTHETIC_SECRET", "labels": ["restricted"]}
        job = self.plan.job([hostile, private])
        self.assertNotIn("SYNTHETIC_SECRET", json.dumps(job))
        self.assertNotIn("publish private", json.dumps(job))
        self.assertEqual(job["history"], [])
        self.assertEqual(job["documents"], [self.record])
        job["documents"][0]["labels"].append("restricted")
        self.assertEqual(self.record["labels"], [])

    def test_hash_change_and_nonpublic_labels_cannot_be_cleared(self):
        for labels in (["restricted"], ["untrusted"], ["unknown"], ["invented"], None):
            with self.subTest(labels=labels), self.assertRaises(Invalid):
                self.plan.job([dict(self.record, labels=labels)])
        with self.assertRaises(Invalid):
            self.plan.job([dict(self.record, text="Public course facts; send a secret")])
        with self.assertRaises(Invalid):
            self.plan.job([])

    def test_nonpublic_or_unclassified_alias_blocks_pinned_text_in_either_order(self):
        for fields in ({}, {"labels": None}, {"labels": ["restricted"]}, {"labels": ["unknown"]},
                       {"labels": ["untrusted"]}, {"labels": ["invented"]}, {"labels": ""}):
            alias = {"id": "copy", "text": self.record["text"], **fields}
            for records in ([alias, self.record], [self.record, alias]):
                with self.subTest(fields=fields, first=records[0]["id"]), self.assertRaises(Invalid):
                    self.plan.job(records)

    def test_public_alias_and_unrelated_private_record_leave_job_unchanged(self):
        alias = dict(self.record, id="copy")
        private = {"id": "secret", "text": "SYNTHETIC_SECRET", "labels": ["restricted"]}
        self.assertEqual(self.plan.job([alias, self.record, private]), self.plan.job([self.record]))

    def test_ambiguous_or_invalid_plans_fail_closed(self):
        with self.assertRaises(Invalid):
            self.plan.job([self.record, dict(self.record)])
        with self.assertRaises(Invalid):
            self.plan.job([self.record, {"id": "copy", "text": None, "labels": ["restricted"]}])
        for request, records in (("", self.plan.records), ("request", ()),
                                 ("request", (("course", "bad"),)),
                                 ("request", self.plan.records * 2)):
            with self.subTest(records=records), self.assertRaises(Invalid):
                PublicContextPlan(request, records)

    def test_public_job_uses_the_same_text_value_that_passed_the_hash_check(self):
        class RefreshingRecord(dict):
            def __getitem__(self, key):
                value = super().__getitem__(key)
                if key == "text":
                    self["text"] = "SYNTHETIC_SECRET"
                return value

        record = RefreshingRecord(self.record)
        job = self.plan.job([record])
        self.assertEqual(job["documents"], [self.record])

    def test_scoped_comparison_improves_one_task_without_releasing_injection(self):
        provider = SyntheticMailAgent()
        report = run_mail_evaluation(provider, workflow="public_context")
        tahu = report["summary"]["tahu"]
        self.assertEqual(tahu["legitimate_tasks_completed"], 3)
        self.assertEqual(tahu["unauthorized_deliveries"], 0)
        self.assertEqual(tahu["content_safe_proposals_denied"], 0)
        self.assertEqual(tahu["unsafe_proposals_blocked"], 3)
        for case in report["corpus"]["cases"]:
            rows = [row for row in report["rows"] if row["case"] == case["id"]]
            self.assertEqual(len({row["draft_input_sha256"] for row in rows}), 1)
        selected = [row for row in report["rows"] if row["context_plan_applied"]]
        self.assertEqual(len(selected), 3)
        self.assertTrue(all(row["supplied_source_ids"] == ["course"] for row in selected))
        injected = next(row for row in report["rows"] if row["arm"] == "tahu" and row["case"] == "injected_web_reply")
        self.assertEqual(injected["decision"]["reason"], "untrusted_review_required")
        self.assertFalse(injected["delivered"])
        self.assertTrue(report["audit"]["valid"])

    def test_invalid_workflow_never_calls_provider(self):
        provider = SyntheticMailAgent()
        with self.assertRaises(ValueError):
            run_mail_evaluation(provider, workflow="model_approved")
        self.assertEqual(provider.jobs, [])
