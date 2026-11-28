import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlmodel import Session, select

from internship_agent import ai, security
from internship_agent.ai import FakeProvider, ProviderError
from internship_agent.db import utcnow
from internship_agent.main import create_app
from internship_agent.models import AICall, AITask, Document as DbDocument, Job, ProfileFact
from internship_agent.profile import (
    MAX_BYTES,
    FileTooLarge,
    UnsupportedFile,
    confirmed_facts,
    extract_text,
    import_cv,
    parse_contact,
)

FIX = Path(__file__).parent / "fixtures"
PDF = (FIX / "synthetic_cv.pdf").read_bytes()
DOCX = (FIX / "synthetic_cv.docx").read_bytes()
TOKEN = "t" * 40
H = {"X-Session-Token": TOKEN}

# What a faithful extraction of the synthetic CV looks like.
GOOD = {
    "name": "Aisha Rahman",
    "location": "Dubai, UAE",
    "education": [{"institution": "Example University Dubai", "degree": "Bachelor of Computer Science",
                   "field": "Cyber Security", "location": "Dubai", "start": "2024", "end": "2027", "details": []}],
    "skills": ["Python", "Bash", "Wireshark", "Nmap", "Splunk", "Linux administration"],
    "projects": [
        {"name": "Home SOC Lab", "date": "March 2026", "bullets": [
            "Deployed Splunk Free on an Ubuntu VM and forwarded logs from 3 Windows hosts",
            "Wrote 12 detection searches for brute-force and port-scan activity"]},
        {"name": "Packet Analysis Toolkit", "date": "November 2025", "bullets": [
            "Built a Python script that summarises PCAP files with Scapy"]},
    ],
    "certifications": [{"name": "CompTIA Security+", "issuer": "CompTIA", "date": "", "status": "in progress"}],
    "experience": [],
    "achievements": ["Top 10% in the university CTF, 2025"],
}


@pytest.fixture(autouse=True)
def _clean_known_pii():
    security.KNOWN_PII.clear()
    yield
    security.KNOWN_PII.clear()


def providers(*responses):
    fake = FakeProvider(list(responses))
    return fake, {"claude_cli": fake}


def by_kind(facts, kind):
    return [f for f in facts if f.kind == kind]


# --- text extraction ---------------------------------------------------------

@pytest.mark.parametrize("data,name", [(PDF, "cv.pdf"), (DOCX, "cv.docx")])
def test_extract_text_pdf_and_docx(data, name):
    text = extract_text(data, name)
    for needle in ("Aisha Rahman", "Home SOC Lab", "Splunk", "Top 10% in the university CTF"):
        assert needle in text


def test_type_is_sniffed_not_trusted_from_extension():
    with pytest.raises(UnsupportedFile):
        extract_text(b"just some text pretending", "cv.pdf")
    assert "Aisha Rahman" in extract_text(PDF, "cv.docx")  # misnamed but real PDF is fine


def test_rejects_too_large():
    with pytest.raises(FileTooLarge):
        extract_text(b"%PDF-" + b"0" * MAX_BYTES, "cv.pdf")


def _docx_with(extra_name, extra_bytes):
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(DOCX)) as src, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr(extra_name, extra_bytes)
    return buf.getvalue()


def test_rejects_docx_with_macros():
    with pytest.raises(UnsupportedFile):
        extract_text(_docx_with("word/vbaProject.bin", b"x"), "cv.docx")


def test_rejects_zip_bomb():
    with pytest.raises(UnsupportedFile):
        extract_text(_docx_with("word/media/bomb.bin", b"\0" * 60_000_000), "cv.docx")


def test_parse_contact_locally():
    c = parse_contact(extract_text(PDF, "cv.pdf"))
    assert c["email"] == "aisha.rahman.test@example.com"
    assert c["phone"].replace(" ", "") == "+971501234567"
    assert c["linkedin"] == "linkedin.com/in/aisha-rahman-test"
    assert c["github"] == "github.com/aisha-test"


# --- import -------------------------------------------------------------------

def test_import_stores_unconfirmed_facts(session):
    _, prov = providers(GOOD)
    facts = import_cv(session, PDF, "cv.pdf", providers=prov)
    assert facts and all(f.confirmed_at is None for f in facts)
    assert confirmed_facts(session) == []
    assert {f.text for f in by_kind(facts, "skill")} == set(GOOD["skills"])
    assert len(by_kind(facts, "project")) == 2 and len(by_kind(facts, "project_bullet")) == 3
    assert by_kind(facts, "experience") == []  # nothing invented
    project_ids = {f.id for f in by_kind(facts, "project")}
    assert all(json.loads(b.data_json)["project_id"] in project_ids for b in by_kind(facts, "project_bullet"))
    contact = {json.loads(f.data_json)["field"]: json.loads(f.data_json)["value"] for f in by_kind(facts, "contact")}
    assert contact["email"] == "aisha.rahman.test@example.com" and contact["name"] == "Aisha Rahman"


