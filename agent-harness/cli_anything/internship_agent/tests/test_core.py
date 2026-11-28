import json

import click.testing
import httpx
import pytest

from cli_anything.internship_agent.internship_agent_cli import cli
from cli_anything.internship_agent.utils.internship_agent_backend import Backend, BackendError, validate_url


@pytest.mark.parametrize('url', ['http://127.0.0.1:8000', 'http://localhost:8000/', 'http://[::1]:8000', 'http://127.1.2.3'])
def test_loopback(url):
    assert validate_url(url) == url.rstrip('/')


@pytest.mark.parametrize('url', ['https://localhost', 'http://example.com', 'http://127.0.0.1.evil.test', 'http://user:pass@localhost', 'http://localhost/api', 'http://localhost?token=x', 'http://localhost#x', 'file:///tmp/x', 'http://0.0.0.0', 'http://192.168.1.1', 'http://localhost:bad', 'http://localhost:'])
def test_reject_destination(url):
    with pytest.raises(BackendError):
        validate_url(url)


@pytest.fixture
def harness(tmp_path):
    token = tmp_path / '.session_token'
    token.write_text('secret-never-print')
    seen = []
    def handler(request):
        seen.append(request)
        assert request.headers['x-session-token'] == 'secret-never-print'
        return httpx.Response(202, json={'queued': True, 'task_id': 9})
    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = Backend('http://127.0.0.1:8000', token, client)
    yield backend, seen, tmp_path
    client.close()


@pytest.mark.parametrize('args,method,path,body', [
    (['jobs', 'list', '--company', 'Acme', '--limit', '2'], 'GET', '/api/jobs', None),
    (['match', 'evaluate', '2', '--explain'], 'POST', '/api/jobs/2/evaluate', {'explain': True, 'settings': {}}),
    (['docs', 'generate', '2', '--kind', 'cv'], 'POST', '/api/jobs/2/documents', {'kind': 'cv'}),
    (['docs', 'list', '2'], 'GET', '/api/jobs/2/documents', None),
    (['docs', 'resume', '3'], 'POST', '/api/documents/3/resume', None),
    (['docs', 'get', '3'], 'GET', '/api/documents/3', None),
    (['tasks', 'list'], 'GET', '/api/ai/tasks', None),
    (['sources'], 'GET', '/api/discovery/sources', None),
    (['scan', '--source', 'demo'], 'POST', '/api/discovery/scan', {'sources': ['demo']}),
])
def test_commands(harness, args, method, path, body):
    backend, seen, _ = harness
    result = click.testing.CliRunner().invoke(cli, args + ['--json'], obj={'backend': backend, 'json': True})
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {'queued': True, 'task_id': 9}
    request = seen[0]
    assert (request.method, request.url.path) == (method, path)
    if body is not None:
        assert json.loads(request.content) == body
    if args[:2] == ['jobs', 'list']:
        assert request.url.params['company'] == 'Acme'
        assert request.url.params['limit'] == '2'


@pytest.mark.parametrize('group,path,expected', [
    (['jobs', 'add'], '/api/jobs', {'company': 'Example'}),
    (['tasks', 'submit', '4'], '/api/ai/tasks/4/submit', {'output': {'company': 'Example'}}),
])
def test_input_objects(harness, group, path, expected):
    backend, seen, tmp = harness
    file = tmp / 'input.json'
    file.write_text('{"company":"Example"}')
    result = click.testing.CliRunner().invoke(cli, group + ['--input', str(file)], obj={'backend': backend, 'json': True})
    assert result.exit_code == 0
    assert seen[0].url.path == path
    assert json.loads(seen[0].content) == expected


@pytest.mark.parametrize('status', [302, 403, 404, 409, 422, 500])
def test_safe_errors(tmp_path, status):
    token = tmp_path / 'token'
    token.write_text('secret-never-print')
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, text='secret-never-print'))) as client:
        backend = Backend('http://localhost', token, client)
        result = click.testing.CliRunner().invoke(cli, ['--json', 'sources'], obj={'backend': backend, 'json': True})
    assert result.exit_code == 1
    assert str(status) in json.loads(result.output)['error']
    assert 'secret-never-print' not in result.output


def test_health_without_token(tmp_path):
    def handler(request):
        assert 'x-session-token' not in request.headers
        return httpx.Response(200, json={'status': 'ok'})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert Backend('http://localhost', tmp_path/'absent', client).request('GET', '/health') == {'status': 'ok'}


def test_missing_token(tmp_path):
    backend = Backend('http://localhost', tmp_path/'absent')
    try:
        with pytest.raises(BackendError, match='token'):
            backend.request('GET', '/api/jobs')
    finally:
        backend.close()


def test_dry_run_no_network(tmp_path):
    def forbidden(request):
        pytest.fail('dry run attempted network')
    with httpx.Client(transport=httpx.MockTransport(forbidden)) as client:
        backend = Backend('http://localhost', tmp_path/'absent', client, dry_run=True)
        assert backend.request('POST', '/api/jobs', body={'x': 1})['dry_run'] is True


@pytest.mark.parametrize('content', ['[]', 'null', '{broken'])
def test_invalid_input(harness, content):
    backend, seen, tmp = harness
    path = tmp/'bad.json'
    path.write_text(content)
    result = click.testing.CliRunner().invoke(cli, ['--json', 'jobs', 'add', '--input', str(path)], obj={'backend': backend, 'json': True})
    assert result.exit_code == 1
    assert 'error' in json.loads(result.output)
    assert not seen


def test_transport_error(tmp_path):
    def handler(request):
        raise httpx.ConnectError('secret', request=request)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        backend = Backend('http://localhost', client=client)
        with pytest.raises(BackendError, match='connection failed'):
            backend.request('GET', '/health')


def test_invalid_response_json():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text='oops'))) as client:
        with pytest.raises(BackendError, match='invalid JSON'):
            Backend('http://localhost', client=client).request('GET', '/health')
