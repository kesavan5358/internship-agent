#!/usr/bin/env python3
"""Interactive manual login for job board persistent profiles."""
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from internship_agent.board_apply import check_profile, profile_dir
from internship_agent.runtime import prepare_data_dir


def main(argv=None) -> int:
    args = sys.argv if argv is None else argv
    if len(args) < 2:
        print(json.dumps({"error": "Missing board argument. Usage: browser_login.py <linkedin|indeed>"}), file=sys.stderr)
        return 2

    board = args[1].strip().lower()
    if board not in ("linkedin", "indeed"):
        print(json.dumps({"error": f"Unknown board: {board}. Expected 'linkedin' or 'indeed'"}), file=sys.stderr)
        return 2

    data_dir = REPO_ROOT / "data"
    prepare_data_dir(data_dir)

    prof = profile_dir(data_dir, board)
    status = check_profile(prof, data_dir)
    if status == "profile_unsafe":
        print(json.dumps({"status": "profile_unsafe"}))
        return 3

    if status == "login":
        if prof.parent.is_symlink():
            print(json.dumps({"status": "profile_unsafe"}))
            return 3
        prof.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            prof.chmod(0o700)
        except OSError:
            print(json.dumps({"status": "profile_unsafe"}))
            return 3
        recheck = check_profile(prof, data_dir)
        if recheck == "profile_unsafe":
            print(json.dumps({"status": "profile_unsafe"}))
            return 3

    login_url = "https://www.linkedin.com/login" if board == "linkedin" else "https://secure.indeed.com/auth"

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(str(prof), headless=False)
        try:
            page = context.new_page()
            page.goto(login_url)
            print(f"Please log in to {board} in the browser window, then press Enter here...")
            input()
        finally:
            context.close()

    print(json.dumps({"status": "closed", "board": board}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
