import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from internship_agent.db import init_db
from internship_agent.models import Document


def test_duplicate_document_job_kind_version_is_rejected(session, make_job):
    job = make_job()
    session.add(Document(job_id=job.id, kind="cv", version=1))
    session.commit()

    session.add(Document(job_id=job.id, kind="cv", version=1))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        session.commit()
    session.rollback()

    assert len(session.exec(select(Document)).all()) == 1


def test_document_version_can_be_reused_for_other_kinds_and_jobs(session, make_job):
    first, second = make_job(), make_job()
    expected = {
        (first.id, "cv", 1),
        (first.id, "cover_letter", 1),
        (second.id, "cv", 1),
        (first.id, "cv", 2),
    }
    session.add_all(
        Document(job_id=job_id, kind=kind, version=version)
        for job_id, kind, version in expected
    )
    session.commit()

    assert {
        (doc.job_id, doc.kind, doc.version)
        for doc in session.exec(select(Document)).all()
    } == expected


def test_repeated_init_db_preserves_documents(engine, session, make_job):
    job = make_job()
    session.add_all([
        Document(job_id=job.id, kind="cv", version=1, change_summary="Initial CV"),
        Document(job_id=job.id, kind="cv", version=2, change_summary="Revised CV"),
        Document(job_id=job.id, kind="cover_letter", version=1),
    ])
    session.commit()
    expected = [
        doc.model_dump()
        for doc in session.exec(select(Document).order_by(Document.id)).all()
    ]

    init_db(engine)
    init_db(engine)

    with Session(engine) as fresh_session:
        assert [
            doc.model_dump()
            for doc in fresh_session.exec(select(Document).order_by(Document.id)).all()
        ] == expected
