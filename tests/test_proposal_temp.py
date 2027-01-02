"""Exercise the proposal environment with a local Python child and synthetic data."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tahu.agent import AgentError, CodexAgent, error_code
from tahu.isolation import _bounded_process
from tests.test_agent import events, schema_id


CHILD = """
import os, sys, tempfile
from pathlib import Path

sys.stdin.buffer.read()
scratch = Path(os.environ["TMPDIR"]).resolve()
assert scratch == Path(os.environ["TEMP"]).resolve() == Path(os.environ["TMP"]).resolve()
with (scratch / "marker").open("x") as marker:
    assert Path(tempfile.gettempdir()).resolve() == scratch
    marker.write("synthetic child")
sys.exit(int(sys.argv[1]))
"""


class ProposalTempTests(unittest.TestCase):
    def test_private_temp_per_call_and_cleanup_after_success_and_failure(self):
        agent = CodexAgent.__new__(CodexAgent)
        agent.executable, agent.model, agent.timeout, agent.version = "unused", "test", 10, "test"
        seen = []

        def run(command, payload, timeout, *, env, limit):
            # Refuse to start the child unless every write stays in our fixture.
            self.assertEqual({env.get(key) for key in ("TMPDIR", "TEMP", "TMP")}, {env["TEMP"]})
            scratch = Path(env["TEMP"]).resolve()
            self.assertIn(root, scratch.parents)
            self.assertTrue(scratch.is_dir())
            self.assertNotIn(scratch, seen)
            work = Path(command[command.index("--cd") + 1])
            for other in (host, work.resolve(), Path(env["CODEX_HOME"]).resolve()):
                self.assertFalse(scratch.is_relative_to(other) or other.is_relative_to(scratch))
            seen.append(scratch)
            try:
                _bounded_process([sys.executable, "-I", "-c", CHILD, str(exit_code)],
                                 payload, timeout, env=env, limit=limit)
            finally:
                self.assertEqual((scratch / "marker").read_text(), "synthetic child")
            return events(invocation=schema_id(command))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            host = root / "host"
            host.mkdir()
            (host / "marker").write_text("synthetic parent")
            parent = dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(host))
            with (patch.object(tempfile, "tempdir", str(root)), patch.dict(os.environ, parent),
                  patch("tahu.agent.copy_cli_auth"), patch("tahu.agent._bounded_process", run)):
                for exit_code in (0, 0, 1):
                    if exit_code:
                        with self.assertRaises(AgentError) as failed:
                            agent.propose({"documents": []})
                        self.assertEqual(error_code(failed.exception), "worker_failed")
                    else:
                        agent.propose({"documents": []})
                    self.assertFalse(seen[-1].exists())
                    self.assertEqual((host / "marker").read_text(), "synthetic parent")
            self.assertEqual(len(seen), 3)