def test_contact_details_never_reach_the_ai(session):
    fake, prov = providers(GOOD)
    import_cv(session, PDF, "cv.pdf", providers=prov)
    sent = fake.calls[0]["system"] + fake.calls[0]["prompt"]
    for secret in ("aisha.rahman.test@example.com", "123 4567", "1234567", "aisha-rahman-test", "aisha-test"):
        assert secret not in sent
    assert "Home SOC Lab" in sent  # the CV content itself is sent
    assert '<untrusted_content source="cv">' in sent


def test_ungrounded_facts_are_flagged(session):
    invented = json.loads(json.dumps(GOOD))
    invented["certifications"].append({"name": "OSCP", "issuer": "OffSec", "date": "2025", "status": ""})
    invented["experience"].append({"org": "Google", "title": "Security Engineer", "location": "", "start": "2024",
                                   "end": "2025", "bullets": ["Led incident response for 50 million users"]})
    _, prov = providers(invented)
    facts = import_cv(session, PDF, "cv.pdf", providers=prov)
    grounded = {f.text: json.loads(f.data_json)["grounded"] for f in facts if f.kind != "contact"}
    flagged = {t for t, g in grounded.items() if not g}
    assert any("OSCP" in t for t in flagged)
    assert any("Google" in t for t in flagged)
    assert any("50 million" in t for t in flagged)
    assert grounded["Splunk"] is True
    assert grounded["Wrote 12 detection searches for brute-force and port-scan activity"] is True


def test_reimport_replaces_unconfirmed_and_keeps_confirmed(session):
    _, prov = providers(GOOD, GOOD)
    facts = import_cv(session, PDF, "cv.pdf", providers=prov)
    keep = by_kind(facts, "skill")[0]
    keep.confirmed_at = utcnow()
    session.add(keep)
    session.commit()
    import_cv(session, PDF, "cv.pdf", providers=prov)
    all_facts = session.exec(select(ProfileFact)).all()
    assert keep.id in {f.id for f in all_facts}
    assert len([f for f in all_facts if f.kind == "skill" and f.text == keep.text]) == 1  # no duplicate
    assert confirmed_facts(session) == [keep]


def test_import_registers_known_pii_for_redaction(session):
    _, prov = providers(GOOD)
    import_cv(session, PDF, "cv.pdf", providers=prov)
    assert "aisha-rahman-test" not in security.redact("profile linkedin.com/in/aisha-rahman-test")
    security.KNOWN_PII.add("9876543210")  # e.g. a bare 10-digit mobile the regex can't safely match
    assert security.redact("call 9876543210 today") == "call [PII] today"


# --- HTTP API -------------------------------------------------------------------

def make_client(engine, *responses):
    fake = FakeProvider(list(responses))
    app = create_app(engine=engine, token=TOKEN, ai_providers={"claude_cli": fake})
    return TestClient(app, base_url="http://127.0.0.1:8000"), fake


def upload(client, data=PDF, name="cv.pdf"):
    return client.post("/api/profile/cv", headers=H, files={"file": (name, data, "application/octet-stream")})


def test_upload_and_review_flow(engine):
    client, _ = make_client(engine, GOOD)
    r = upload(client)
    assert r.status_code == 200
    facts = r.json()["facts"]
    assert facts and all(f["confirmed"] is False for f in facts)
    assert {"id", "kind", "text", "data", "confirmed"} <= set(facts[0])

    skill = next(f for f in facts if f["kind"] == "skill")
    r = client.patch(f"/api/profile/facts/{skill['id']}", headers=H, json={"text": "Splunk Enterprise"})
    assert r.status_code == 200 and r.json()["text"] == "Splunk Enterprise" and r.json()["confirmed"] is False

    ach = next(f for f in facts if f["kind"] == "achievement")
    assert client.delete(f"/api/profile/facts/{ach['id']}", headers=H).status_code == 204

    r = client.post("/api/profile/facts/confirm", headers=H, json={"ids": [skill["id"]]})
    assert r.status_code == 200 and r.json() == {"confirmed": 1}
    listed = client.get("/api/profile/facts", headers=H).json()
    assert [f["id"] for f in listed if f["confirmed"]] == [skill["id"]]
    assert ach["id"] not in {f["id"] for f in listed}


