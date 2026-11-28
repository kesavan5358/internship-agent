import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

import internship_agent.discovery as discovery
from internship_agent.discovery import DiscoveryError, Fetcher, Source, iter_source, load_sources, scan


class Clock:
    def __init__(self):
        self.now = 0
        self.waits = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def make_fetcher():
    clients = []

    def make(handler, **options):
        clock = Clock()
        calls = []

        def route(request):
            calls.append((request, clock.now))
            return handler(request)

        client = httpx.Client(transport=httpx.MockTransport(route), follow_redirects=True)
        clients.append(client)
        fetcher = Fetcher(client, clock=clock, sleep=clock.sleep, **options)
        return fetcher, calls, clock

    yield make
    for client in clients:
        client.close()


def gh(ident=1, **extra):
    return dict(id=ident, title=f"Security Intern {ident}", location={"name": "Remote"},
                absolute_url=f"https://careers.example/jobs/{ident}",
                content="&lt;p&gt;Security &amp;amp; testing&lt;/p&gt;<script>bad()</script>", **extra)


def with_robots(handler):
    def route(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return handler(request)
    return route


def test_sources_config_and_extra_fields(tmp_path):
    path = tmp_path / "sources.toml"
    path.write_text('[[sources]]\nname="Checkout"\nprovider="lever"\ntoken="checkout.com"\nevidence_url="https://example.com"\n'
                    '[[sources]]\nname="Off"\nprovider="ashby"\ntoken="off"\nenabled=false\n')
    sources = load_sources(path)
    assert sources == [Source("Checkout", "lever", "checkout.com"), Source("Off", "ashby", "off", False)]


@pytest.mark.parametrize("token", [".", "..", "../foo", "a/b", "a?b", "a#b", "a%2fb", "", "-a", "a\\b", "a\nb"])
def test_invalid_tokens(token):
    with pytest.raises(DiscoveryError):
        Source("test", "lever", token)


@pytest.mark.parametrize("url", ["http://api.lever.co/x", "https://api.lever.co.evil/x", "https://evil/x",
                                 "https://user@api.lever.co/x", "https://api.lever.co:444/x"])
def test_fixed_hosts(make_fetcher, url):
    fetcher, calls, _ = make_fetcher(lambda _: pytest.fail("network should not be invoked"))
    with pytest.raises(DiscoveryError):
        fetcher.get_json(url)
    assert calls == []


def test_greenhouse_and_normalized_fields(make_fetcher):
    fetcher, calls, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, json={"jobs": [gh()]})))
    jobs = list(iter_source(Source("Acme", "greenhouse", "acme"), fetcher))
    assert str(calls[1][0].url) == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
    assert jobs[0] == dict(company="Acme", title="Security Intern 1", location="Remote", remote=True,
                           apply_url="https://careers.example/jobs/1", source="greenhouse", source_id="1",
                           description="Security & testing", deadline=None, eligibility="", skills_json="[]")
    assert calls[1][1] - calls[0][1] >= 2


def test_lever_pagination(make_fetcher):
    def route(request):
        skip = int(request.url.params["skip"])
        assert request.url.params["mode"] == "json"
        assert request.url.params["limit"] == "100"
        rows = [dict(id=str(i), text=f"Intern {i}", categories={"location": "London"},
                     descriptionPlain="Security", lists=[{"text": "Requirements", "content": "<ul><li>Python</li></ul>"}],
                     additional="<p>Apply now</p>", applyUrl=f"https://jobs.lever.co/acme/{i}/apply", workplaceType="remote")
                for i in range(skip, 100 if skip == 0 else 101)]
        return httpx.Response(200, json=rows)
    fetcher, calls, _ = make_fetcher(with_robots(route))
    jobs = list(iter_source(Source("Acme", "lever", "checkout.com"), fetcher))
    assert len(jobs) == 101
    assert jobs[0]["description"] == "Security\nRequirements\nPython\nApply now"
    assert jobs[0]["remote"]
    assert [r.url.params.get("skip") for r, _ in calls[1:]] == ["0", "100"]


