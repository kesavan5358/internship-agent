"""Only backend boundary: authenticated HTTP, never database access."""
import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

import httpx


class BackendError(Exception):
    """Safe error that contains neither credentials nor backend response bodies."""


def validate_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        valid_host = host == "localhost" or ipaddress.ip_address(host).is_loopback
        if (parsed.scheme != "http" or not valid_host or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or not parsed.port and parsed.netloc.endswith(":")):
            raise ValueError
        _ = parsed.port
    except (ValueError, TypeError):
        raise BackendError("Backend URL must be an HTTP loopback origin (localhost, 127.0.0.1 or ::1).") from None
    return url.rstrip("/")


def default_token_file():
    # Source/editable installation works independently of current working directory.
    for parent in Path(__file__).resolve().parents:
        if (parent / "backend" / "src" / "internship_agent").is_dir():
            return parent / "data" / ".session_token"
    for parent in (Path.cwd(), *Path.cwd().parents):
        if (parent / "data" / ".session_token").is_file():
            return parent / "data" / ".session_token"
    return Path.cwd() / "data" / ".session_token"


class Backend:
    def __init__(self, url, token_file=None, client=None, dry_run=False):
        self.url = validate_url(url)
        self.token_file = Path(token_file) if token_file else default_token_file()
        self.client = client or httpx.Client(timeout=60, trust_env=False, follow_redirects=False)
        self.owns_client = client is None
        self.dry_run = dry_run

    def close(self):
        if self.owns_client:
            self.client.close()

    def request(self, method, path, *, params=None, body=None, binary=False):
        if self.dry_run and method != "GET":
            return {"dry_run": True, "method": method, "path": path, "body": body}
        headers = {}
        if path != "/health":
            try:
                token = self.token_file.read_text().strip()
                if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
                    raise ValueError
            except (OSError, ValueError):
                raise BackendError("Cannot read a valid local session token; start the backend or set --token-file.") from None
            headers["x-session-token"] = token
        try:
            response = self.client.request(method, self.url + path, params=params, json=body, headers=headers,
                                           follow_redirects=False)
        except httpx.HTTPError:
            raise BackendError("Backend connection failed; ensure the local server is running.") from None
        if not 200 <= response.status_code < 300:
            raise BackendError(f"Backend returned HTTP {response.status_code}; inspect inputs or backend status.")
        if binary:
            return response.content
        try:
            return response.json()
        except ValueError:
            raise BackendError("Backend returned invalid JSON.") from None
