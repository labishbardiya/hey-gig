import base64
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gig.library import Library
from gig.ocr import searchable_document
from gig.scan import inspect_page


class DocumentMemoryTests(unittest.TestCase):
    def test_saved_text_is_searchable_with_source_across_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'library.sqlite3'
            library = Library(path)
            source = library.add_document(b'source pdf', 2, page_texts=[
                'Field notes for the outdoor demo.',
                'Calibration target ELARA. परीक्षण का समय मंगलवार है।',
            ])
            other = library.add_document(b'other pdf', 1, page_texts=['An unrelated document.'])

            reopened = Library(path)
            self.assertEqual(reopened.document(source), b'source pdf')
            for query in ['What is the ELARA calibration?', 'परीक्षण का समय क्या है?']:
                evidence = reopened.search_document_memory(query)
                self.assertEqual([(item['document'], item['page']) for item in evidence], [(source, 2)])
            self.assertEqual(reopened.search_document_memory('ELARA', document_id=other), [])
            self.assertEqual(reopened.search_document_memory('""-:*'), [])
            self.assertEqual(reopened.document_preview(source)[0]['page'], 1)

    def test_page_count_mismatch_leaves_no_document(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Library(Path(directory) / 'library.sqlite3')
            with self.assertRaises(ValueError):
                library.add_document(b'bad pdf', 2, page_texts=['One page'])
            self.assertEqual(library.snapshot()['documents'], [])


class DocumentScanTests(unittest.TestCase):
    def test_ocria_text_drives_pdf_and_memory(self):
        from io import BytesIO

        try:
            from PIL import Image
            import reportlab  # noqa: F401
        except ImportError:
            self.skipTest('The OCRia PDF layer requires ReportLab and Pillow.')
        if not all(shutil.which(command) for command in ('qpdf', 'pdftotext')):
            self.skipTest('The PDF test requires qpdf and Poppler.')
        image = BytesIO()
        Image.new('RGB', (300, 180), 'white').save(image, format='JPEG')
        page = {
            'width': 144, 'height': 86.4,
            'text_items': [{'text': 'OCRia verification', 'x': 12, 'y': 12, 'width': 120,
                            'height': 14, 'confidence': .96}],
        }
        with patch('gig.ocr.ocria_page', return_value=page), patch('gig.ocr.ocr_options') as fallback:
            pdf, page_text = searchable_document([image.getvalue()])
        fallback.assert_not_called()
        self.assertEqual(page_text, ['OCRia verification'])
        extracted = subprocess.run(['pdftotext', '-', '-'], input=pdf, capture_output=True,
                                   check=True, timeout=5).stdout.decode().strip()
        self.assertEqual(extracted, page_text[0])

    @staticmethod
    def photographed_page(value):
        import cv2
        import numpy as np

        page = np.full((700, 500), 235, dtype=np.uint8)
        for y, line in [(70, 'Hey GIG field notes'), (155, 'Calibration target ' + value),
                        (285, 'Thursday demo schedule')]:
            cv2.putText(page, line, (28, y), cv2.FONT_HERSHEY_SIMPLEX, .70, 20, 2, cv2.LINE_AA)
        corners = np.float32([[168, 45], [610, 104], [640, 630], [133, 620]])
        source = np.float32([[0, 0], [499, 0], [499, 699], [0, 699]])
        transform = cv2.getPerspectiveTransform(source, corners)
        camera_image = cv2.warpPerspective(page, transform, (800, 680), borderValue=42)
        shadowed = (camera_image * np.linspace(.65, 1, 800)).astype(np.uint8)
        frame = cv2.imencode('.jpg', shadowed)[1].tobytes()
        return frame, corners

    def test_perspective_correction_searchable_export_and_legacy_backfill(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest('OpenCV is required for the camera fixture.')
        if not all(shutil.which(command) for command in ('tesseract', 'qpdf', 'pdftotext')):
            self.skipTest('The PDF test requires Tesseract, qpdf and Poppler.')

        pages = []
        for value in ('ELARA', 'RIGEL'):
            frame, corners = self.photographed_page(value)
            inspected = inspect_page(frame)
            self.assertIn('jpeg', inspected)
            np.testing.assert_allclose(inspected['corners'], corners, atol=6)
            corrected = base64.b64decode(inspected['jpeg'])
            gray = cv2.imdecode(np.frombuffer(corrected, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            self.assertLess(abs(float(gray[-50:-10, 10:50].mean()) -
                                float(gray[-50:-10, -50:-10].mean())), 12)
            pages.append(corrected)

        pdf, text = searchable_document(pages)
        pdf_text = subprocess.run(['pdftotext', '-', '-'], input=pdf, capture_output=True,
                                  check=True, timeout=5).stdout.decode().split('\f')
        for index, value in enumerate(('ELARA', 'RIGEL')):
            self.assertIn(value, text[index])
            self.assertIn(value, pdf_text[index])

        with tempfile.TemporaryDirectory() as directory:
            library = Library(Path(directory) / 'library.sqlite3')
            legacy = library.add_document(pdf, 2)
            self.assertEqual(library.search_document_memory('RIGEL'), [])
            library.index_existing_documents()
            library.index_existing_documents()
            self.assertEqual([(item['document'], item['page']) for item in
                              library.search_document_memory('RIGEL')], [(legacy, 2)])