def test_ashby(make_fetcher):
    def route(request):
        assert request.url.params["includeCompensation"] == "true"
        return httpx.Response(200, json={"jobs": [dict(id="abc", title="Intern", location="Dubai",
                                descriptionHtml="<p>Build &amp; test</p>", applyUrl="https://jobs.ashbyhq.com/acme/abc/application", isRemote=True)]})
    fetcher, _, _ = make_fetcher(with_robots(route))
    job = next(iter_source(Source("Acme", "ashby", "acme"), fetcher))
    assert job["description"] == "Build & test"
    assert job["remote"]


def test_smartrecruiters_detail_and_pagination(make_fetcher):
    def route(request):
        if request.url.path.endswith("/postings"):
            offset = int(request.url.params["offset"])
            return httpx.Response(200, json={"totalFound": 101, "content": [dict(id=str(i), name="Security Intern") for i in range(offset, min(offset + 100, 101))]})
        ident = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=dict(id=ident, name=f"Intern {ident}", company={"name": "Actual Company"},
                     location={"city": "Muscat", "country": "OM", "remote": True},
                     applyUrl=f"https://jobs.smartrecruiters.com/Acme/{ident}",
                     jobAd={"sections": {"jobDescription": {"text": "<p>Security work</p>"}, "qualifications": {"text": "Python"}}}))
    fetcher, calls, _ = make_fetcher(with_robots(route))
    jobs = list(iter_source(Source("Acme", "smartrecruiters", "acme"), fetcher))
    assert len(jobs) == 101
    assert jobs[0]["company"] == "Actual Company"
    assert jobs[0]["description"] == "Security work\nPython"
    assert jobs[0]["location"] == "Muscat, OM"
    assert jobs[0]["remote"]
    assert len(calls) == 104


@pytest.mark.parametrize("status,text", [(403, ""), (500, ""), (302, ""), (200, "<html>challenge</html>"), (200, "")])
def test_robots_failure_denies_and_caches(make_fetcher, status, text):
    fetcher, calls, _ = make_fetcher(lambda _: httpx.Response(status, text=text, headers={"Location": "https://evil/"}))
    for _ in range(2):
        with pytest.raises(DiscoveryError):
            fetcher.get_json("https://api.lever.co/v0/postings/acme")
    assert len(calls) == 1


def test_robots_disallow_and_crawl_delay(make_fetcher):
    def route(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\nCrawl-delay: 5\n")
        return httpx.Response(200, json=[])
    fetcher, calls, _ = make_fetcher(route)
    with pytest.raises(DiscoveryError, match="robots"):
        fetcher.get_json("https://api.lever.co/private")
    assert fetcher.get_json("https://api.lever.co/public") == []
    assert calls[1][1] >= 5


def test_domain_rate_limit_and_robots_cached(make_fetcher):
    fetcher, calls, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, json=[])))
    for url in ["https://api.lever.co/a", "https://api.lever.co/b", "https://api.ashbyhq.com/c"]:
        fetcher.get_json(url)
    lever = [t for r, t in calls if r.url.host == "api.lever.co"]
    assert lever == [0, 2, 4]
    assert len([r for r, _ in calls if r.url.path == "/robots.txt"]) == 2


def test_retry_after_and_exhaustion(make_fetcher):
    attempts = 0
    def route(request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(429, headers={"Retry-After": "7"}) if attempts < 3 else httpx.Response(200, json=[])
    fetcher, calls, _ = make_fetcher(with_robots(route))
    assert fetcher.get_json("https://api.lever.co/a") == []
    assert [t for _, t in calls] == [0, 2, 9, 16]
    fetcher, calls, _ = make_fetcher(with_robots(lambda _: httpx.Response(429, headers={"Retry-After": "0"})))
    with pytest.raises(DiscoveryError, match="retry limit"):
        fetcher.get_json("https://api.lever.co/a")
    assert len(calls) == 4
    assert all(b[1] - a[1] >= 2 for a, b in zip(calls, calls[1:]))


@pytest.mark.parametrize("value", ["9999", "nonsense", "NaN", "-1"])
def test_retry_budget(make_fetcher, value):
    fetcher, calls, _ = make_fetcher(with_robots(lambda _: httpx.Response(429, headers={"Retry-After": value})))
    with pytest.raises(DiscoveryError, match="Retry-After"):
        fetcher.get_json("https://api.lever.co/a")
    assert len(calls) == 2


def test_retry_after_date(make_fetcher):
    count = 0
    def route(request):
        nonlocal count
        count += 1
        return (httpx.Response(429, headers={"Retry-After": format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10))})
                if count == 1 else httpx.Response(200, json=[]))
    fetcher, _, clock = make_fetcher(with_robots(route))
    fetcher.get_json("https://api.lever.co/a")
    assert any(8 < wait <= 10 for wait in clock.waits)


