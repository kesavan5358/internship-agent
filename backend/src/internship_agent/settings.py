"""Small validated local settings file; secrets remain outside application settings."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import ai
from .matching import Settings as MatchSettings


class ApplySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # "auto" is kept for schema compatibility only; employer submission always needs a user Approval.
    mode: Literal["review", "auto"] = "review"
    auto_min_score: float = Field(default=60, ge=0, le=100)
    daily_cap: int = Field(default=10, ge=1, le=100)
    enabled_adapters: list[Literal["mock", "greenhouse", "lever", "ashby", "smartrecruiters", "linkedin", "indeed", "bayt", "gulftalent"]] = Field(default_factory=lambda: ["mock"])
    paused: bool = False
    min_gap_seconds: int = Field(default=300, ge=0, le=86400)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    matching: MatchSettings = Field(default_factory=MatchSettings)
    application: ApplySettings = Field(default_factory=ApplySettings)
    retention_days: int = Field(default=90, ge=1, le=3650)


def load_settings(path):
    path = Path(path)
    return Settings.model_validate_json(path.read_text()) if path.exists() else Settings()


def save_settings(path, settings):
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, prefix=".settings-", delete=False) as file:
            temporary = Path(file.name)
            os.fchmod(file.fileno(), 0o600)
            file.write(settings.model_dump_json(indent=2))
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


router = APIRouter(prefix="/api")


@router.get("/settings")
def get_settings(request: Request):
    try:
        settings = load_settings(request.app.state.settings_path)
    except (ValidationError, ValueError, OSError):
        raise HTTPException(503, "Local settings are invalid; inspect configuration") from None
    try:
        providers = list(ai.configured_providers())
    except (ValueError, OSError):
        raise HTTPException(
            503,
            "Local AI provider configuration is missing or invalid; inspect configuration",
        ) from None
    return {**settings.model_dump(), "providers": providers, "unpaid_changes_only_by_user": True}


@router.put("/settings")
def put_settings(body: Settings, request: Request):
    save_settings(request.app.state.settings_path, body)
    return body
