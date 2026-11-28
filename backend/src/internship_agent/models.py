from datetime import datetime

from sqlalchemy import DateTime, UniqueConstraint
from sqlmodel import Field, SQLModel

from .db import utcnow


class ProfileFact(SQLModel, table=True):
    __tablename__ = "profile_fact"

    id: int | None = Field(default=None, primary_key=True)
    kind: str
    text: str
    data_json: str = "{}"
    confirmed_at: datetime | None = Field(default=None, sa_type=DateTime)


class VerifiedAnswer(SQLModel, table=True):
    __tablename__ = "verified_answer"

    key: str = Field(primary_key=True)
    question_pattern: str
    answer: str
    sensitive: bool = False
    updated_at: datetime = Field(default_factory=utcnow, sa_type=DateTime)


class Job(SQLModel, table=True):
    __tablename__ = "job"

    id: int | None = Field(default=None, primary_key=True)
    fingerprint: str = Field(unique=True)
    title: str
    company: str
    location: str
    remote: bool = False
    description: str = ""
    skills_json: str = "[]"
    eligibility: str = ""
    deadline: datetime | None = Field(default=None, sa_type=DateTime)
    apply_url: str
    source: str
    source_id: str | None = None
    discovered_at: datetime = Field(default_factory=utcnow, sa_type=DateTime)
    filtered_reason: str | None = None


class Match(SQLModel, table=True):
    __tablename__ = "match"

    job_id: int = Field(primary_key=True, foreign_key="job.id")
    det_score: float = 0
    ai_adjust: float = 0
    score: float = 0
    breakdown_json: str = "{}"
    matched_json: str = "[]"
    missing_json: str = "[]"
    projects_json: str = "[]"
    eligibility: str = ""
    priority: str = ""
    reasoning: str = ""
    created_at: datetime = Field(default_factory=utcnow, sa_type=DateTime)


class Document(SQLModel, table=True):
    __tablename__ = "document"
    __table_args__ = (UniqueConstraint("job_id", "kind", "version", name="uq_document_version"),)

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="job.id")
    kind: str
    version: int = 1
    docx_path: str | None = None
    pdf_path: str | None = None
    sha256: str = ""
    source_fact_ids_json: str = "[]"
    change_summary: str = ""
    factcheck_json: str = "{}"
    status: str = "draft"


class Application(SQLModel, table=True):
    __tablename__ = "application"

    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="job.id", unique=True)
    status: str = "Discovered"
    cv_doc_id: int | None = Field(default=None, foreign_key="document.id")
    cover_doc_id: int | None = Field(default=None, foreign_key="document.id")
    applied_at: datetime | None = Field(default=None, sa_type=DateTime)
    interview_status: str = ""
    followup_at: datetime | None = Field(default=None, sa_type=DateTime)
    notes: str = ""


class ApplicationEvent(SQLModel, table=True):
    __tablename__ = "application_event"

    id: int | None = Field(default=None, primary_key=True)
    application_id: int = Field(foreign_key="application.id")
    from_status: str
    to_status: str
    actor: str
    at: datetime = Field(default_factory=utcnow, sa_type=DateTime)
    detail: str = ""


class Approval(SQLModel, table=True):
    __tablename__ = "approval"

    id: int | None = Field(default=None, primary_key=True)
    application_id: int = Field(foreign_key="application.id")
    payload_sha256: str
    screenshot_path: str | None = None
    approved_at: datetime = Field(default_factory=utcnow, sa_type=DateTime)
    consumed_at: datetime | None = Field(default=None, sa_type=DateTime)
    voided_at: datetime | None = Field(default=None, sa_type=DateTime)


class AITask(SQLModel, table=True):
    __tablename__ = "ai_task"

    id: int | None = Field(default=None, primary_key=True)
    task: str
    input_json: str
    status: str = "pending"
    output_json: str | None = None
    created_at: datetime = Field(default_factory=utcnow, sa_type=DateTime)
    done_at: datetime | None = Field(default=None, sa_type=DateTime)


class AICall(SQLModel, table=True):
    __tablename__ = "ai_call"

    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow, sa_type=DateTime)
    task: str
    provider: str
    model: str
    duration_ms: int
    ok: bool
    error: str | None = None
    usage_json: str = "{}"


class AuditLog(SQLModel, table=True):
    __tablename__ = "audit_log"

    id: int | None = Field(default=None, primary_key=True)
    at: datetime = Field(default_factory=utcnow, sa_type=DateTime)
    actor: str
    action: str
    target: str
    detail_redacted: str = ""


class ApplicationPreview(SQLModel, table=True):
    __tablename__ = "application_preview"

    id: int | None = Field(default=None, primary_key=True)
    application_id: int = Field(foreign_key="application.id", index=True)
    adapter: str
    apply_url: str
    payload_json: str
    payload_sha256: str
    screenshot_path: str | None = None
    blocker: str | None = None
    receipt_path: str | None = None
    created_at: datetime = Field(default_factory=utcnow, sa_type=DateTime)

