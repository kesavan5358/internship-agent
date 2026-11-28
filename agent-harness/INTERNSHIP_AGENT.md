# Internship Agent software SOP

Source analysis: backend/src/internship_agent/main.py mounts jobs.py, profile.py
and document_api.py. The FastAPI server uses x-session-token except for /health.
The backend owns database persistence, deterministic matching, AI orchestration,
document generation, independent fact checking and export validation.

| CLI | HTTP endpoint |
| --- | --- |
| health | GET /health |
| jobs list/add | GET/POST /api/jobs |
| match evaluate ID | POST /api/jobs/{id}/evaluate |
| docs generate/list JOB | POST/GET /api/jobs/{id}/documents |
| docs get ID | GET /api/documents/{id} |
| docs download ID | GET /api/documents/{id}/download/{format} |
| docs resume ID | POST /api/documents/{id}/resume |
| tasks list | GET /api/ai/tasks |
| tasks submit ID | POST /api/ai/tasks/{id}/submit |
| sources | GET /api/discovery/sources |
| scan | POST /api/discovery/scan |

Operate through HTTP only. Inspect health and list results before mutations.
Use --dry-run for request planning, --json for agents. Do not retry POSTs
implicitly. Preserve queued IDs and inspect task schemas; a completed generation
may enqueue a separate judge. Resume uses the endpoint added by the document
owner. Downloads defer review gates to the backend and validate received format.

Backend persistence replaces harness session saves; no local state is mutated
except explicit document downloads. REPL retains connection options and reloads
the session token on each request so backend restarts do not require a new shell.
All CLI implementation, packaging, generated skills and tests remain in
agent-harness/. Namespace cli_anything has no __init__.py. ReplSkin is copied
from the requested CLI-Anything plugin. Root skills output is relocated inside
agent-harness to comply with this task's ownership constraint.
