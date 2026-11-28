"""Independent, single-column document rendering and isolated PDF conversion."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unicodedata

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


class RenderError(RuntimeError):
    """A document could not be rendered or converted safely."""


_LABELS = {
    'education': 'Education',
    'experience': 'Experience',
    'certifications': 'Certifications',
    'skills': 'Skills',
    'projects': 'Projects',
    'achievements': 'Achievements',
    'languages': 'Languages',
}

_CV_SECTION_ORDER = (
    'education',
    'experience',
    'certifications',
    'skills',
    'projects',
    'achievements',
    'languages',
)

_MONTH_RE = (
    r'(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|'
    r'Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)'
)
_DATE_ATOM_RE = (
    rf'(?:\b(?:19|20)\d{{2}}-\d{{1,2}}-\d{{1,2}}\b'
    rf'|\b\d{{1,2}}/\d{{1,2}}/(?:19|20)\d{{2}}\b'
    rf'|\b{_MONTH_RE}\s*,?\s*(?:19|20)\d{{2}}\b'
    rf'|\b(?:19|20)\d{{2}}\b)'
)
_DATE_PREP_RE = r'(?:(?:,\s*)?\b(?:in|on|since|from|during|by|until|of)\b\s+)?'
_DATE_RANGE_RE = re.compile(
    rf'{_DATE_PREP_RE}{_DATE_ATOM_RE}(?:\s*(?:-|–|—|\bto\b)\s*{_DATE_ATOM_RE})*',
    re.IGNORECASE,
)


def _strip_dates(text: str) -> str:
    """Remove date tokens and date ranges from CV text while preserving status words."""
    cleaned_lines = []
    for raw_line in text.splitlines():
        line = _DATE_RANGE_RE.sub('', raw_line)
        if line != raw_line:
            line = re.sub(r'([(\[])\s*(?:[-–—,/|]+|\bto\b)\s*', r'\1', line, flags=re.IGNORECASE)
            line = re.sub(r'\s*(?:[-–—,/|]+|\bto\b)\s*([)\]])', r'\1', line, flags=re.IGNORECASE)
            line = re.sub(r'^(?:[,;\s\-–—|/]+|\bto\b\s+)+', '', line, flags=re.IGNORECASE)
            line = re.sub(r'(?:[,;\s\-–—|/]+|\s+\bto\b)+$', '', line, flags=re.IGNORECASE)
        line = re.sub(r'\(\s*[-–—,/|]*\s*\)', '', line)
        line = re.sub(r'\[\s*[-–—,/|]*\s*\]', '', line)
        line = re.sub(r'[ \t]{2,}', ' ', line)
        line = re.sub(r'\s+([.,;:])', r'\1', line)
        line = re.sub(r',(\s*,)+', ',', line)
        line = re.sub(r'(\s*[-–—]\s*){2,}', ' – ', line)
        line = re.sub(r'^[,;\s\-–—|/]+', '', line)
        line = re.sub(r'[,;\s\-–—|/]+$', '', line)
        line = line.strip()
        if line:
            cleaned_lines.append(line)
    return '\n'.join(cleaned_lines)


def _add_hyperlink(paragraph, url: str, label: str) -> None:
    href = url if url.startswith(('http://', 'https://')) else f'https://{url}'
    r_id = paragraph.part.relate_to(href, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    hyperlink = OxmlElement('w:hyperlink')
    hyperlink.set(qn('r:id'), r_id)
    run_el = OxmlElement('w:r')
    r_pr = OxmlElement('w:rPr')
    r_fonts = OxmlElement('w:rFonts')
    r_fonts.set(qn('w:ascii'), 'Noto Sans')
    r_fonts.set(qn('w:hAnsi'), 'Noto Sans')
    r_pr.append(r_fonts)
    sz = OxmlElement('w:sz')
    sz.set(qn('w:val'), '18')
    r_pr.append(sz)
    color = OxmlElement('w:color')
    color.set(qn('w:val'), '2B6CB0')
    r_pr.append(color)
    run_el.append(r_pr)
    t = OxmlElement('w:t')
    t.text = label
    run_el.append(t)
    hyperlink.append(run_el)
    paragraph._p.append(hyperlink)


def _add_cv_heading(doc: Document, title: str) -> None:
    p = doc.add_paragraph(style='Heading 1')
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title)
    run.bold = False
    run.font.name = 'Noto Sans'
    run.font.size = Pt(13)
    run.font.color.rgb = RGBColor(0x22, 0x22, 0x22)
    p_pr = p._p.get_or_add_pPr()
    p_bdr = OxmlElement('w:pBdr')
    bottom = OxmlElement('w:bottom')
    bottom.set(qn('w:val'), 'single')
    bottom.set(qn('w:sz'), '8')
    bottom.set(qn('w:space'), '2')
    bottom.set(qn('w:color'), '222222')
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _add_cv_contact_block(doc: Document, contact: dict) -> None:
    if contact.get('name'):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(2)
        run = p.add_run(_text(contact['name']))
        run.bold = True
        run.font.name = 'Noto Sans'
        run.font.size = Pt(22)
        run.font.color.rgb = RGBColor(0x00, 0x00, 0x00)

    parts: list[tuple[str, str]] = []
    for key in ('email', 'phone', 'location', 'linkedin'):
        val = contact.get(key)
        if val:
            parts.append((key, _text(val)))
    if not parts:
        return

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(6)
    for idx, (key, val) in enumerate(parts):
        if idx > 0:
            sep = p.add_run('  ·  ')
            sep.font.name = 'Noto Sans'
            sep.font.size = Pt(9)
            sep.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
        if key == 'linkedin':
            _add_hyperlink(p, val, 'LinkedIn')
        else:
            run = p.add_run(val)
            run.font.name = 'Noto Sans'
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)


def _render_cv_item(doc: Document, section_kind: str, item: dict) -> None:
    raw_title = item.get('title')
    title = _strip_dates(_text(raw_title)) if raw_title is not None else ''
    text = _strip_dates(_text(item['text']))
    if not title and not text:
        return

    if section_kind in ('education', 'experience', 'certifications', 'projects') and title:
        title_p = doc.add_paragraph()
        title_p.paragraph_format.space_after = Pt(1)
        title_p.paragraph_format.keep_with_next = True
        title_p.add_run(title).bold = True

        if section_kind == 'education':
            if text:
                edu_p = doc.add_paragraph()
                edu_p.paragraph_format.space_after = Pt(3)
                edu_p.add_run(text).italic = True
        elif section_kind in ('projects', 'experience'):
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                bullet_p = doc.add_paragraph(style='List Bullet')
                bullet_p.paragraph_format.space_after = Pt(2)
                match = re.match(r'^([^:\n]{1,40}:)(.*)$', line)
                if match:
                    bullet_p.add_run(match.group(1)).bold = True
                    if match.group(2):
                        bullet_p.add_run(match.group(2))
                else:
                    bullet_p.add_run(line)
        else:
            if text and text.lower() != title.lower():
                cert_p = doc.add_paragraph(text)
                cert_p.paragraph_format.space_after = Pt(2)
    else:
        if text:
            doc.add_paragraph(text, style='List Bullet' if section_kind == 'projects' else None)


def safe_slug(value: str) -> str:
    """Return a short filename component, never a path."""
    value = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', '-', value.lower()).strip('-')[:64].rstrip('-') or 'unnamed'


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise RenderError('Document text must be a string')
    return value


def render_docx(kind, payload, contact, path, *, company='', role='') -> Path:
    """Render verified contact fields and payload text, preserving section order.

    Only ``cv`` and ``cover_letter`` are supported. The requested destination is
    atomically replaced after a complete, private staging file has been written.
    """
    if kind not in ('cv', 'cover_letter'):
        raise RenderError(f'Unsupported document kind: {kind}')
    target = Path(path)
    try:
        doc = Document()
        section = doc.sections[0]
        if kind == 'cv':
            section.top_margin = section.bottom_margin = Inches(0.6)
            section.left_margin = section.right_margin = Inches(0.6)
            for style_name in ('Normal', 'Title', 'Heading 1', 'Heading 2', 'List Bullet'):
                style = doc.styles[style_name]
                style.font.name = 'Noto Sans'
                style.font.size = Pt(10)
                style.font.color.rgb = RGBColor(0x00, 0x00, 0x00)
            normal = doc.styles['Normal'].paragraph_format
            normal.space_after = Pt(3)
            normal.line_spacing = 1.08
            _add_cv_contact_block(doc, contact)

            summary = payload.get('summary')
            if summary is not None:
                summary_text = _strip_dates(_text(summary['text']))
                if summary_text:
                    _add_cv_heading(doc, 'Professional Summary')
                    doc.add_paragraph(summary_text)

            sections_by_kind = {}
            for section_payload in payload['sections']:
                section_kind = section_payload['kind']
                if section_kind not in _LABELS:
                    raise RenderError(f'Unsupported CV section: {section_kind}')
                sections_by_kind[section_kind] = section_payload['items']

            for section_kind in _CV_SECTION_ORDER:
                items = sections_by_kind.get(section_kind)
                if not items:
                    continue
                if section_kind in ('skills', 'languages'):
                    joined_items = [t for t in (_strip_dates(_text(item['text'])) for item in items) if t]
                    if not joined_items:
                        continue
                    _add_cv_heading(doc, _LABELS[section_kind])
                    doc.add_paragraph(', '.join(joined_items))
                    continue
                renderable = [
                    item for item in items
                    if _strip_dates(_text(item['text']))
                    or (item.get('title') is not None and _strip_dates(_text(item['title'])))
                ]
                if not renderable:
                    continue
                _add_cv_heading(doc, _LABELS[section_kind])
                for item in renderable:
                    _render_cv_item(doc, section_kind, item)
        else:
            section.top_margin = section.bottom_margin = Inches(0.7)
            section.left_margin = section.right_margin = Inches(0.75)
            for style_name in ('Normal', 'Title', 'Heading 1', 'Heading 2', 'List Bullet'):
                style = doc.styles[style_name]
                style.font.name = 'Arial'
                style.font.size = Pt(11)
            normal = doc.styles['Normal'].paragraph_format
            normal.space_after = Pt(6)
            normal.line_spacing = 1.08
            if contact.get('name'):
                p = doc.add_paragraph()
                p.add_run(_text(contact['name'])).bold = True
            fields = [_text(contact[key]) for key in ('email', 'phone', 'linkedin', 'location') if contact.get(key)]
            if fields:
                doc.add_paragraph(' | '.join(fields))
            if company:
                doc.add_paragraph(_text(company))
            if role:
                doc.add_paragraph(_text(role))
            doc.add_paragraph(_text(payload.get('salutation', 'Dear Hiring Team,')))
            for paragraph in payload['paragraphs']:
                doc.add_paragraph(_text(paragraph['text']))
            doc.add_paragraph(_text(payload.get('closing', 'Kind regards,')))
            if contact.get('name'):
                doc.add_paragraph(contact['name'])
        with TemporaryDirectory(prefix='.render-', dir=target.parent) as staging:
            staged = Path(staging) / 'document.docx'
            doc.save(staged)
            staged.chmod(0o600)
            os.replace(staged, target)
        return target
    except RenderError:
        raise
    except Exception as exc:
        raise RenderError(f'DOCX rendering failed: {exc}') from exc


def convert_pdf(docx_path, pdf_path, *, timeout=90) -> Path:
    """Convert using a private LibreOffice profile and output directory.

    LibreOffice never sees the requested output directory, so existing files
    beside the destination cannot be overwritten by its filename selection.
    """
    source, target = Path(docx_path), Path(pdf_path)
    try:
        if source.resolve() == target.resolve():
            raise RenderError('PDF destination must differ from DOCX source')
        if not source.is_file():
            raise RenderError('DOCX source does not exist')
        executable = shutil.which('soffice')
        if executable is None:
            raise RenderError('LibreOffice soffice executable was not found')
        with TemporaryDirectory(prefix='.pdf-render-', dir=target.parent) as staging:
            root = Path(staging).resolve()
            profile = root / 'profile'
            output = root / 'output'
            output.mkdir()
            # A fixed staged input name also handles spaces, Unicode and option-like names.
            staged_source = root / 'document.docx'
            shutil.copyfile(source, staged_source)
            result = subprocess.run(
                [executable, f'-env:UserInstallation={profile.as_uri()}', '--headless',
                 '--convert-to', 'pdf', '--outdir', str(output), str(staged_source)],
                capture_output=True, timeout=timeout, check=False,
            )
            if result.returncode != 0:
                raise RenderError(f'LibreOffice conversion failed (exit {result.returncode})')
            converted = output / 'document.pdf'
            if not converted.is_file():
                raise RenderError('LibreOffice did not produce a PDF')
            with converted.open('rb') as stream:
                if stream.read(5) != b'%PDF-':
                    raise RenderError('LibreOffice output is not a valid PDF signature')
            converted.chmod(0o600)
            os.replace(converted, target)
        return target
    except RenderError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f'LibreOffice conversion timed out after {timeout} seconds') from exc
    except Exception as exc:
        raise RenderError(f'PDF conversion failed: {exc}') from exc
