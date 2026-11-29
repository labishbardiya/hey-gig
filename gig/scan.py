"""Page detection, perspective correction and OCR line extraction."""
import base64
import csv
import io
import subprocess


def inspect_page(jpeg):
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError('Could not decode the camera image.')
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # Look at both the page's outline and the filled light-paper region. An
    # edge-only detector can lose a page when one edge blends into the desk.
    height, width = gray.shape
    scale = min(1.0, 960 / max(height, width))
    preview = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    small_height, small_width = preview.shape
    softened = cv2.GaussianBlur(preview, (5, 5), 0)
    _, region = cv2.threshold(softened, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    edges = cv2.Canny(softened, 35, 105)
    kernel = np.ones((5, 5), np.uint8)
    contours = []
    for mask in (edges, region):
        connected = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        found, _ = cv2.findContours(connected, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        contours.extend(found)
    candidates = []
    for contour in contours:
        area = cv2.contourArea(contour) / (small_height * small_width)
        if not .18 <= area <= .94:
            continue
        corners = cv2.approxPolyDP(contour, .025 * cv2.arcLength(contour, True), True)
        if len(corners) != 4 or not cv2.isContourConvex(corners):
            continue
        points = corners.reshape(4, 2).astype(np.float32) / scale
        margin = max(4, round(min(width, height) * .008))
        if np.any(points < margin) or np.any(points >= [width - margin, height - margin]):
            continue
        # Sort cyclically so adjacent corners remain distinct even in a
        # strongly rotated diamond. Then choose the upper-left start.
        centered = points - points.mean(axis=0)
        cyclic = points[np.argsort(np.arctan2(centered[:, 1], centered[:, 0]))]
        ordered = np.roll(cyclic, -int(np.argmin(cyclic.sum(axis=1))), axis=0)
        segment = np.roll(ordered, -1, axis=0) - ordered
        length = np.linalg.norm(segment, axis=1)
        if min(length) < 70:
            continue
        w, h = int(max(length[0], length[2])), int(max(length[1], length[3]))
        if min(w, h) < 110 or max(w, h) > 3 * min(w, h):
            continue
        normalized = segment / length[:, None]
        skew = np.abs((normalized * np.roll(normalized, 1, axis=0)).sum(axis=1)).mean()
        candidates.append((area * (1 - .45 * skew), ordered, w, h))
    if not candidates:
        return {'status': 'Fit all four page corners inside the frame.'}
    _, ordered, w, h = max(candidates, key=lambda candidate: candidate[0])
    target = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    transform = cv2.getPerspectiveTransform(ordered, target)
    page = cv2.warpPerspective(gray, transform, (w, h))
    # Estimate paper illumination at a small scale, then remove shadows
    # without binarizing the page or changing the OCR box coordinates.
    reduced = cv2.resize(page, (96, 96), interpolation=cv2.INTER_AREA)
    background = cv2.morphologyEx(reduced, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
    background = cv2.GaussianBlur(background, (11, 11), 0)
    background = cv2.resize(background, (w, h), interpolation=cv2.INTER_CUBIC)
    cleaned = cv2.divide(page, np.maximum(background, 55), scale=245)
    if cv2.Laplacian(cleaned[8:-8, 8:-8], cv2.CV_64F).var() < 45:
        return {'status': 'Page text is blurry or faint. Move closer and hold steady.'}
    thumb = cv2.resize(cleaned, (16, 16), interpolation=cv2.INTER_AREA)
    signature = ''.join('1' if value < thumb.mean() else '0' for value in thumb.flat)
    ok, encoded = cv2.imencode('.jpg', cleaned, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise ValueError('Could not encode the cleaned page.')
    return {'corners': ordered.round().astype(int).tolist(), 'signature': signature,
            'jpeg': base64.b64encode(encoded).decode('ascii')}


def prepare_text_image(jpeg):
    """Deskew camera text by maximizing the separation between text rows."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return jpeg

    gray = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return jpeg
    height, width = gray.shape
    edges = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                  cv2.THRESH_BINARY_INV, 31, 12)
    # Exclude the frame edges, which often contain the border of a desk or screen.
    y, x = height // 10, width // 10
    inner = edges[y:height-y, x:width-x]
    h, w = inner.shape

    def row_score(angle):
        matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
        aligned = cv2.warpAffine(inner, matrix, (w, h), flags=cv2.INTER_NEAREST)
        rows = aligned[h//8:7*h//8, w//8:7*w//8].mean(axis=1)
        return float(np.var(rows))

    angle = max(range(-12, 13), key=row_score)
    if abs(angle) == 12 or row_score(angle) < 1.12 * row_score(0):
        angle = 0
    transform = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    # Expand the canvas so straightening does not clip text at the corners.
    cosine, sine = abs(transform[0, 0]), abs(transform[0, 1])
    out_w = int(width * cosine + height * sine + .5)
    out_h = int(height * cosine + width * sine + .5)
    transform[0, 2] += (out_w - width) / 2
    transform[1, 2] += (out_h - height) / 2
    aligned = cv2.warpAffine(gray, transform, (out_w, out_h), borderValue=255)
    scale = max(1.0, min(2.5, 1500 / max(aligned.shape)))
    if scale > 1:
        aligned = cv2.resize(aligned, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    enhanced = cv2.createCLAHE(clipLimit=2, tileGridSize=(8, 8)).apply(aligned)
    ok, encoded = cv2.imencode('.png', enhanced)
    return encoded.tobytes() if ok else jpeg


def extract_lines(jpeg, *, language='eng', layout='paragraph'):
    from gig.ocr import ocr_options, ocria_page

    options = ocr_options(language, layout)
    prepared = prepare_text_image(jpeg)
    if language == 'eng':
        page = ocria_page(prepared)
        if page and (lines := ocria_lines(page, prepared)):
            return lines
    result = subprocess.run(
        ['tesseract', 'stdin', 'stdout', *options, 'tsv'],
        input=prepared, check=True, capture_output=True, timeout=25,
    )
    lines = {}
    for row in csv.DictReader(io.StringIO(result.stdout.decode('utf-8')), delimiter='\t'):
        if row['level'] != '5' or not row['text'].strip():
            continue
        key = (row['block_num'], row['par_num'], row['line_num'])
        word = {'text': row['text'], 'confidence': float(row['conf']) / 100,
                'box': [int(row[field]) for field in ('left', 'top', 'width', 'height')]}
        lines.setdefault(key, []).append(word)
    return [{'text': ' '.join(word['text'] for word in words), 'words': words}
            for words in lines.values()]


def ocria_lines(page, image):
    """Normalize OCRia's line spans to the existing extraction coordinates."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    raster = cv2.imdecode(np.frombuffer(image, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if raster is None:
        return []
    try:
        h, w = raster.shape
        sx, sy = w / page['width'], h / page['height']
        lines = []
        for span in page['text_items']:
            text = span['text'].strip()
            if not text:
                continue
            confidence = float(span.get('confidence') or 0)
            box = [round(span[coordinate] * scale) for coordinate, scale in
                   (('x', sx), ('y', sy), ('width', sx), ('height', sy))]
            lines.append({'text': text, 'box': box, 'engine': 'ocria-nano',
                          'words': [{'text': text, 'confidence': confidence, 'box': box,
                                     'granularity': 'line'}]})
        if lines and np.mean([line['words'][0]['confidence'] for line in lines]) >= .70:
            return lines
    except (ValueError, KeyError, TypeError, ArithmeticError):
        pass
    return []


def read_qr(jpeg):
    """Decode one QR code without opening or resolving its contents."""
    import cv2
    import numpy as np

    image = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise ValueError('Could not decode the camera image.')
    value, corners, _ = cv2.QRCodeDetector().detectAndDecode(image)
    return {'text': value[:4096], 'detected': corners is not None}
