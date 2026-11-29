"""Low-level runtime helpers shared by the API and the automation entry point."""
from pathlib import Path


def prepare_data_dir(path: Path) -> Path:
    """data/ holds the DB, CV and browser profile, so it's private to the user."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path
