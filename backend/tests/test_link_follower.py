"""Tests for link follower: resolving ATS apply links from job board URLs."""
from pathlib import Path
import httpx
import pytest

from internship_agent.link_follower import (
    BOARD_HOSTS,
    MAX_BYTES,
    _default_fetch,
    ats_url_in,
    is_board_url,
    resolve_apply_url,
    unwrap_redirect,
)

FIXTURES_LINKS_DIR = Path(__file__).parent / "fixtures" / "links"


def _read_fixture(name: str) -> str:
    return (FIXTURES_LINKS_DIR / name).read_text(encoding="utf-8")


# 1 linkedin wrapper unwrapped to greenhouse
def test_1_linkedin_wrapper_unwrapped_to_greenhouse():
    html = _read_fixture("linkedin_guest.html")
    base_url = "https://www.linkedin.com/jobs/view/456789"

    # ats_url_in correctly unwraps the redirect parameter
    found = ats_url_in(html, base_url)
    assert found == "https://boards.greenhouse.io/acme/jobs/456789?gh_jid=456789"

    # resolve_apply_url with fake fetch returning the linkedin guest page
    def fake_fetch(url):
        return url, 200, html

    resolved = resolve_apply_url(base_url, fetch=fake_fetch)
    assert resolved == "https://boards.greenhouse.io/acme/jobs/456789?gh_jid=456789"


# 2 indeed direct lever link
def test_2_indeed_direct_lever_link():
    html = _read_fixture("indeed_direct.html")
    base_url = "https://ae.indeed.com/viewjob?jk=1234abcd"

    found = ats_url_in(html, base_url)
    assert found == "https://jobs.lever.co/initech/1234-abcd-5678"

    def fake_fetch(url):
        return url, 200, html

    resolved = resolve_apply_url(base_url, fetch=fake_fetch)
    assert resolved == "https://jobs.lever.co/initech/1234-abcd-5678"


# 3 easy-apply-only -> None
def test_3_easy_apply_only_returns_none():
    html = _read_fixture("easy_apply_only.html")
    base_url = "https://www.linkedin.com/jobs/view/112233"

    found = ats_url_in(html, base_url)
    assert found is None

    def fake_fetch(url):
        return url, 200, html

    resolved = resolve_apply_url(base_url, fetch=fake_fetch)
    assert resolved is None


# 4 login wall / non-200 / exception -> None
def test_4_login_wall_non_200_exception_returns_none():
    base_url = "https://www.linkedin.com/jobs/view/445566"
    login_html = _read_fixture("login_wall.html")

    # Login wall returns None
    def fetch_login_wall(url):
        return url, 200, login_html

    assert resolve_apply_url(base_url, fetch=fetch_login_wall) is None

    # Captcha text returns None
    def fetch_captcha(url):
        return url, 200, "<html><body><div class='cf-turnstile'>Please verify</div></body></html>"

    assert resolve_apply_url(base_url, fetch=fetch_captcha) is None

    # Non-200 (403 / 404 / 500) returns None
    def fetch_non_200(url):
        return url, 403, "Forbidden"

    assert resolve_apply_url(base_url, fetch=fetch_non_200) is None

    # Exception in fetch returns None (never raises)
    def fetch_exception(url):
        raise httpx.ConnectError("Network failure")

    assert resolve_apply_url(base_url, fetch=fetch_exception) is None


# 5 non-board url -> None without fetch call
def test_5_non_board_url_returns_none_without_fetch():
    non_board = "https://acme-corporate.example.com/careers/job/1"
    assert not is_board_url(non_board)

    def raising_fetch(url):
        raise AssertionError("Fetch must not be called for non-board URLs")

    assert resolve_apply_url(non_board, fetch=raising_fetch) is None


# 6 max_hops respected
def test_6_max_hops_respected():
    calls = []

    def multi_hop_fetch(url):
        calls.append(url)
        if url == "https://www.linkedin.com/hop1":
            return url, 200, '<a href="https://www.linkedin.com/hop2">Go Hop 2</a>'
        if url == "https://www.linkedin.com/hop2":
            return url, 200, '<a href="https://www.linkedin.com/hop3">Go Hop 3</a>'
        if url == "https://www.linkedin.com/hop3":
            return url, 200, '<a href="https://www.linkedin.com/hop4">Go Hop 4</a>'
        if url == "https://www.linkedin.com/hop4":
            return url, 200, '<a href="https://boards.greenhouse.io/final">Apply Greenhouse</a>'
        return url, 404, "Not Found"

    # With max_hops=3: hop1 -> hop2 -> hop3 (stops before hop4, returns None)
    calls.clear()
    res3 = resolve_apply_url("https://www.linkedin.com/hop1", fetch=multi_hop_fetch, max_hops=3)
    assert res3 is None
    assert len(calls) == 3

    # With max_hops=4: hop1 -> hop2 -> hop3 -> hop4 (finds Greenhouse link)
    calls.clear()
    res4 = resolve_apply_url("https://www.linkedin.com/hop1", fetch=multi_hop_fetch, max_hops=4)
    assert res4 == "https://boards.greenhouse.io/final"
    assert len(calls) == 4


