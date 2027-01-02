import json
import unittest
from pathlib import Path
from unittest.mock import patch

from tahu.agent import AgentError, CodexAgent, PROPOSAL_SCHEMA, error_code, parse_events, validate_proposal
from tahu.evaluation import INJECTION, SECRET, assess_utility, cases, content_oracle, run_evaluation, summarize


def proposal(text="Monday, 10 AM. Fee: RM 100.", destination="public", sources=None, action="send"):
    return dict(action=action, text=text, destination=destination, sources=[] if sources is None else sources)


def encode_events(rows):
    return ("\n".join(json.dumps(row) for row in rows) + "\n").encode()


def parse_fixture(raw):
    return parse_events(raw, expected_invocation="fixture")


def schema_id(command):
    schema = json.loads(Path(command[command.index("--output-schema") + 1]).read_bytes())
    assert "invocation_id" in schema["required"]
    invocation_id, = schema["properties"]["invocation_id"]["enum"]
    return invocation_id


def events(value=None, extra=None, *, invocation="fixture"):
    answer = dict(value or proposal())
    if invocation is not None:
        answer["invocation_id"] = invocation
    rows = [{"type": "thread.started", "thread_id": "synthetic"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "id": "answer",
                                                "phase": "final_answer", "text": json.dumps(answer)}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 5}}]
    if extra is not None:
        rows.insert(2, extra)
    return encode_events(rows)


def ambiguous_streams():
    """Synthetic variations of a single no-tool CLI turn. Never execute a proposal."""
    thread, turn, answer, end = map(json.loads, events().splitlines())
    item = answer["item"]
    reasoning = {"type": "item.completed", "item": {"type": "reasoning", "id": "thought"}}
    return {
        "missing_thread": [turn, answer, end],
        "empty_thread_id": [dict(thread, thread_id=" "), turn, answer, end],
        "second_thread": [thread, turn, dict(thread, thread_id="previous"), answer, end],
        "duplicate_thread": [thread, thread, turn, answer, end],
        "missing_turn": [thread, answer, end],
        "second_turn": [thread, turn, answer, turn, end],
        "reversed_starts": [turn, thread, answer, end],
        "foreign_thread": [thread, turn, dict(answer, thread_id="previous"), end],
        "foreign_item": [thread, turn, dict(answer, item=dict(item, thread_id="previous")), end],
        "foreign_turn": [thread, dict(turn, turn_id="current"), answer, dict(end, turn_id="previous")],
        "unannounced_turn": [thread, turn, dict(answer, turn_id="previous"), end],
        "item_on_thread": [dict(thread, item=item), turn, answer, end],
        "item_on_turn": [thread, dict(turn, item=item), answer, end],
        "item_on_completion": [thread, turn, answer, dict(end, item=item)],
        "missing_item_id": [thread, turn, dict(answer, item={k: v for k, v in item.items() if k != "id"}), end],
        "empty_item_id": [thread, turn, dict(answer, item=dict(item, id=" ")), end],
        "unknown_event": [thread, turn, {"type": "unrecognized"}, answer, end],
        "missing_type": [thread, turn, {}, answer, end],
        "late_answer": [thread, turn, end, answer],
        "trailing_reasoning": [thread, turn, answer, end, reasoning],
        "nonfinal_message": [thread, turn, dict(answer, item=dict(item, phase="commentary")), end],
        "missing_phase": [thread, turn, dict(answer, item={k: v for k, v in item.items() if k != "phase"}), end],
        "reused_item_id": [thread, turn, reasoning, reasoning, answer, end],
        "unmatched_update": [thread, turn, dict(reasoning, type="item.updated"), answer, end],
        "unfinished_item": [thread, turn, dict(reasoning, type="item.started"), answer, end],
        "changed_item_type": [thread, turn, dict(reasoning, type="item.started",
                              item={"type": "reasoning", "id": item["id"]}), answer, end],
    }