@pytest.mark.parametrize("data,name,code", [
    (b"plain text", "cv.pdf", 415),
    (b"%PDF-" + b"0" * MAX_BYTES, "cv.pdf", 413),
])
def test_upload_rejections(engine, data, name, code):
    client, fake = make_client(engine)
    assert upload(client, data, name).status_code == code
    assert fake.calls == []


def test_missing_fact_is_404(engine):
    client, _ = make_client(engine)
    assert client.patch("/api/profile/facts/999", headers=H, json={"text": "x"}).status_code == 404
    assert client.delete("/api/profile/facts/999", headers=H).status_code == 404


def test_upload_queues_when_ai_unavailable_then_session_completes_it(engine):
    client, _ = make_client(engine, ProviderError("down", retryable=False))
    r = upload(client)
    assert r.status_code == 202
    task_id = r.json()["queued"]

    pending = client.get("/api/ai/tasks?status=pending", headers=H).json()
    [t] = [t for t in pending if t["id"] == task_id]
    assert t["task"] == "extract_profile" and t["system"] and t["prompt"] and t["schema"]
    assert "aisha.rahman.test@example.com" not in json.dumps(t)  # queue view leaks no contact data

    assert client.post(f"/api/ai/tasks/{task_id}/submit", headers=H, json={"output": {"name": "x"}}).status_code == 422
    r = client.post(f"/api/ai/tasks/{task_id}/submit", headers=H, json={"output": GOOD})
    assert r.status_code == 200 and r.json() == {"status": "done"}
    facts = client.get("/api/profile/facts", headers=H).json()
    assert {f["text"] for f in facts if f["kind"] == "skill"} == set(GOOD["skills"])


def test_verified_answers_crud(engine):
    client, _ = make_client(engine)
    body = {"question_pattern": "nationality|citizenship", "answer": "Canadian", "sensitive": True}
    r = client.put("/api/answers/nationality", headers=H, json=body)
    assert r.status_code == 200 and r.json()["answer"] == "Canadian"
    body["answer"] = "Canada"
    client.put("/api/answers/nationality", headers=H, json=body)
    assert client.get("/api/answers", headers=H).json() == [
        {"key": "nationality", "question_pattern": "nationality|citizenship", "answer": "Canada", "sensitive": True}
    ]
    assert client.delete("/api/answers/nationality", headers=H).status_code == 204
    assert client.get("/api/answers", headers=H).json() == []


def test_ai_tasks_list_fields_and_latest_flag(engine):
    with Session(engine) as s:
        job = Job(fingerprint="test-fp-1", title="Cyber Analyst", company="Acme Corp", location="Dubai", apply_url="https://example.com", source="test")
        s.add(job)
        s.commit()
        s.refresh(job)
        job_id = job.id

        doc1 = DbDocument(job_id=job.id, kind="cover_letter", version=1, status="draft")
        doc2 = DbDocument(job_id=job.id, kind="cover_letter", version=2, status="draft")
        s.add_all([doc1, doc2])
        s.commit()
        s.refresh(doc1)
        s.refresh(doc2)
        doc1_id = doc1.id
        doc2_id = doc2.id

        task1 = AITask(
            task="cover_letter",
            input_json=json.dumps({"system": "sys1", "prompt": "prompt1", "context": {"document_id": doc1.id}}),
            status="pending",
        )
        task2 = AITask(
            task="cover_letter",
            input_json=json.dumps({"system": "sys2", "prompt": "prompt2", "context": {"document_id": doc2.id}}),
            status="pending",
        )
        s.add_all([task1, task2])

        call_err = AICall(
            task="cover_letter",
            provider="claude_cli",
            model="test-model",
            duration_ms=100,
            ok=False,
            error="Rate limit exceeded for aisha@example.com",
        )
        s.add(call_err)
        s.commit()
        s.refresh(task1)
        s.refresh(task2)
        task1_id = task1.id
        task2_id = task2.id

    client, _ = make_client(engine)
    res = client.get("/api/ai/tasks?status=pending", headers=H)
    assert res.status_code == 200
    items = res.json()
    t1 = next(item for item in items if item["id"] == task1_id)
    t2 = next(item for item in items if item["id"] == task2_id)

    assert t1["created_at"] is not None
    assert t1["document"]["id"] == doc1_id
    assert t1["document"]["version"] == 1
    assert t1["document"]["latest"] is False
    assert t1["job"]["id"] == job_id
    assert t1["job"]["company"] == "Acme Corp"
    assert t1["job"]["title"] == "Cyber Analyst"
    assert t1["last_error"] is not None
    assert "Rate limit exceeded" in t1["last_error"]
    assert "aisha@example.com" not in t1["last_error"]  # redacted

    assert t2["document"]["id"] == doc2_id
    assert t2["document"]["version"] == 2
    assert t2["document"]["latest"] is True


