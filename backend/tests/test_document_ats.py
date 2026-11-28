"""ATS structure and real conversion checks using only invented document text."""

import shutil
from zipfile import ZipFile
import xml.etree.ElementTree as ET

from docx import Document
import pdfplumber
import pytest

from internship_agent.rendering import convert_pdf, render_docx


CONTACT = {
    'name': 'Alex Synthetic',
    'email': 'alex@example.test',
    'phone': '+971 50 123 4567',
    'linkedin': 'https://linkedin.com/in/synthetic-ats',
    'location': 'Example City',
}
CLAIMS = [
    'Python, C++, C#, SQL, TCP/IP and ISO 27001.',
    'Processed 1,234 events in 2.5 seconds; detected 98.7% across 42 tests.',
    'Code: https://example.test/projects/scanner-v2?ref=cv&lang=cpp',
]


@pytest.fixture(params=['cv', 'cover_letter'])
def synthetic_docx(request, tmp_path):
    items = [{'text': text} for text in CLAIMS]
    payload = (
        {'summary': {'text': 'Synthetic security student.'}, 'sections': [
            {'kind': 'skills', 'items': items[:1]},
            {'kind': 'projects', 'items': items[1:]},
        ]}
        if request.param == 'cv' else {'paragraphs': items}
    )
    return request.param, render_docx(request.param, payload, CONTACT, tmp_path / 'synthetic.docx')


def test_docx_ats_structure_and_text(synthetic_docx):
    kind, docx_path = synthetic_docx
    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    with ZipFile(docx_path) as archive:
        root = ET.fromstring(archive.read('word/document.xml'))
        rels = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
        body = root.find('w:body', ns)
        assert body is not None
        assert not root.findall('.//w:tbl', ns)
        assert not root.findall('.//w:txbxContent', ns)
        assert not root.findall('.//w:drawing', ns)
        assert not any(name.startswith(('word/header', 'word/footer'))
                       for name in archive.namelist())
        for columns in root.findall('.//w:cols', ns):
            assert columns.get(f'{{{ns["w"]}}}num', '1') == '1'
            assert not columns.findall('w:col', ns)
        text = '\n'.join(node.text or '' for node in body.findall('.//w:t', ns))
    for key, value in CONTACT.items():
        if kind == 'cv' and key == 'linkedin':
            assert 'LinkedIn' in text
            assert any(rel.get('Target') == value for rel in rels)
        else:
            assert value in text
    for value in CLAIMS:
        assert value in text
    doc = Document(docx_path)
    assert doc.paragraphs[0].text == CONTACT['name']
    expected_font = 'Noto Sans' if kind == 'cv' else 'Arial'
    expected_size = 10 if kind == 'cv' else 11
    for paragraph in doc.paragraphs:
        assert paragraph.style.font.name == expected_font
        assert paragraph.style.font.size.pt == expected_size


@pytest.mark.skipif(shutil.which('soffice') is None, reason='LibreOffice not installed')
def test_real_pdf_ats_text_and_layout(synthetic_docx):
    kind, docx_path = synthetic_docx
    target = convert_pdf(docx_path, docx_path.with_suffix('.pdf'))
    with pdfplumber.open(target) as pdf:
        assert len(pdf.pages) == 1
        page = pdf.pages[0]
        text = page.extract_text() or ''
        for key, value in CONTACT.items():
            if kind == 'cv' and key == 'linkedin':
                assert 'LinkedIn' in text
            else:
                assert value in text
        for value in CLAIMS:
            assert value in text
        offsets = [text.index(value) for value in CLAIMS]
        assert offsets == sorted(offsets)
        assert text.index(CONTACT['email']) < offsets[0]
        assert page.chars
        # Font substitution is platform dependent; enforce readable rendered size.
        min_pt, max_pt = (9, 22) if kind == 'cv' else (10, 12)
        assert all(min_pt <= round(char['size'], 1) <= max_pt for char in page.chars)
        assert all(0 <= char['x0'] < char['x1'] <= page.width
                   and 0 <= char['top'] < char['bottom'] <= page.height
                   for char in page.chars)
        assert not page.find_tables()
