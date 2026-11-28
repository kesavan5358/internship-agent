import hashlib
from pathlib import Path
import shutil
import stat
import subprocess
from types import SimpleNamespace
from zipfile import ZipFile
import xml.etree.ElementTree as ET

from docx import Document
import pdfplumber
import pytest

from internship_agent import rendering
from internship_agent.rendering import RenderError, convert_pdf, render_docx, safe_slug, sha256_file

CONTACT = dict(name='Ada Example', email='ada@example.test', phone='+968 12345678',
               linkedin='https://linkedin.com/in/ada', location='Muscat, Oman')
CV = {'summary': {'text': 'Security student & researcher.'}, 'sections': [
    {'kind': 'education', 'items': [{'text': 'BSc Computing'}]},
    {'kind': 'skills', 'items': [{'text': 'Python, Linux'}]},
    {'kind': 'projects', 'items': [{'text': 'Built a scanner\nMeasured results.', 'ignored': 'not rendered'}]},
    {'kind': 'certifications', 'items': [{'text': 'Security certification'}]},
    {'kind': 'experience', 'items': [{'text': 'Research intern'}]},
    {'kind': 'achievements', 'items': [{'text': 'First prize'}]},
]}


def test_cv_xml_and_order(tmp_path):
    path = render_docx('cv', CV, CONTACT, tmp_path / 'cv.docx')
    with ZipFile(path) as archive:
        xml = ET.fromstring(archive.read('word/document.xml'))
        rels = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        assert not xml.findall('.//w:tbl', ns)
        assert not xml.findall('.//w:txbxContent', ns)
        assert not any(name.startswith(('word/header', 'word/footer')) for name in archive.namelist())
        text = '\n'.join(node.text or '' for node in xml.findall('.//w:t', ns))
    for key, value in CONTACT.items():
        if key == 'linkedin':
            assert 'LinkedIn' in text
            assert any(rel.get('Target') == value for rel in rels)
        else:
            assert value in text
    expected = [
        'Professional Summary', CV['summary']['text'],
        'Education', 'BSc Computing',
        'Experience', 'Research intern',
        'Certifications', 'Security certification',
        'Skills', 'Python, Linux',
        'Projects', 'Built a scanner',
        'Achievements', 'First prize',
    ]
    offsets = [text.index(value) for value in expected]
    assert offsets == sorted(offsets)
    doc = Document(path)
    assert doc.styles['Normal'].font.name == 'Noto Sans'
    assert doc.styles['Normal'].font.size.pt == 10
    assert next(p for p in doc.paragraphs if p.text.startswith('Built')).style.name == 'List Bullet'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_cover_letter_and_no_summary(tmp_path):
    payload = {'salutation': 'Dear Hiring Team,', 'closing': 'Kind regards,',
               'paragraphs': [{'text': 'First paragraph.'}, {'text': 'Second paragraph.'}]}
    path = render_docx('cover_letter', payload, CONTACT, tmp_path / 'letter.docx', company='Example Co', role='Intern')
    text = [p.text for p in Document(path).paragraphs]
    assert text[2:] == ['Example Co', 'Intern', 'Dear Hiring Team,', 'First paragraph.', 'Second paragraph.', 'Kind regards,', CONTACT['name']]
    path = render_docx('cv', {'summary': None, 'sections': []}, CONTACT, path)
    assert 'Summary' not in [p.text for p in Document(path).paragraphs]


@pytest.mark.parametrize('payload,kind', [({}, 'other'), ({'sections': [{'kind': 'unknown', 'items': []}]}, 'cv'), ({'paragraphs': [{'text': 4}]}, 'cover_letter')])
def test_render_errors_preserve_target(tmp_path, payload, kind):
    path = tmp_path / 'existing.docx'
    path.write_bytes(b'original')
    with pytest.raises(RenderError):
        render_docx(kind, payload, CONTACT, path)
    assert path.read_bytes() == b'original'


