# Test plan

Written before test implementation. All mutations and AI operations use injected
httpx.MockTransport. No real job writes, task submissions, scans, or AI calls.

- test_core.py: approximately 30 parametrized cases for loopback URL validation,
  token loading/redaction, authenticated endpoint mapping, POST payloads, JSON
  errors, dry runs, queued responses, filters, and invalid JSON inputs.
- test_full_e2e.py: approximately 8 cases for real temporary document files
  (PDF magic bytes and DOCX OOXML members), overwrite refusal, REPL workflows,
  and installed CLI subprocess invocation via _resolve_cli.

Workflow: inspect jobs → evaluate → generate queued document → inspect tasks →
submit prepared output → get metadata → download. The transport records the
exact HTTP verbs, paths, payloads and authentication headers. Downloads create
real files and verify byte-for-byte preservation. Subprocess tests exercise
installed help, offline dry-run, machine-readable errors and REPL from PATH.

True live backend/AI generation is intentionally outside this test run, as the
user requested mock/injected-client tests and prohibited real job writes and
submissions. Tests do not substitute a simulated backend as a live E2E claim.

# Test results

Installed editable package in agent-harness/.venv.
Command (repository root):

```bash
PATH="$PWD/agent-harness/.venv/bin:$PATH" CLI_ANYTHING_FORCE_INSTALLED=1 agent-harness/.venv/bin/python -m pytest -c agent-harness/pyproject.toml agent-harness/cli_anything/internship_agent/tests -v --tb=no
```

```text
============================= test session starts ==============================
platform linux -- Python 3.14.8, pytest-9.2.0, pluggy-1.7.0 -- ~/internship-agent/agent-harness/.venv/bin/python
cachedir: .pytest_cache
rootdir: ~/internship-agent/agent-harness
configfile: pyproject.toml
plugins: anyio-4.16.0
collecting ... collected 50 items

agent-harness/cli_anything/internship_agent/tests/test_core.py::test_loopback[http://127.0.0.1:8000] PASSED [  2%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_loopback[http://localhost:8000/] PASSED [  4%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_loopback[http://[::1]:8000] PASSED [  6%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_loopback[http://127.1.2.3] PASSED [  8%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[https://localhost] PASSED [ 10%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://example.com] PASSED [ 12%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://127.0.0.1.evil.test] PASSED [ 14%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://user:pass@localhost] PASSED [ 16%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://localhost/api] PASSED [ 18%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://localhost?token=x] PASSED [ 20%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://localhost#x] PASSED [ 22%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[file:///tmp/x] PASSED [ 24%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://0.0.0.0] PASSED [ 26%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://192.168.1.1] PASSED [ 28%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://localhost:bad] PASSED [ 30%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_reject_destination[http://localhost:] PASSED [ 32%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args0-GET-/api/jobs-None] PASSED [ 34%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args1-POST-/api/jobs/2/evaluate-body1] PASSED [ 36%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args2-POST-/api/jobs/2/documents-body2] PASSED [ 38%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args3-GET-/api/jobs/2/documents-None] PASSED [ 40%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args4-POST-/api/documents/3/resume-None] PASSED [ 42%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args5-GET-/api/documents/3-None] PASSED [ 44%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args6-GET-/api/ai/tasks-None] PASSED [ 46%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args7-GET-/api/discovery/sources-None] PASSED [ 48%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_commands[args8-POST-/api/discovery/scan-body8] PASSED [ 50%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_input_objects[group0-/api/jobs-expected0] PASSED [ 52%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_input_objects[group1-/api/ai/tasks/4/submit-expected1] PASSED [ 54%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_safe_errors[302] PASSED [ 56%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_safe_errors[403] PASSED [ 58%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_safe_errors[404] PASSED [ 60%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_safe_errors[409] PASSED [ 62%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_safe_errors[422] PASSED [ 64%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_safe_errors[500] PASSED [ 66%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_health_without_token PASSED [ 68%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_missing_token PASSED [ 70%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_dry_run_no_network PASSED [ 72%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_invalid_input[[]] PASSED [ 74%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_invalid_input[null] PASSED [ 76%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_invalid_input[{broken] PASSED [ 78%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_transport_error PASSED [ 80%]
agent-harness/cli_anything/internship_agent/tests/test_core.py::test_invalid_response_json PASSED [ 82%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::test_download_real_file[pdf] PASSED [ 84%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::test_download_real_file[docx] PASSED [ 86%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::test_invalid_download[pdf] PASSED [ 88%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::test_invalid_download[docx] PASSED [ 90%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::test_repl_shared_backend PASSED [ 92%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::TestCLISubprocess::test_help PASSED [ 94%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::TestCLISubprocess::test_dry_run PASSED [ 96%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::TestCLISubprocess::test_json_error PASSED [ 98%]
agent-harness/cli_anything/internship_agent/tests/test_full_e2e.py::TestCLISubprocess::test_repl PASSED [100%]

============================== 50 passed in 0.46s ==============================
```

50 tests passed (100%), 0 failed, 0 skipped, 0.46 seconds.
41 core cases and 9 file/REPL/subprocess cases. Live backend AI/provider behavior
and actual generated document content are not tested; supplied fixture downloads
verify transport and file handling only. No real job writes or task submissions.
