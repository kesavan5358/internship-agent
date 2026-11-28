import io
import json
import os
import shutil
import subprocess
import sys
import zipfile

from click.testing import CliRunner
import httpx
import pytest

from cli_anything.internship_agent.core.operations import download
from cli_anything.internship_agent.internship_agent_cli import cli
from cli_anything.internship_agent.utils.internship_agent_backend import Backend, BackendError


def _resolve_cli(name):
    path = shutil.which(name)
    if path:
        print(f'[_resolve_cli] Using installed command: {path}')
        return [path]
    if os.environ.get('CLI_ANYTHING_FORCE_INSTALLED') == '1':
        raise RuntimeError(f'{name} not found in PATH; pip install -e .')
    return [sys.executable, '-m', 'cli_anything.internship_agent']


@pytest.mark.parametrize('format', ['pdf', 'docx'])
def test_download_real_file(tmp_path, format):
    data = b'%PDF-1.7\nfixture\n%%EOF'
    if format == 'docx':
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
            archive.writestr('word/document.xml', '<document/>')
        data = stream.getvalue()
    token = tmp_path/'token'
    token.write_text('test-token')
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=data))) as client:
        backend = Backend('http://localhost', token, client)
        output = tmp_path/f'document.{format}'
        result = download(backend, 3, format, output)
        assert output.read_bytes() == data
        assert result['bytes'] == len(data)
        print(f'Artifact: {output} ({len(data)} bytes)')
        with pytest.raises(BackendError, match='Cannot create'):
            download(backend, 3, format, output)
        assert output.read_bytes() == data


@pytest.mark.parametrize('format', ['pdf', 'docx'])
def test_invalid_download(tmp_path, format):
    token = tmp_path/'token'
    token.write_text('test-token')
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b'<html>error</html>'))) as client:
        backend = Backend('http://localhost', token, client)
        with pytest.raises(BackendError, match='format'):
            download(backend, 1, format, tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


def test_repl_shared_backend():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'status': 'ok'}))) as client:
        backend = Backend('http://localhost', client=client)
        result = CliRunner().invoke(cli, ['--json'], input='health\ninvalid-command\nhealth\nquit\n', obj={'backend': backend, 'json': True})
    assert result.exit_code == 0
    lines = [json.loads(line) for line in result.output.splitlines()]
    assert lines[0] == lines[-1] == {'status': 'ok'}
    assert 'error' in lines[1]


class TestCLISubprocess:
    def run_cli(self, args, **kwargs):
        return subprocess.run(_resolve_cli('cli-anything-internship-agent') + args, capture_output=True, text=True, **kwargs)

    def test_help(self):
        result = self.run_cli(['--help'])
        assert result.returncode == 0
        assert 'docs' in result.stdout

    def test_dry_run(self, tmp_path):
        path = tmp_path/'job.json'
        path.write_text('{"company":"Example"}')
        result = self.run_cli(['--dry-run', 'jobs', 'add', '--input', str(path), '--json'])
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)['path'] == '/api/jobs'

    def test_json_error(self):
        result = self.run_cli(['--url', 'http://example.com', '--json', 'health'])
        assert result.returncode == 1
        assert 'error' in json.loads(result.stdout)

    def test_repl(self):
        result = self.run_cli(['--json', '--dry-run'], input='scan --source fixture\nquit\n')
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)['body'] == {'sources': ['fixture']}
