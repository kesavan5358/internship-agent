"""Compact skill rendering with synthetic data and a real PDF conversion."""

import shutil

from docx import Document
import pdfplumber
import pytest

from internship_agent.rendering import convert_pdf, render_docx


SKILLS = [
    'Python', 'C++', 'C#', 'SQL', 'Linux', 'Windows', 'Bash', 'PowerShell',
    'Git', 'Docker', 'Kubernetes', 'AWS', 'Azure', 'TCP/IP', 'DNS', 'HTTP',
    'Wireshark', 'Nmap', 'Burp Suite', 'Metasploit', 'Splunk', 'Snort',
    'Suricata', 'OWASP', 'ISO 27001', 'Risk assessment', 'Incident response',
    'Threat modeling', 'Vulnerability analysis', 'Technical writing',
]
CONTACT = {
    'name': 'Taylor Synthetic', 'email': 'taylor@example.test',
    'phone': '+971 50 111 2222', 'location': 'Example City',
}
CV = {
    'summary': {'text': 'Curious security student with experience analyzing systems, '
                'documenting findings, and collaborating on practical projects.'},
    'sections': [
        {'kind': 'education', 'items': [
            {'text': 'Bachelor of Computing, Example University, expected 2027. '
                     'Coursework includes networking, software engineering, and security.'},
        ]},
        {'kind': 'skills', 'items': [{'text': skill} for skill in SKILLS]},
        {'kind': 'projects', 'items': [
            {'text': 'Built a network monitoring tool that processes synthetic traffic '
                     'and presents useful summaries for investigation and review.'},
            {'text': 'Created a security checklist and documented testing steps for '
                     'a sample web application with a small student team.'},
            {'text': 'Analyzed example logs to identify unusual activity and prepared '
                     'a concise report explaining the evidence and recommendations.'},
        ]},
    ],
}


def test_skills_are_compact_and_preserve_exact_text(tmp_path):
    path = render_docx('cv', CV, CONTACT, tmp_path / 'cv.docx')
    doc = Document(path)
    paragraphs = [paragraph.text for paragraph in doc.paragraphs]
    skills_index = paragraphs.index('Skills')
    assert paragraphs[skills_index + 1] == ', '.join(SKILLS)
    assert paragraphs[skills_index + 2] == 'Projects'
    assert doc.styles['Normal'].font.name == 'Noto Sans'
    assert doc.styles['Normal'].font.size.pt == 10


@pytest.mark.skipif(shutil.which('soffice') is None, reason='LibreOffice not installed')
def test_thirty_skills_fit_one_page_and_survive_pdf_extraction(tmp_path):
    docx = render_docx('cv', CV, CONTACT, tmp_path / 'cv.docx')
    pdf_path = convert_pdf(docx, tmp_path / 'cv.pdf')
    with pdfplumber.open(pdf_path) as pdf:
        assert len(pdf.pages) == 1
        text = ' '.join((pdf.pages[0].extract_text() or '').split())
    expected = [*CONTACT.values(), 'Professional Summary', CV['summary']['text'], 'Education',
                'Bachelor of Computing, Example University, expected. Coursework includes networking, software engineering, and security.',
                'Skills', *SKILLS,
                'Projects', *(item['text'] for item in CV['sections'][2]['items'])]
    position = 0
    for value in expected:
        position = text.index(value, position) + len(value)
