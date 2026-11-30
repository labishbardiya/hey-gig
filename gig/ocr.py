"""Create searchable PDFs from ordered camera JPEGs using local tools."""
import json
import math
import os
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_PAGES = 20
OCR_LANGUAGES = {'eng', 'hin', 'eng+hin'}
OCR_LAYOUTS = {'paragraph': '6', 'document': '3', 'sparse': '11'}


def ocria_page(image):
    """Run the optional local OCRia runtime on one image and return its page."""
    command = Path(os.getenv('GIG_OCRIA_LIT') or
                   '~/.local/share/hey-gig/ocria/bin/lit').expanduser()
    if not command.is_file():
        return None
    with TemporaryDirectory(prefix='gig-ocria-') as directory:
        path = Path(directory) / ('page.png' if image.startswith(b'\x89PNG') else 'page.jpg')
        path.write_bytes(image)
        try:
            result = subprocess.run(
                [str(command), 'parse', str(path), '--format', 'json', '--ocr-backend',
                 'ocria-nano', '--num-workers', '1', '--quiet'],
                check=True, capture_output=True, timeout=8,
            )
            pages = json.loads(result.stdout)['pages']
            return pages[0] if len(pages) == 1 and isinstance(pages[0], dict) else None
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            return None


def ocr_options(language, layout):
    if language not in OCR_LANGUAGES or layout not in OCR_LAYOUTS:
        raise ValueError('Choose a supported OCR language and layout.')
    if 'hin' in language:
        languages = subprocess.run(['tesseract', '--list-langs'], capture_output=True,
                                   check=True, timeout=5, text=True)
        if 'hin' not in languages.stdout.splitlines():
            raise ValueError('Install the Tesseract Hindi language pack on the Mac.')
    return ['-l', language, '--dpi', '150', '--psm', OCR_LAYOUTS[layout]]


def searchable_pdf(pages, *, language='eng', layout='paragraph'):
    """Keep the byte-only export interface for existing callers."""
    pdf, _ = searchable_document(pages, language=language, layout=layout)
    return pdf


def _ocria_pdf(jpeg, destination):
    """Overlay OCRia's line boxes on the matching page image."""
    page = ocria_page(jpeg)
    if not page:
        return None
    from reportlab import __file__ as reportlab_path
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    font_name = 'HeyGIGScanVera'
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(Path(reportlab_path).parent / 'fonts' / 'Vera.ttf')))
    glyphs = pdfmetrics.getFont(font_name).face.charToGlyph
    try:
        page_width, page_height = float(page['width']), float(page['height'])
        if not all(math.isfinite(value) and 0 < value <= 14_400 for value in (page_width, page_height)):
            return None
        lines = []
        for item in page['text_items']:
            text = ' '.join(item['text'].split())
            if not text:
                continue
            x, y, width, height = (float(item[key]) for key in ('x', 'y', 'width', 'height'))
            confidence = float(item.get('confidence') or 0)
            if (not all(math.isfinite(value) for value in (x, y, width, height, confidence))
                    or width <= 0 or height <= 0 or not 0 <= confidence <= 1
                    or not 0 <= x < page_width or not 0 <= y < page_height
                    or any(ord(char) not in glyphs for char in text)):
                return None
            lines.append((text, x, y, min(width, page_width - x), min(height, page_height - y), confidence))
    except (KeyError, TypeError, ValueError):
        return None
    if not lines or sum(line[-1] for line in lines) / len(lines) < .70:
        return None

    pdf = Canvas(str(destination), pagesize=(page_width, page_height))
    pdf.drawImage(ImageReader(BytesIO(jpeg)), 0, 0, width=page_width, height=page_height)
    for content, x, y, width, height, _ in lines:
        font_size = max(0.5, height * .85)
        layer = pdf.beginText(x, page_height - y - height * .8)
        layer.setFont(font_name, font_size)
        layer.setHorizScale(100 * width / pdfmetrics.stringWidth(content, font_name, font_size))
        layer.setTextRenderMode(3)
        layer.textOut(content)
        pdf.drawText(layer)
    pdf.save()
    return '\n'.join(line[0] for line in lines)


def searchable_document(pages, *, language='eng', layout='paragraph', page_languages=None):
    """Produce the final PDF and its page text from the same recognition pass."""
    if language not in OCR_LANGUAGES or layout not in OCR_LAYOUTS:
        raise ValueError('Choose a supported OCR language and layout.')
    if page_languages is not None and (len(page_languages) != len(pages) or
                                       any(value not in OCR_LANGUAGES for value in page_languages)):
        raise ValueError('Provide a supported OCR language for each page.')
    options = {}
    with TemporaryDirectory(prefix='gig-ocr-') as directory:
        workspace = Path(directory)
        documents = []
        page_text = []
        for index, page in enumerate(pages, 1):
            image = workspace / f'page-{index}.jpg'
            output = image.with_suffix('')
            destination = output.with_suffix('.pdf')
            page_language = page_languages[index - 1] if page_languages is not None else language
            try:
                text = _ocria_pdf(page, destination) if page_language == 'eng' else None
            except ImportError:
                text = None
            documents.append(str(destination))
            if text is not None:
                page_text.append(text)
                continue
            if page_language not in options:
                options[page_language] = ocr_options(page_language, layout)
            image.write_bytes(page)
            subprocess.run(
                ['tesseract', str(image), str(output), *options[page_language], 'pdf', 'txt'],
                check=True, capture_output=True, timeout=20,
            )
            page_text.append(output.with_suffix('.txt').read_text(encoding='utf-8').strip())

        result = workspace / 'scan.pdf'
        subprocess.run(
            ['qpdf', '--empty', '--pages', *documents, '--', str(result)],
            check=True, capture_output=True, timeout=20,
        )
        return result.read_bytes(), page_text