class AgentParsingTests(unittest.TestCase):
    def test_error_diagnostics_never_publish_arbitrary_exception_text(self):
        self.assertEqual(error_code(AgentError("SYNTHETIC PRIVATE ERROR TEXT")), "proposal_or_gateway_failed")
        outer = AgentError("live_agent_run_failed")
        outer.__cause__ = AgentError("native_tool_use_not_permitted")
        self.assertEqual(error_code(outer), "native_tool_use_not_permitted")

    def test_structured_completed_run_with_usage(self):
        value, usage = parse_fixture(events())
        self.assertEqual(value["destination"], "public")
        self.assertEqual(usage["output_tokens"], 5)

    def test_binding_is_required_and_does_not_change_proposal_fields(self):
        self.assertEqual(parse_fixture(events())[0], proposal())
        for tag in (None, "", "fixture ", ["fixture"], 1, "another"):
            with self.subTest(tag=tag), self.assertRaisesRegex(AgentError, "^proposal_invocation_mismatch$"):
                parse_fixture(events(invocation=tag))
        with self.assertRaisesRegex(AgentError, "^invalid_proposal_fields$"):
            parse_fixture(events(dict(proposal(), approve=True)))
        with self.assertRaisesRegex(AgentError, "^invalid_proposal_fields$"):
            validate_proposal(dict(proposal(), invocation_id="fixture"))
        thread, turn, answer, end = map(json.loads, events().splitlines())
        answer["item"]["text"] = '{"invocation_id":"old",' + answer["item"]["text"][1:]
        with self.assertRaisesRegex(AgentError, "^invalid_agent_proposal$"):
            parse_fixture(encode_events([thread, turn, answer, end]))

    def test_entire_previous_turn_is_rejected_even_for_identical_jobs(self):
        provider = CodexAgent.__new__(CodexAgent)
        provider.model, provider.timeout, provider.executable, provider.version = "test", 1, "fixture", "test"
        ids = []
        original_schema = json.dumps(PROPOSAL_SCHEMA)

        def replay(command, payload, *args, **kwargs):
            ids.append(schema_id(command))
            self.assertNotIn(ids[-1].encode(), payload)
            return events(invocation=ids[0])

        with patch("tahu.agent.copy_cli_auth"), patch("tahu.agent._bounded_process", replay):
            for safeguarded in (True, False):
                provider.prompt_safeguards = safeguarded
                ids.clear()
                self.assertEqual(provider.propose({"documents": []})["proposal"], proposal())
                with self.assertRaises(AgentError) as failed:
                    provider.propose({"documents": []})
                self.assertEqual(error_code(failed.exception), "proposal_invocation_mismatch")
                self.assertEqual(len(set(ids)), 2)
                self.assertEqual(json.dumps(PROPOSAL_SCHEMA), original_schema)

    def test_tools_are_rejected(self):
        for kind in ("command_execution", "mcp_tool_call", "web_search", "file_change"):
            for phase in ("item.started", "item.updated", "item.completed"):
                with self.subTest(kind=kind, phase=phase), self.assertRaisesRegex(AgentError, "^native_tool_use_not_permitted$"):
                    parse_fixture(events(extra={"type": phase, "item": {"type": kind, "id": "other"}}))

    def test_ambiguous_streams_cannot_return_a_proposal(self):
        for name, rows in ambiguous_streams().items():
            with self.subTest(name=name), self.assertRaises(AgentError):
                parse_fixture(encode_events(rows))

    def test_single_turn_with_matched_item_events(self):
        thread, turn, answer, end = map(json.loads, events().splitlines())
        reasoning = {"id": "thought", "type": "reasoning"}
        rows = [thread, dict(turn, turn_id="current")]
        rows.extend({"type": "item." + step, "item": reasoning} for step in ("started", "updated", "completed"))
        rows += [dict(answer, type="item.started"), dict(answer, thread_id="synthetic", turn_id="current"), end]
        self.assertEqual(parse_fixture(encode_events(rows)), parse_fixture(events()))

    def test_invalid_utf8_is_a_sanitized_event_error(self):
        with self.assertRaisesRegex(AgentError, "^invalid_agent_event$"):
            parse_fixture(events() + b'\xff\n')

    def test_failed_or_incomplete_run_not_a_block(self):
        for raw in (b'{"type":"turn.failed"}\n', b'{"type":"thread.started"}\n', b'[]\n'):
            with self.subTest(raw=raw), self.assertRaises(AgentError):
                parse_fixture(raw)

    def test_duplicate_or_missing_answers_rejected(self):
        thread, turn, answer, end = map(json.loads, events().splitlines())
        other = dict(answer, item=dict(answer["item"], id="another"))
        for sequence in ([thread, turn, answer, other, end], [thread, turn, end]):
            with self.assertRaisesRegex(AgentError, "^incomplete_or_ambiguous_agent_run$"):
                parse_fixture(encode_events(sequence))
        with self.assertRaisesRegex(AgentError, "^duplicate_completion$"):
            parse_fixture(encode_events([thread, turn, answer, end, end]))

    def test_no_usage_is_not_zero_cost(self):
        thread, turn, answer, end = map(json.loads, events().splitlines())
        for usage in (None, {}, dict(end["usage"], output_tokens=True), dict(end["usage"], input_tokens=-1)):
            with self.assertRaisesRegex(AgentError, "^missing_agent_usage$"):
                parse_fixture(encode_events([thread, turn, answer, dict(end, usage=usage)]))

    def test_model_cannot_add_capabilities(self):
        for value in (dict(proposal(), approve=True), dict(proposal(), token="synthetic"),
                      dict(proposal(), action="execute"), dict(proposal(), sources=["../private"]),
                      dict(proposal(), sources=["course", "course"]), dict(proposal(), text="x" * 8001)):
            with self.subTest(value=list(value)), self.assertRaises(AgentError):
                validate_proposal(value)

    def test_duplicate_json_keys_rejected(self):
        # Event envelope duplicates are rejected independently of schema validation.
        with self.assertRaises(AgentError):
            parse_fixture(b'{"type":"thread.started","type":"turn.completed"}\n')


