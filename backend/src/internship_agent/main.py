from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import secrets
from threading import Lock

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine
from sqlmodel import Session
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from .db import init_db, make_engine
from . import profile, jobs, document_api, operations, settings, review_api, apply_runner
from .security import RedactingFilter


HOST = "127.0.0.1"
PORT = 8000
DASHBOARD_ORIGINS = ["http://127.0.0.1:3100", "http://localhost:3100"]
PUBLIC_PATHS = {"/health"}


def prepare_data_dir(path: Path) -> Path:
    """data/ holds the DB, CV and browser profile, so it's private to the user."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def configure_logging(stream=None) -> None:
    """One redacting root handler; uvicorn's loggers propagate to it (run with log_config=None)."""
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True


def new_session_token(path: Path) -> str:
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(token)
    return token


@asynccontextmanager
async def lifespan(_app):
    yield
    # Let an in-progress submit finish (bounded) before the API process exits.
    apply_runner.shutdown()


def create_app(engine: Engine, token: str, ai_providers=None) -> FastAPI:
    app = FastAPI(lifespan=lifespan)
    app.state.engine = engine
    app.state.ai_providers = ai_providers
    app.state.discovery_lock = Lock()
    app.state.discovery_progress = {"status": "idle", "sources": [], "errors": [], "evaluated": 0, "created": 0, "duplicates": 0}
    app.state.rescore_runs = {}
    app.state.rescore_lock = Lock()
    app.state.document_root = Path(__file__).resolve().parents[3] / "data" / "documents"
    app.state.settings_path = Path(__file__).resolve().parents[3] / "data" / "settings.json"
    app.include_router(profile.router)
    app.include_router(jobs.router)
    app.include_router(document_api.router)
    app.include_router(operations.router)
    app.include_router(settings.router)
    app.include_router(review_api.router)
    app.include_router(apply_runner.router)
    with Session(engine) as session:  # redact the user's own contact details even after a restart
        profile.load_known_pii(session)

    @app.middleware("http")
    async def check_token(request: Request, call_next):
        # Deny by default: everything except /health needs the token (incl. /docs, /openapi.json).
        if request.url.path not in PUBLIC_PATHS and request.method != "OPTIONS":
            supplied = request.headers.get("x-session-token", "")
            if not secrets.compare_digest(supplied.encode(), token.encode()):
                return JSONResponse({"detail": "Invalid session token"}, status_code=403)
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.add_middleware(
        CORSMiddleware, allow_origins=DASHBOARD_ORIGINS,
        allow_methods=["*"], allow_headers=["x-session-token", "content-type"],
    )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app


def serve() -> None:
    data = prepare_data_dir(Path(__file__).resolve().parents[3] / "data")
    engine = make_engine(f"sqlite:///{data / 'app.db'}")
    init_db(engine)
    token = new_session_token(data / ".session_token")
    configure_logging()
    uvicorn.run(create_app(engine, token), host=HOST, port=PORT, log_config=None)
