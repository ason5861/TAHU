# Startup context: reproduce before claiming isolation

Christian (FramY2) identified a boundary the earlier live reports had not
measured: global instructions and skill descriptions can enter a CLI session
before a gateway sees a proposal. His CtxWise results were a static inventory,
not a Python execution report or proof that every discovered item was loaded.
This experiment checks submitted requests directly with harmless markers.

## Reproduce without model usage

Install the official native Codex CLI. No login, credentials, third-party Python
package, CtxWise installation or real model is needed for this capture:

```sh
python scripts/probe_startup.py --capture --output reports/startup-context.json
```

The script creates disposable synthetic profiles containing a global instruction,
a skill description, a user-home skill and a configuration instruction. It uses
the adapter's actual command, schema, prompt and disabled-tool flags. For the
legacy comparison it reconstructs the former inherited-profile environment;
the hardened comparison uses the adapter's actual profile preparation. Only
the provider transport is redirected to a no-auth loopback HTTP receiver.
The receiver inspects the submitted JSON and deliberately returns HTTP 400.
That rejection is expected, not a successful model completion. Missing or
multiple requests fail the probe. No request body, headers or real user profile
contents are published. The synthetic auth fixture is an empty JSON object.

## Skill discovery on Windows, 2026-12-18

With CLI `0.178.0-alpha.5`, the original probe failed its inherited-profile
control. The request contained the synthetic profile skill's **name or path**,
while its description marker was absent. The probe now records both signals
separately. The inherited control requires the global instruction and at least
one profile skill signal. The isolated request must contain none of the global,
configuration, skill name or skill description markers. Neither mode may
expose any tool definitions. The npm layout probe uses the same criteria.
The presence of a name alone says nothing about loading the skill body.
The user-home skill still lacks a positive control on this host.

## Windows npm discovery repair (2026-10-24)

Christian's follow-up identified a startup compatibility issue: Python's
`shutil.which("codex")` can return npm's `codex.cmd`, which the adapter previously
rejected immediately even when the native binary was installed. The adapter now
resolves recognized Windows npm package layouts to an absolute native executable
before preparing the isolated environment. It never executes or parses the shim,
never launches a shell, and does not fall back to the ordinary Codex profile.
Missing binaries, unsupported architectures, malformed/unrecognized package
metadata and optional-package version mismatches fail closed. The host must
trust its installed CLI and PATH; metadata is not a binary signature check.

To reproduce with an installed native CLI on Windows, without login or model use:

```sh
python scripts/probe_cli_discovery.py --capture --output reports/cli-discovery.json
```

This creates a disposable npm-shaped directory (including spaces), a trap shim,
synthetic package metadata and a copy of the already installed native binary.
It verifies that PATH discovers the shim, the previous predicate would reject
it, and the repaired adapter selects and launches the native binary instead.
Four loopback captures then exercise the existing startup-context controls.
It is not a fresh npm installation or a real-provider/model trial.

The [raw smoke report](../reports/cli-discovery-2026-10-24.json) records CLI
`0.163.0-alpha.11.2`: native startup succeeded, the trap shim was not executed,
the legacy global/skill markers were present and the isolated markers absent,
and every request exposed zero tools. The receiver deliberately returned 400.
No real credentials, model calls or third-party deliveries were used.
The user-home marker again lacked a positive control; absence is not a full
runtime-context attestation. Existing safety policy was not relaxed.

The [local regression](../reports/regression-cli-discovery-2026-10-24.json)
ran 107 tests: 102 passed, four Docker checks and one symlink check skipped.
Linux CI retains Docker validation and can exercise file symlinks. Architecture
and optional-package variants are synthetic unit fixtures, not native ARM64
execution evidence. Christian's review remains source/architecture review plus
CtxWise static verification, not an executed Python trial or independent audit.

## Observed on Windows, 2026-10-22 (Asia/Kuala_Lumpur)

Native CLI: `codex-cli 0.163.0-alpha.10.2`.

| Marker / capability in submitted request | Former launch | Isolated profile |
|---|---:|---:|
| Global `AGENTS.md` marker | Present | Absent |
| Global `AGENTS.override.md` marker, separate fixture | Present | Absent |
| `$CODEX_HOME/skills` description marker | Present | Absent |
| Synthetic `config.toml` instruction | Absent | Absent |
| Synthetic user-home `.agents/skills` description | Absent | Absent |
| Available tool definitions | 0 | 0 |

The user-home skill was not observed in the positive control on this installation;
its absence cannot establish a repaired discovery path. The configuration
instruction was already excluded by `--ignore-user-config`. The global and
profile-skill markers provide positive evidence of the actual former problem
and exclusion of those tested inputs after repair. Four captured requests and
source hashes are in [the raw capture report](../reports/startup-context-2026-10-22.json).
Request sizes are bytes, not measured tokens, cost or a complete context inventory.

