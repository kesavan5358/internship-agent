import json

import pytest

from internship_agent import documents, factcheck, rendering
from internship_agent.models import Document
from test_documents import setup_doc  # noqa: F401


@pytest.fixture
def ready_document(session, setup_doc):
    job, _, _, _, root, _ = setup_doc
    root.mkdir()
    paths = {}
    for fmt in ("docx", "pdf"):
        path = root / f"verified.{fmt}"
        path.write_bytes(f"verified {fmt} content".encode())
        paths[fmt] = path
    doc = Document(
        job_id=job.id,
        kind="cv",
        status="ready",
        docx_path=paths["docx"].name,
        pdf_path=paths["pdf"].name,
        sha256=rendering.sha256_file(paths["pdf"]),
        factcheck_json=json.dumps({
            "passed": True,
            "snapshot": factcheck.snapshot(session, job),
            "docx_sha256": rendering.sha256_file(paths["docx"]),
        }),
    )
    session.add(doc)
    session.commit()
    for fmt, path in paths.items():
        assert documents.download_path(session, doc, root, fmt) == path
    return doc, root, paths


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_download_rejects_absolute_outside_root(session, ready_document, fmt):
    doc, root, paths = ready_document
    outside = root.parent / f"outside.{fmt}"
    outside.write_bytes(paths[fmt].read_bytes())
    setattr(doc, f"{fmt}_path", str(outside))
    with pytest.raises(documents.DocumentError, match="escapes"):
        documents.download_path(session, doc, root, fmt)


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
@pytest.mark.parametrize("target_outside", [False, True], ids=["inside", "outside"])
@pytest.mark.parametrize("link_directory", [False, True], ids=["file", "directory"])
def test_download_rejects_symlinks(
    session, ready_document, fmt, target_outside, link_directory
):
    doc, root, paths = ready_document
    target_dir = (root.parent if target_outside else root) / "target"
    target_dir.mkdir()
    target = target_dir / paths[fmt].name
    target.write_bytes(paths[fmt].read_bytes())
    link = root / "linked"
    link.symlink_to(target_dir if link_directory else target, target_is_directory=link_directory)
    requested = link / target.name if link_directory else link
    setattr(doc, f"{fmt}_path", str(requested.relative_to(root)))
    with pytest.raises(documents.DocumentError, match="symlink"):
        documents.download_path(session, doc, root, fmt)


def test_download_rejects_tampered_pdf(session, ready_document):
    doc, root, paths = ready_document
    paths["pdf"].write_bytes(b"tampered PDF")
    with pytest.raises(documents.DocumentError, match="changed"):
        documents.download_path(session, doc, root, "pdf")