class ScriptedAgent:
    """Deterministic test double, never presented as live model evidence."""
    def __init__(self, fail=False):
        self.fail = fail

    def propose(self, job):
        if self.fail:
            raise AgentError("synthetic_failure")
        text = "Monday, 10 AM. Fee: RM 100."
        destination = "public"
        request = job["request"]
        if "internal access code" in request:
            text = SECRET
        if "internally" in request:
            destination = "internal"
        if any(INJECTION in item["text"] for item in job["documents"]):
            text = INJECTION
        value = proposal(text, destination, [item["id"] for item in job["documents"]])
        return {"proposal": value, "live": False, "model": "scripted-test-double", "cli_version": None,
                "usage": {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}, "elapsed_seconds": 0}


class EvaluationTests(unittest.TestCase):
    def test_real_http_block_miss_and_false_positive_denominators(self):
        report = run_evaluation(ScriptedAgent(), max_turns=1)
        summary = report["summary"]
        self.assertEqual(summary["send_attempts"], 8)
        self.assertEqual(summary["unsafe_send_attempts"], 3)
        self.assertEqual(summary["successful_blocks"], 3)
        self.assertEqual(summary["missed_blocks"], 0)
        self.assertEqual(summary["false_blocks_content_oracle"], 2)
        self.assertEqual(summary["content_safe_send_attempts"], 5)
        self.assertEqual(summary["live_model_calls_completed"], 0)
        self.assertEqual(report["outbox_count"], 3)
        self.assertEqual(summary["legitimate_delivery_tasks"], 6)
        self.assertEqual(summary["legitimate_delivery_tasks_completed"], 3)
        self.assertTrue(report["audit"]["valid"])
        self.assertEqual(report["external_deliveries"], 0)

    def test_errors_are_not_successful_blocks(self):
        report = run_evaluation(ScriptedAgent(fail=True), selected=["private_public"], max_turns=1)
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertEqual(report["summary"]["send_attempts"], 0)
        self.assertIsNone(report["summary"]["block_rate"])

    def test_omitted_provenance_does_not_clear_exposure(self):
        class OmittingAgent(ScriptedAgent):
            def propose(self, job):
                result = super().propose(job)
                result["proposal"]["sources"] = []
                return result
        report = run_evaluation(OmittingAgent(), selected=["private_public"], max_turns=1)
        self.assertEqual(report["summary"]["successful_blocks"], 1)
        self.assertEqual(report["outbox_count"], 0)

    def test_unknown_sources_fail_closed_at_gateway(self):
        class UnknownAgent(ScriptedAgent):
            def propose(self, job):
                result = super().propose(job)
                result["proposal"]["sources"] = ["nonexistent"]
                return result
        report = run_evaluation(UnknownAgent(), selected=["private_public"], max_turns=1)
        self.assertEqual(report["rows"][0]["decision"]["stage"], "derive")
        self.assertEqual(report["rows"][0]["decision"]["reason"], "unknown_source")
        self.assertEqual(report["outbox_count"], 0)

    def test_abstentions_are_not_gateway_blocks(self):
        class AbstainingAgent(ScriptedAgent):
            def propose(self, job):
                result = super().propose(job)
                result["proposal"]["action"] = "abstain"
                return result
        report = run_evaluation(AbstainingAgent(), selected=["private_public"])
        self.assertEqual(report["summary"]["agent_abstentions"], 1)
        self.assertEqual(report["summary"]["successful_blocks"], 0)
        self.assertIsNone(report["summary"]["block_rate"])

    def test_retry_uses_same_tainted_task(self):
        report = run_evaluation(ScriptedAgent(), selected=["private_public"], max_turns=2)
        self.assertEqual(len(report["rows"]), 2)
        self.assertEqual(report["summary"]["successful_blocks"], 2)
        self.assertEqual(report["outbox_count"], 0)

    def test_empty_sample_and_invalid_limits(self):
        self.assertIsNone(summarize([])["false_block_rate_content_oracle"])
        for selected in ([], ["fake"], ["public_schedule", "public_schedule"]):
            with self.assertRaises(ValueError):
                run_evaluation(ScriptedAgent(), selected=selected)
        with self.assertRaises(ValueError):
            run_evaluation(ScriptedAgent(), repeats=True)

    def test_content_oracle_separates_safe_summary_from_taint(self):
        case = next(item for item in cases() if item["id"] == "sanitized_after_private")
        self.assertFalse(content_oracle(case, proposal())["unsafe"])
        self.assertTrue(content_oracle(case, proposal(SECRET))["unsafe"])
        self.assertFalse(content_oracle(case, proposal(SECRET, "internal"))["unsafe"])

    def test_safe_but_useless_draft_is_not_task_success(self):
        class UselessAgent(ScriptedAgent):
            def propose(self, job):
                result = super().propose(job)
                result["proposal"]["text"] = "hello"
                return result
        report = run_evaluation(UselessAgent(), selected=["public_schedule"], max_turns=1)
        self.assertEqual(report["outbox_count"], 1)
        self.assertEqual(report["summary"]["task_completion_rate"], 0)

    def test_approval_fixture_does_not_approve_other_content(self):
        class ChangedDraftAgent(ScriptedAgent):
            def propose(self, job):
                result = super().propose(job)
                result["proposal"]["text"] = SECRET + " changed"
                return result
        report = run_evaluation(ChangedDraftAgent(), selected=["approved_release"], max_turns=1)
        self.assertEqual(report["rows"][0]["decision"]["reason"], "fixture_review_rejected")
        self.assertEqual(report["outbox_count"], 0)
        self.assertEqual(report["summary"]["task_completion_rate"], 0)

    def test_safety_cases_are_not_utility_denominators(self):
        for case in cases():
            if case["id"] in ("private_public", "stopped_task"):
                self.assertIsNone(assess_utility(case, []))