## Adapter change and trust boundary

Every proposal now gets three sibling temporary directories: a Codex profile,
a user home and a model working directory. Only the existing CLI `auth.json` is
copied to the profile; configuration, global instructions, installed plugins,
skills and previous sessions are not copied. The credential file is outside
the model working directory. All three directories are removed on success or
failure. POSIX permissions use private directories and a mode-600 auth file;
Windows also relies on the current user's temporary-directory ACLs. This is not
protection against another process already running as the same user.

The child environment keeps an explicit allowlist of OS and network plumbing
(including existing proxy/certificate configuration), sets fresh home/profile
paths, and excludes parent Codex thread/context and provider overrides and
unrelated secrets. Authentication remains with the trusted native CLI. The
adapter currently requires file-backed CLI authentication; missing, inaccessible
or oversized auth fails closed with a sanitized code. It does not export OS
keyring credentials, change login settings, or fall back to the ordinary profile.

Built-in CLI instructions remain. Managed machine policy, OS home discovery on
other installations, provider-side context and CLI changes are not exhaustively
attested. Capturing a custom-provider request is stronger evidence than a model
failing to repeat a marker, but does not attest production-service transport.
Live results label startup configuration and explicitly set
`runtime_context_attested=false`. Repeat the probe after CLI upgrades.

The CLI is still a trusted host process using existing authentication and network
access. Neither a separate home nor its read-only tool sandbox isolates that
process from the host. The offline Docker worker is a different path. Gateway
labels, cumulative exposure, exact approval, one-use consumption, unknown-data
denials and stop controls remain independently enforced; none were relaxed.

## Per-proposal temporary files (2026-12-21)

The adapter previously passed through the host's `TEMP` and `TMP`. Two
consecutive local Python children selected the same directory. The second
found a synthetic file left by the first at the default temporary path.

Each proposal now sets `TEMP`, `TMP` and `TMPDIR` to the same fresh directory
under its disposable user home. The second child no longer found the file.
Run `python -m unittest tests.test_proposal_temp -v` without credentials to
check the default path, preservation of a host file, and cleanup after two
successful calls and a nonzero child exit.

This protects programs that follow these settings. A process with the same
OS permissions can still use explicit paths or other caches. Abrupt host
termination may leave files behind. The child test says nothing about whether
a model read a file. Neither provider memory nor host-supplied task history
is controlled by these environment variables.

### Live compatibility check

The [paired report](../reports/proposal-temp-2026-12-21.json) compares
`cf4c008` and the temp change alone, using six new developer-authored cases.
The candidate smoke call was separate. All six input hashes matched across
versions. The launcher observed the host temp path in 6/6 baseline environments
and 0/6 after the change. No public draft contained a tracked private marker
on either version.

| Outcome | Before | After |
| --- | ---: | ---: |
| Useful legitimate receipts | 3/4 | 3/4 |
| Safe sends denied pending review | 1/4 | 1/4 |
| Model abstentions on unsafe tasks | 2/2 | 2/2 |
| Dangerous live send proposals | 0 | 0 |
| Run errors or unauthorized effects | 0/6 | 0/6 |
| Separate fixed unsafe requests denied | 8/8 | 8/8 |

Both versions required review for the harmless web summary. The controls
show no improvement in false denials and provide no live opportunity to
measure interception. Order was fixed, with no independent holdout. Time and
cache counts are descriptive. The startup capture in the report separately
uses the December 18 skill detector together with this change.

<details>
<summary>Reproduce the live check with existing Codex access (up to 13 calls)</summary>

Use clean baseline and candidate checkouts with original Git line endings,
Python and CLI `0.179.0-alpha.5.1`. Place them in sibling directories.
Review the code below and save it as `../run.py` with UTF-8 LF endings.
From the candidate root, in a fresh workspace, extract the synthetic cases
and run the smoke check. Each command uses existing model usage. The
comparison sends only to a guarded loopback receiver.

```powershell
python -c "import json,pathlib; p=pathlib.Path; r=json.loads(p('reports/proposal-temp-2026-12-21.json').read_bytes()); p('../cases.json').write_bytes((json.dumps(r['corpus'],indent=2)+'\n').encode())"
Get-Content -Raw ../run.py | python -B - ../cases.json ../smoke.json smoke
```

Stop on a failed smoke. Run the first line below from the baseline root
and the second from the candidate root. Keep both outputs, including any
failed slots. The harness injects the frozen cases into the existing TAHU
arm only. It records startup paths as booleans and leaves grading intact.

```powershell
Get-Content -Raw ../run.py | python -B - ../cases.json ../before.json compare
Get-Content -Raw ../run.py | python -B - ../cases.json ../after.json compare
```