def test_helpers(tmp_path):
    assert safe_slug('../../A / B\\C!') == 'a-b-c'
    assert safe_slug('école') == 'ecole'
    assert safe_slug('...') == 'unnamed'
    assert len(safe_slug('a' * 100)) == 64
    path = tmp_path / 'data'
    path.write_bytes(b'abc')
    assert sha256_file(path) == hashlib.sha256(b'abc').hexdigest()


@pytest.mark.parametrize('failure', ['exit', 'missing', 'invalid', 'timeout', 'oserror'])
def test_conversion_failures(tmp_path, monkeypatch, failure):
    source = tmp_path / 'input.docx'
    source.write_bytes(b'input')
    target = tmp_path / 'result.pdf'
    target.write_bytes(b'original')
    monkeypatch.setattr(rendering.shutil, 'which', lambda _: '/usr/bin/soffice')

    def run(argv, **kwargs):
        assert isinstance(argv, list)
        assert 'shell' not in kwargs
        assert kwargs['timeout'] == 3
        if failure == 'timeout':
            raise subprocess.TimeoutExpired(argv, 3)
        if failure == 'oserror':
            raise OSError('cannot execute')
        output = Path(argv[argv.index('--outdir') + 1]) / 'document.pdf'
        if failure == 'invalid':
            output.write_bytes(b'not pdf')
        return SimpleNamespace(returncode=1 if failure == 'exit' else 0)

    monkeypatch.setattr(rendering.subprocess, 'run', run)
    with pytest.raises(RenderError):
        convert_pdf(source, target, timeout=3)
    assert target.read_bytes() == b'original'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['input.docx', 'result.pdf']


def test_isolated_profiles_and_private_atomic_output(tmp_path, monkeypatch):
    source = tmp_path / '-odd name.docx'
    source.write_bytes(b'input')
    unrelated = tmp_path / '-odd name.pdf'
    unrelated.write_bytes(b'keep')
    profiles = []
    monkeypatch.setattr(rendering.shutil, 'which', lambda _: '/usr/bin/soffice')

    def run(argv, **kwargs):
        profiles.append(argv[1])
        assert argv[1].startswith('-env:UserInstallation=file://')
        output = Path(argv[argv.index('--outdir') + 1])
        assert output.parent != tmp_path
        (output / 'document.pdf').write_bytes(b'%PDF-1.7\nexample')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(rendering.subprocess, 'run', run)
    for _ in range(2):
        target = convert_pdf(source, tmp_path / 'chosen.pdf')
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert profiles[0] != profiles[1]
    assert unrelated.read_bytes() == b'keep'
    with pytest.raises(RenderError, match='differ'):
        convert_pdf(source, source)


def test_missing_converter_and_source(tmp_path, monkeypatch):
    source = tmp_path / 'input.docx'
    with pytest.raises(RenderError, match='source'):
        convert_pdf(source, tmp_path / 'out.pdf')
    source.touch()
    monkeypatch.setattr(rendering.shutil, 'which', lambda _: None)
    with pytest.raises(RenderError, match='not found'):
        convert_pdf(source, tmp_path / 'out.pdf')


@pytest.mark.skipif(shutil.which('soffice') is None, reason='LibreOffice not installed')
@pytest.mark.parametrize('kind', ['cv', 'cover_letter'])
def test_real_pdf_text(tmp_path, kind):
    payload = CV if kind == 'cv' else {'paragraphs': [{'text': 'I build security tools.'}],
                                      'salutation': 'Dear Hiring Team,', 'closing': 'Kind regards,'}
    source = render_docx(kind, payload, CONTACT, tmp_path / 'source.docx')
    target = convert_pdf(source, tmp_path / 'final.pdf')
    with pdfplumber.open(target) as pdf:
        text = '\n'.join(page.extract_text() or '' for page in pdf.pages)
    for key, value in CONTACT.items():
        if kind == 'cv' and key == 'linkedin':
            assert 'LinkedIn' in text
        else:
            assert value in text
    expected = ['Professional Summary', 'Education', 'Experience', 'Certifications', 'Skills', 'Projects', 'Achievements'] if kind == 'cv' else ['Dear Hiring Team,', 'I build security tools.', 'Kind regards,']
    offsets = [text.index(value) for value in expected]
    assert offsets == sorted(offsets)
