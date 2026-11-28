import pytest
from sqlmodel import func, select

from internship_agent.dedup import add_job, fingerprint, normalize_url
from internship_agent.models import Job


def test_fingerprint_normalizes_case_space_punct_and_country():
    assert fingerprint("Help AG", "Cybersecurity Intern", "Dubai, UAE") == fingerprint(
        " help ag ", "Cybersecurity  Intern", "Dubai - United Arab Emirates"
    )


@pytest.mark.parametrize("suffix", ["LLC", "L.L.C.", "FZ-LLC", "FZE", "FZCO", "PJSC", "Ltd", "Ltd.", "Inc.", "Limited"])
def test_fingerprint_ignores_company_legal_suffix(suffix):
    assert fingerprint(f"CPX Holding {suffix}", "SOC Intern", "Abu Dhabi") == fingerprint(
        "CPX Holding", "SOC Intern", "Abu Dhabi"
    )


def test_fingerprint_distinguishes_titles_and_locations():
    base = fingerprint("e&", "SOC Intern", "Dubai")
    assert base != fingerprint("e&", "GRC Intern", "Dubai")
    assert base != fingerprint("e&", "SOC Intern", "Abu Dhabi")
    assert base != fingerprint("du", "SOC Intern", "Dubai")


def test_fingerprint_is_sha256_hex():
    fp = fingerprint("a", "b", "c")
    assert len(fp) == 64 and int(fp, 16) >= 0


def test_normalize_url_strips_tracking_and_fragment():
    url = (
        "HTTPS://Boards.Greenhouse.io/helpag/jobs/123/?gh_src=abc&utm_source=linkedin&UTM_Medium=x"
        "&gclid=1&fbclid=2&trk=3&refId=4&trackingId=5&lever-source=li&lever-origin=applied#apply"
    )
    assert normalize_url(url) == "https://boards.greenhouse.io/helpag/jobs/123"


def test_normalize_url_keeps_meaningful_params_sorted():
    assert normalize_url("https://x.com/jobs?b=2&utm_campaign=z&a=1") == "https://x.com/jobs?a=1&b=2"


def _job(**kw):
    base = dict(company="Help AG", title="Cybersecurity Intern", location="Dubai, UAE",
                apply_url="https://boards.greenhouse.io/helpag/jobs/1", source="greenhouse", description="d")
    base.update(kw)
    return base


def _count(session):
    return session.exec(select(func.count()).select_from(Job)).one()


def test_add_job_stores_normalized_url_and_fingerprint(session):
    job, created = add_job(session, **_job(apply_url="https://boards.greenhouse.io/helpag/jobs/1?gh_src=x"))
    assert created
    assert job.apply_url == "https://boards.greenhouse.io/helpag/jobs/1"
    assert job.fingerprint == fingerprint("Help AG", "Cybersecurity Intern", "Dubai, UAE")
    assert job.discovered_at is not None


def test_add_job_dedups_by_fingerprint(session):
    j1, c1 = add_job(session, **_job())
    j2, c2 = add_job(session, **_job(company="help ag llc", title="Cybersecurity intern",
                                     location="Dubai - United Arab Emirates",
                                     apply_url="https://www.linkedin.com/jobs/view/999", source="manual"))
    assert c1 and not c2 and j1.id == j2.id
    assert _count(session) == 1


def test_add_job_dedups_by_apply_url(session):
    j1, _ = add_job(session, **_job(title="Security Intern", apply_url="https://jobs.lever.co/acme/abc?lever-source=li"))
    j2, c2 = add_job(session, **_job(title="Information Security Intern (Summer)", apply_url="https://jobs.lever.co/acme/abc"))
    assert not c2 and j1.id == j2.id
    assert _count(session) == 1


def test_add_job_keeps_distinct_jobs(session):
    add_job(session, **_job())
    _, created = add_job(session, **_job(title="SOC Analyst Intern", apply_url="https://boards.greenhouse.io/helpag/jobs/2"))
    assert created and _count(session) == 2