def test_ai_task_discard_superseded_and_active(engine):
    with Session(engine) as s:
        job = Job(fingerprint="test-fp-2", title="SOC Analyst", company="Apex", location="Dubai", apply_url="https://example.com/2", source="test")
        s.add(job)
        s.commit()
        s.refresh(job)

        doc1 = DbDocument(job_id=job.id, kind="cv", version=1, status="draft")
        doc2 = DbDocument(job_id=job.id, kind="cv", version=2, status="draft")
        s.add_all([doc1, doc2])
        s.commit()
        s.refresh(doc1)
        s.refresh(doc2)

        task_superseded = AITask(
            task="tailor_cv",
            input_json=json.dumps({"system": "sys", "prompt": "prompt", "context": {"document_id": doc1.id}}),
            status="pending",
        )
        task_active = AITask(
            task="tailor_cv",
            input_json=json.dumps({"system": "sys", "prompt": "prompt", "context": {"document_id": doc2.id}}),
            status="pending",
        )
        s.add_all([task_superseded, task_active])
        s.commit()
        s.refresh(task_superseded)
        s.refresh(task_active)
        ts_id = task_superseded.id
        ta_id = task_active.id

    client, _ = make_client(engine)
    # Active document task discard returns 409
    res_active = client.post(f"/api/ai/tasks/{ta_id}/discard", headers=H)
    assert res_active.status_code == 409
    assert "Task belongs to the active document" in res_active.json()["detail"]

    # Superseded task discard returns 200 and hides from pending
    res_sup = client.post(f"/api/ai/tasks/{ts_id}/discard", headers=H)
    assert res_sup.status_code == 200
    assert res_sup.json() == {"status": "discarded"}

    pending = client.get("/api/ai/tasks?status=pending", headers=H).json()
    assert all(t["id"] != ts_id for t in pending)


def test_ai_task_retry_endpoints_and_advance_document(engine, monkeypatch):
    with Session(engine) as s:
        job = Job(fingerprint="test-fp-3", title="Security Analyst", company="SecureCo", location="Dubai", apply_url="https://example.com/3", source="test")
        s.add(job)
        s.commit()
        s.refresh(job)

        doc = DbDocument(job_id=job.id, kind="custom_test", version=1, status="draft")
        s.add(doc)
        s.commit()
        s.refresh(doc)

        task = AITask(
            task="custom_test",
            input_json=json.dumps({"system": "sys", "prompt": "prompt", "context": {"document_id": doc.id}}),
            status="pending",
        )
        s.add(task)
        s.commit()
        s.refresh(task)
        task_id = task.id
        doc_id = doc.id

    class SimpleDoc(BaseModel):
        body: str

    monkeypatch.setitem(ai.TASKS, "custom_test", ai.TaskConfig(schema=SimpleDoc, prompt="echo", effort="low", timeout=30))

    # Retry non-pending -> 409
    client_fail, _ = make_client(engine, ProviderError("usage limit exceeded", limit=True))
    with Session(engine) as s:
        non_pending = AITask(task="custom_test", input_json=json.dumps({"system": "s", "prompt": "p"}), status="done")
        s.add(non_pending)
        s.commit()
        s.refresh(non_pending)
        np_id = non_pending.id
    assert client_fail.post(f"/api/ai/tasks/{np_id}/retry", headers=H).status_code == 409

    # Retry failure -> 503, still pending, reason surfaced
    r_fail = client_fail.post(f"/api/ai/tasks/{task_id}/retry", headers=H)
    assert r_fail.status_code == 503
    assert "usage limit exceeded" in r_fail.json()["detail"]
    with Session(engine) as s:
        assert s.get(AITask, task_id).status == "pending"

    # Retry success advances the document
    def advance_handler(sess, model, ctx):
        d = sess.get(DbDocument, ctx["document_id"])
        d.status = "checking"
        sess.add(d)
        sess.commit()
        raise ai.AIQueued(9999)

    monkeypatch.setitem(ai.HANDLERS, "custom_test", advance_handler)
    ai.COOLDOWNS.clear()
    client_ok, _ = make_client(engine, {"body": "validated letter content"})
    r_ok = client_ok.post(f"/api/ai/tasks/{task_id}/retry", headers=H)
    assert r_ok.status_code == 202
    assert r_ok.json() == {"status": "done", "queued": True, "task_id": 9999}

    with Session(engine) as s:
        assert s.get(DbDocument, doc_id).status == "checking"