@pytest.mark.parametrize("payload", ["<html>challenge</html>", '{"error":"invalid board"}', '{"success":false}', '{"jobs":{}}'])
def test_error_payloads(make_fetcher, payload):
    fetcher, _, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, text=payload)))
    with pytest.raises(DiscoveryError):
        list(iter_source(Source("Acme", "greenhouse", "acme"), fetcher))


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "1000"}])
def test_streaming_body_cap(make_fetcher, headers):
    fetcher, _, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, content=b"a" * 101, headers=headers)), max_bytes=100)
    with pytest.raises(DiscoveryError, match="body limit"):
        fetcher.get_text("https://api.lever.co/a")


def test_timeout_and_no_redirect(make_fetcher):
    def timeout(request):
        assert request.extensions["timeout"]["read"] == 20
        raise httpx.ReadTimeout("slow")
    fetcher, _, _ = make_fetcher(with_robots(timeout))
    with pytest.raises(DiscoveryError, match="ReadTimeout"):
        fetcher.get_text("https://api.lever.co/a")
    fetcher, calls, _ = make_fetcher(with_robots(lambda _: httpx.Response(302, headers={"Location": "https://evil/"})))
    with pytest.raises(DiscoveryError, match="302"):
        fetcher.get_text("https://api.lever.co/a")
    assert len(calls) == 2


def test_scan_dedup_item_errors_source_errors_disabled(session, make_fetcher):
    def route(request):
        if "/bad/" in request.url.path:
            return httpx.Response(503)
        return httpx.Response(200, json={"jobs": [None, gh(), dict(id=2), gh()]})
    fetcher, calls, _ = make_fetcher(with_robots(route))
    sources = [Source("Bad", "greenhouse", "bad"), Source("Acme", "greenhouse", "acme"), Source("Off", "lever", "off", False)]
    report = scan(session, sources, fetcher)
    assert report["created"] == 1
    assert report["duplicates"] == 1
    assert len(report["job_ids"]) == 1
    assert len(report["errors"]) == 3
    assert report["errors"][1]["item"] == 0
    json.dumps(report)
    assert all(r.url.host != "api.lever.co" for r, _ in calls)
    second = scan(session, sources[1:2], fetcher)
    assert second["created"] == 0
    assert second["duplicates"] == 2
    assert second["job_ids"] == []
    assert len(second["errors"]) == 2


def test_pagination_bounded_and_repeats(make_fetcher, monkeypatch):
    monkeypatch.setattr(discovery, "MAX_PAGES", 2)
    def route(request):
        skip = int(request.url.params["skip"])
        return httpx.Response(200, json=[dict(id=str(i + skip), text=f"Intern {i + skip}", categories={},
                                               hostedUrl=f"https://jobs.lever.co/acme/{i + skip}") for i in range(100)])
    fetcher, calls, _ = make_fetcher(with_robots(route))
    with pytest.raises(DiscoveryError, match="pagination limit"):
        list(iter_source(Source("Acme", "lever", "acme"), fetcher))
    assert len(calls) == 3
    fetcher, _, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, json=[dict(id="a", text="Intern", categories={}, hostedUrl="https://example.com/a")] * 100)))
    with pytest.raises(DiscoveryError, match="repeated page"):
        list(iter_source(Source("Acme", "lever", "acme"), fetcher))