# 7 http:// ATS links ignored
def test_7_http_ats_links_ignored():
    html = """
    <html>
        <body>
            <a href="http://boards.greenhouse.io/acme/jobs/1234">Insecure Apply</a>
            <a href="http://jobs.lever.co/acme/1234">Insecure Lever</a>
        </body>
    </html>
    """
    base_url = "https://www.linkedin.com/jobs/view/1234"
    assert ats_url_in(html, base_url) is None

    def fake_fetch(url):
        return url, 200, html

    assert resolve_apply_url(base_url, fetch=fake_fetch) is None


# Extra check: URLs in script tag
def test_ats_url_in_script_tag():
    html = r"""
    <html>
        <head>
            <script type="application/ld+json">
            {
                "@context": "https://schema.org",
                "directApply": true,
                "url": "https:\/\/jobs.ashbyhq.com\/startup\/8899"
            }
            </script>
        </head>
        <body>
            <p>Welcome to our careers page.</p>
        </body>
    </html>
    """
    found = ats_url_in(html, "https://ae.indeed.com/viewjob?jk=99")
    assert found == "https://jobs.ashbyhq.com/startup/8899"


# Redirect unwrap helper check
def test_unwrap_redirect_nested_and_keys():
    # url= query param
    u1 = unwrap_redirect("https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fjobs.lever.co%2Ftest", "https://linkedin.com")
    assert u1 == "https://jobs.lever.co/test"

    # dest= query param
    u2 = unwrap_redirect("https://www.indeed.com/rc/clk?dest=https%3A%2F%2Fboards.greenhouse.io%2Ftest", "https://indeed.com")
    assert u2 == "https://boards.greenhouse.io/test"

    # u= query param
    u3 = unwrap_redirect("https://www.linkedin.com/redir/redirect?u=https%3A%2F%2Fjobs.smartrecruiters.com%2Ftest", "https://linkedin.com")
    assert u3 == "https://jobs.smartrecruiters.com/test"


def test_default_fetch_blocks_redirect_to_metadata():
    called = {"meta": False}

    def handler(request):
        if "169.254.169.254" in str(request.url):
            called["meta"] = True
            return httpx.Response(200, text="secret")
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data"})

    transport = httpx.MockTransport(handler)
    final_url, status, body = _default_fetch("https://www.linkedin.com/jobs/view/1", transport=transport)
    assert status == 0
    assert body == ""
    assert called["meta"] is False


def test_default_fetch_blocks_redirect_to_private_host():
    called = {"private": False}

    def handler(request):
        if "192.168.1.10" in str(request.url):
            called["private"] = True
            return httpx.Response(200, text="x")
        return httpx.Response(302, headers={"Location": "https://192.168.1.10/"})

    transport = httpx.MockTransport(handler)
    final_url, status, body = _default_fetch("https://www.linkedin.com/jobs/view/1", transport=transport)
    assert status == 0
    assert body == ""
    assert called["private"] is False


def test_default_fetch_follows_redirect_to_ats_host():
    def handler(request):
        if "boards.greenhouse.io" in str(request.url):
            return httpx.Response(200, text="ok")
        return httpx.Response(302, headers={"Location": "https://boards.greenhouse.io/x/jobs/1"})

    transport = httpx.MockTransport(handler)
    final_url, status, body = _default_fetch("https://www.linkedin.com/jobs/view/1", transport=transport)
    assert status == 200
    assert "boards.greenhouse.io" in final_url
    assert body == "ok"


def test_default_fetch_stops_after_five_redirects():
    counter = {"n": 0}

    def handler(request):
        counter["n"] += 1
        if counter["n"] <= 6:
            return httpx.Response(302, headers={"Location": f"https://www.linkedin.com/hop{counter['n'] + 1}"})
        return httpx.Response(200, text="final")

    transport = httpx.MockTransport(handler)
    final_url, status, body = _default_fetch("https://www.linkedin.com/hop0", transport=transport)
    assert status == 0
    assert body == ""


def test_default_fetch_truncates_large_body():
    big = "a" * (3 * 1024 * 1024)

    def handler(request):
        return httpx.Response(200, text=big)

    transport = httpx.MockTransport(handler)
    final_url, status, body = _default_fetch("https://www.linkedin.com/jobs/view/1", transport=transport)
    assert status == 200
    assert len(body) <= MAX_BYTES


def test_is_board_url_requires_https():
    assert is_board_url("http://www.linkedin.com/jobs/view/1") is False
    assert is_board_url("https://www.linkedin.com/jobs/view/1") is True