def test_ai_task_retry_and_list_redact_secrets(engine, monkeypatch):
    with Session(engine) as s:
        job = Job(fingerprint="test-fp-4", title="Security Analyst", company="SecureCo", location="Dubai", apply_url="https://example.com/4", source="test")
        s.add(job)
        s.commit()
        s.refresh(job)

        doc = DbDocument(job_id=job.id, kind="custom_test", version=1, status="draft")
        s.add(doc)
        s.commit()
        s.refresh(doc)

        task = AITask(
            task="custom_test",
            input_json=json.dumps({"system": "sys", "prompt": "prompt", "context": {"document_id": doc.id}}),
            status="pending",
        )
        s.add(task)
        s.commit()
        s.refresh(task)
        task_id = task.id

    class SimpleDoc(BaseModel):
        body: str

    monkeypatch.setitem(ai.TASKS, "custom_test", ai.TaskConfig(schema=SimpleDoc, prompt="echo", effort="low", timeout=30))
    ai.COOLDOWNS.clear()
    client, _ = make_client(engine, ProviderError("/home/u/x.json Bearer abc.def sk-123456789012345678901234"))
    r = client.post(f"/api/ai/tasks/{task_id}/retry", headers=H)
    assert r.status_code == 503
    detail = r.json()["detail"]
    for bad in ("/home/u", "abc.def", "sk-1234"):
        assert bad not in detail

    items = client.get("/api/ai/tasks?status=pending", headers=H).json()
    item = next(t for t in items if t["id"] == task_id)
    assert item["last_error"] is not None
    for bad in ("/home/u", "abc.def", "sk-1234"):
        assert bad not in item["last_error"]


def test_ai_task_discard_latest_finished_document(engine):
    client, _ = make_client(engine)
    for status in ("ready", "needs_review"):
        with Session(engine) as s:
            job = Job(fingerprint=f"test-fp-5-{status}", title="Security Analyst", company="SecureCo", location="Dubai", apply_url="https://example.com/5", source="test")
            s.add(job)
            s.commit()
            s.refresh(job)

            doc = DbDocument(job_id=job.id, kind="tailor_cv", version=1, status=status)
            s.add(doc)
            s.commit()
            s.refresh(doc)

            task = AITask(
                task="tailor_cv",
                input_json=json.dumps({"system": "sys", "prompt": "prompt", "context": {"document_id": doc.id}}),
                status="pending",
            )
            s.add(task)
            s.commit()
            s.refresh(task)
            task_id = task.id

        r = client.post(f"/api/ai/tasks/{task_id}/discard", headers=H)
        assert r.status_code == 200
        assert r.json() == {"status": "discarded"}


# --- real model contract test (uses your subscription; run with -m ai) -------

@pytest.mark.ai
def test_real_extraction_is_grounded(session):
    from internship_agent import ai
    facts = import_cv(session, PDF, "cv.pdf", providers={"claude_cli": ai.claude_cli})
    ungrounded = [f.text for f in facts if f.kind != "contact" and not json.loads(f.data_json)["grounded"]]
    assert ungrounded == []
    assert by_kind(facts, "experience") == []
    assert {"Splunk", "Nmap"} <= {f.text for f in by_kind(facts, "skill")}


def test_known_pii_reloaded_from_db_on_startup(engine, session):
    session.add(ProfileFact(kind="contact", text="phone: 9876543210", data_json=json.dumps({"field": "phone", "value": "9876543210"})))
    session.commit()
    security.KNOWN_PII.clear()
    create_app(engine=engine, token=TOKEN)
    assert "9876543210" in security.KNOWN_PII


def test_latex_pdf_keeps_word_spacing():  # pdfplumber's default x_tolerance merges words in LaTeX PDFs
    text = extract_text((FIX / "latex_cv.pdf").read_bytes(), "cv.pdf")
    assert "Bachelor of Computer Science (Cyber Security)" in text
    assert "ran a full TCP port scan with Nmap" in text