def test_smartrecruiters_detail_error_is_independent(make_fetcher):
    def route(request):
        if request.url.path.endswith("/postings"):
            return httpx.Response(200, json={"content": [{"id": "../escape", "name": "Security Intern"}, {"id": "bad", "name": "Security Intern"}, {"id": "good", "name": "Security Intern"}]})
        if request.url.path.endswith("/bad"):
            return httpx.Response(404)
        return httpx.Response(200, json=dict(name="Intern", location={}, applyUrl="https://example.com/apply",
                                            jobAd={"sections": {"jobDescription": {"text": "Work"}}}))
    fetcher, calls, _ = make_fetcher(with_robots(route))
    jobs = list(iter_source(Source("Acme", "smartrecruiters", "acme"), fetcher))
    assert len(jobs) == 1
    assert len(fetcher.errors) == 2
    assert len(calls) == 4


def test_injectable_fetcher():
    class Stub:
        def get_json(self, url):
            return {"jobs": [False, gh()]}
        def get_text(self, url):
            return ""
    stub = Stub()
    assert len(list(iter_source(Source("Acme", "greenhouse", "acme"), stub))) == 1
    assert len(stub.errors) == 1


@pytest.mark.parametrize("url_key,suffix", [("jobUrl", ""), ("applyUrl", "/application")])
def test_ashby_public_schema_without_id(make_fetcher, url_key, suffix):
    ident = "12345678-1234-1234-1234-123456789abc"
    row = dict(title="Security Intern", location="London", descriptionPlain="Security work",
               applyUrl=f"https://jobs.ashbyhq.com/acme/{ident}/application")
    row[url_key] = f"https://jobs.ashbyhq.com/acme/{ident}{suffix}"
    fetcher, _, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, json={"jobs": [row]})))
    assert next(iter_source(Source("Acme", "ashby", "acme"), fetcher))["source_id"] == ident


def test_ashby_unlisted_locations_compensation_deadline(make_fetcher):
    row = dict(id="one", title="Security Intern", location="London", descriptionHtml="<p>Requirements</p><ul><li>Python</li></ul><p>Preferred</p><li>Linux</li>",
               secondaryLocations=[{"location": "Dubai, UAE"}], allLocations=["Abu Dhabi, UAE"],
               compensation={"summaryComponents": [{"compensationType": "Salary", "minValue": 5000, "currencyCode": "AED"}]},
               applicationDeadline="2026-12-01T10:00:00Z", applyUrl="https://example.com/apply")
    fetcher, _, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, json={"jobs": [{"isListed": False}, row]})))
    jobs = list(iter_source(Source("Acme", "ashby", "acme"), fetcher))
    assert len(jobs) == 1
    assert jobs[0]["location"] == "London; Dubai, UAE; Abu Dhabi, UAE"
    assert jobs[0]["description"].startswith("Requirements\nPython\nPreferred\nLinux\nCompensation:")
    assert '"Salary"' in jobs[0]["description"]
    assert "5000" in jobs[0]["description"]
    assert "AED" in jobs[0]["description"]
    assert jobs[0]["deadline"] == datetime(2026, 12, 1, 10)
    assert fetcher.errors == []


def test_smartrecruiters_large_board_only_reads_relevant_details(make_fetcher):
    def route(request):
        if request.url.path.endswith("/postings"):
            offset = int(request.url.params["offset"])
            rows = [dict(id=str(i), name="Senior Manufacturing Engineer") for i in range(offset, min(offset + 100, 5068))]
            if offset == 0:
                rows[0] = dict(id="entry", name="Cybersecurity Intern")
                rows[1] = dict(id="senior", name="Senior Security Engineer")
            return httpx.Response(200, json={"content": rows, "totalFound": 5068})
        assert request.url.path.endswith("/entry"), "unrelated posting detail fetched"
        return httpx.Response(200, json=dict(name="Cybersecurity Intern", location={}, applyUrl="https://example.com/entry",
                                            jobAd={"sections": {"jobDescription": {"text": "Security work"}}}))
    fetcher, calls, _ = make_fetcher(with_robots(route))
    jobs = list(iter_source(Source("Bosch", "smartrecruiters", "BoschGroup"), fetcher))
    assert len(jobs) == 1
    assert len(calls) == 53  # robots + 51 listing pages + one relevant detail
    assert sum("/postings/" in r.url.path for r, _ in calls) == 1


