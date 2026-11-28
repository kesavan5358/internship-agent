"""Domain operations mapped directly to existing HTTP endpoints."""
import io
import json
from pathlib import Path
import zipfile

from cli_anything.internship_agent.utils.internship_agent_backend import BackendError


def read_object(path):
    try:
        value = json.loads(Path(path).read_text())
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (OSError, ValueError):
        raise BackendError("Input must be a readable JSON object file.") from None


def download(backend, document_id, format, output):
    data = backend.request("GET", f"/api/documents/{document_id}/download/{format}", binary=True)
    valid = data.startswith(b"%PDF-") if format == "pdf" else False
    if format == "docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                valid = {"[Content_Types].xml", "word/document.xml"} <= set(archive.namelist())
        except zipfile.BadZipFile:
            valid = False
    if not valid:
        raise BackendError("Downloaded content is not the requested document format.")
    try:
        with Path(output).open("xb") as stream:
            stream.write(data)
    except OSError:
        raise BackendError("Cannot create output file; choose a new path in an existing directory.") from None
    return {"output": str(Path(output).resolve()), "format": format, "bytes": len(data)}