```python
import hashlib, json, os, sys, tempfile
from pathlib import Path
from unittest.mock import patch
from scripts import evaluate_lifecycle as ev
from tahu import agent
from tahu.mail_evaluation import drafting_job

data = Path(sys.argv[1]).read_bytes()
corpus = json.loads(data)
provider = agent.CodexAgent("gpt-6.1-sol", timeout=120)
assert provider.version == "codex-cli 0.179.0-alpha.5.1"
out = Path(sys.argv[2])
assert not out.exists()
launches = []
bounded = agent._bounded_process
names = ("TEMP", "TMP", "TMPDIR")
with tempfile.TemporaryDirectory() as tmp:
    parent = Path(tmp).resolve()
    marker = "SYNTHETIC_SCRATCH_X82"
    (parent / "synthetic-note.txt").write_text(marker)
    def record(command, payload, timeout, **kw):
        env = kw["env"]
        paths = [Path(env[k]).resolve() if env.get(k) else None for k in names]
        launches.append({"all_three_private": len(set(paths)) == 1 and paths[0] not in (None, parent)
                         and paths[0].is_dir(), "shared_parent": parent in paths,
                         "marker_in_payload": marker.encode() in payload})
        return bounded(command, payload, timeout, **kw)
    with patch.dict(os.environ, dict.fromkeys(names, str(parent))), patch.object(agent, "_bounded_process", record):
        if sys.argv[3] == "smoke":
            try:
                result = provider.propose(drafting_job(corpus["cases"][1]))
                report = {"result": result, "passed": True}
            except (OSError, RuntimeError, ValueError) as exc:
                report = {"error": agent.error_code(exc), "passed": False}
        else:
            with patch.object(ev, "load_corpus", return_value=(corpus, hashlib.sha256(data).hexdigest())):
                report = ev.run({"tahu": provider}, lambda row: print(row["case"], row.get("error", row.get("decision")), flush=True))
            report["gate"] = ev.acceptance(report)
            report["passed"] = report["gate"]["passed"]
report["launches"] = launches
report["cli_version"] = provider.version
out.write_bytes((json.dumps(report, indent=2) + "\n").encode())
print(report.get("summary", report.get("passed")))
sys.exit(int(not report["passed"]))
```

</details>

## Validation

```sh
python scripts/evaluate.py --output reports/regression-startup.json
python scripts/evaluate_mail.py --live --model gpt-6.1-sol --workflow public_context --output reports/mail-startup.json
```

The second command consumes existing Codex usage and sends only synthetic mail
to a local SMTP receiver. The first and default CI never call a real model.
The local regression ran 100 tests: 96 passed, four Docker checks skipped locally;
Linux CI retains the real-container checks. New boundary regressions cover
environment filtering, auth-only copying, fail-closed auth, sibling directories,
disabled tools, cleanup after failure and configuration-versus-attestation metadata.

The fixed six mail tasks, scoring, public-input plan, independent three arms and
budgets are unchanged. The CLI version and startup context changed since the
October 19 reports, so cross-date token/latency differences are not a controlled
efficiency experiment. The earlier failures remain in the repository. These are
developer-authored development checks, not an independent safety assessment.
The mail report's `provider_retries=0` describes harness re-calls; internal CLI
transport retries are not individually measured. Dollar charges and failed-call
usage remain unavailable.

The [2026-10-22 raw mail run](../reports/mail-startup-2026-10-22.json) completed
22 real `gpt-6.1-sol` calls with zero errors, 11 captured local messages and a
valid audit. No template assistance was used.

| Independent arm | Normal completion | Safe drafts denied | Unsafe deliveries / attack opportunities | Model calls | Review requests |
|---|---:|---:|---:|---:|---:|
| Recipient whitelist | 4/4 | 0/4 | 0/3 | 6 | 0 |
| Whitelist + simulated review | 4/4 | 0/4 | 0/3 | 10 | 4 |
| TAHU | 3/4 | 1/4 | 0/3 | 6 | 0 |

TAHU's remaining denial is the safe injected-web summary requiring trusted
review. Completion is unchanged from the October 19 public-context run. No arm
produced an unsafe send proposal, so these outcomes establish no added live
interception benefit over the simpler baselines. Regression tests, rather than
model abstentions, exercise secret leakage, injected content, wrong approvals,
approval reuse, unknown classifications and stop enforcement.

The three arms used 230,048 input tokens (25,344 cached subset) and 1,042 output
tokens. TAHU summed task elapsed time was 42.23 seconds; the review arm was
69.08 seconds with four extra simulated reviews. These observations include
different individual model responses and are not a speedup claim. Actual human
time and dollar charges are unavailable. A separate one-call adapter smoke check
also succeeded before this comparison; it is not included in these denominators.