def test_deadline_invalid_item_reported_independently(make_fetcher):
    fetcher, _, _ = make_fetcher(with_robots(lambda _: httpx.Response(200, json={"jobs": [gh(1, deadline="not-a-date"), gh(2, validThrough="2026-12-31")]})))
    jobs = list(iter_source(Source("Acme", "greenhouse", "acme"), fetcher))
    assert len(jobs) == 1
    assert jobs[0]["deadline"] == datetime(2026, 12, 31)
    assert "deadline" in fetcher.errors[0]["error"]


def test_plain_preserves_sections_and_drops_active_content():
    assert discovery.plain("<h2>Requirements</h2><ul><li>Python &amp; Linux</li><li>Networking</li></ul><h2>Preferred</h2><p>Cloud <b>security</b></p><style>bad</style><script>bad()</script>") == "Requirements\nPython & Linux\nNetworking\nPreferred\nCloud security"


@pytest.mark.parametrize('failure_stage', ['robots', 'board'])
def test_ashby_401_diagnostics_stage_without_url_or_token(make_fetcher, failure_stage):
    def route(request):
        if request.url.path == '/robots.txt':
            return httpx.Response(401 if failure_stage == 'robots' else 404)
        return httpx.Response(401)
    fetcher, calls, _ = make_fetcher(route)
    with pytest.raises(DiscoveryError) as error:
        list(iter_source(Source('Private', 'ashby', 'private-board-name'), fetcher))
    assert f'[{failure_stage}]: HTTP 401' in str(error.value)
    assert 'private-board-name' not in str(error.value)
    assert len(calls) == (1 if failure_stage == 'robots' else 2)


def test_smartrecruiters_adjacent_and_programme_details(make_fetcher, session):
    from internship_agent.matching import evaluate_job
    from internship_agent.dedup import add_job
    titles = ['IT Support Intern', 'Data Analyst Intern', 'Graduate Programme',
              'Information Security Analyst', 'Mechanical Engineering Intern', 'Physical Security Officer Intern',
              'Make It Happen Intern', 'Senior Cybersecurity Analyst']
    def route(request):
        if request.url.path.endswith('/postings'):
            return httpx.Response(200, json={'content': [dict(id=str(i), name=t) for i, t in enumerate(titles)]})
        title = titles[int(request.url.path.rsplit('/', 1)[1])]
        return httpx.Response(200, json=dict(name=title, location={'city': 'Dubai', 'country': 'UAE'},
            applyUrl='https://example.com/' + request.url.path.rsplit('/', 1)[1],
            jobAd={'sections': {'jobDescription': {'text': 'Paid role. Visa sponsorship available. No experience required. Technology department.'}}}))
    fetcher, calls, _ = make_fetcher(with_robots(route))
    rows = list(iter_source(Source('Example', 'smartrecruiters', 'example'), fetcher))
    assert len(rows) == 4
    assert len(calls) == 6  # robots, listing, four relevant details
    for row in rows:
        job, _ = add_job(session, **row)
        assert evaluate_job(session, job).eligibility == 'eligible'


def test_retained_dedup_content_is_not_refreshed_by_rescore(session):
    from internship_agent.dedup import add_job
    from internship_agent.matching import evaluate_job
    fields = dict(company='Example', title='Cybersecurity Intern', location='Dubai',
        apply_url='https://example.com/one', source='manual', source_id='one',
        description='Paid role. Visa sponsorship available.')
    first, created = add_job(session, **fields)
    assert created
    duplicate, created = add_job(session, **{**fields, 'apply_url':'https://example.com/two',
        'source_id':'two', 'description':'Unpaid role. Minimum 3 years experience required.'})
    assert not created and duplicate.id == first.id
    assert duplicate.description == fields['description']
    assert evaluate_job(session, duplicate).eligibility == 'eligible'  # Re-score uses stored JD, not live availability.
