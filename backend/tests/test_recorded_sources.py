"""Regression snapshots: two public postings per board, recorded 2026-11-08.

Only the list was shortened. These are real API shapes, not fabricated openings.
"""
import json
from pathlib import Path

import pytest

from internship_agent.discovery import Source, iter_source

FIXTURES = Path(__file__).parent / "fixtures" / "ats"


@pytest.mark.parametrize("provider,token,name", [("greenhouse", "sphereit", "Sphere IT Consultants DWC LLC"), ("lever", "capital", "Capital.com")])
def test_recorded_public_board_payloads(provider, token, name):
    payload = json.loads((FIXTURES / f"{provider}-{token}.json").read_text())
    class Recorded:
        errors = []
        def get_json(self, url):
            return payload
    fetcher = Recorded()
    jobs = list(iter_source(Source(name, provider, token), fetcher))
    assert len(jobs) == 2
    assert not fetcher.errors
    assert all(job["title"] and job["description"] and job["source_id"] for job in jobs)
    assert all(job["apply_url"].startswith("https://") for job in jobs)
    assert all(job["company"] == name for job in jobs)
