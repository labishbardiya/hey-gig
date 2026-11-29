"""Explicit voice and chat actions on saved scans."""
import re
from urllib.parse import urlsplit


DOCUMENT = r'(?:scan (\d{1,18})|(?:(?:my|the) )?(?:latest |last )?(?:pdf|scan|document)|(?:this|that)(?: pdf| scan| document)?|it)'
DRIVE = r'(?:google )?drive'
PATTERNS = (
    ('upload', re.compile(rf'^upload {DOCUMENT} (?:to|on) {DRIVE}$', re.I)),
    ('link', re.compile(rf'^(?:(?:get|show|give)(?: me)?|fetch) (?:the )?(?:{DRIVE} )?link(?: (?:for|to) {DOCUMENT})?$', re.I)),
    ('telegram', re.compile(rf'^send {DOCUMENT} (?:on|via|to) telegram(?: to (.{{1,200}}))?$', re.I)),
    ('telegram', re.compile(rf'^send {DOCUMENT} to (.{{1,200}}) (?:on|via) telegram$', re.I)),
)


def document_command(library, deliveries, command, *, active_document=None):
    command = command.strip().rstrip('.?!').strip()
    for action, pattern in PATTERNS:
        match = pattern.fullmatch(command)
        if match:
            break
    else:
        return None
    result = {'view': 'library'}
    use_active = active_document and (
        re.search(r'\b(?:this|that|it)\b', command, re.I)
        or (action == 'link' and not re.search(r'\b(?:for|to)\b', command, re.I))
    )
    if match[1] or use_active:
        document = int(match[1]) if match[1] else active_document
        if library.document(document) is None:
            return {**result, 'answer': f'Scan {document} is not in the library.'}
    else:
        documents = library.snapshot()['documents']
        if not documents:
            return {**result, 'answer': 'Scan and save a PDF first.'}
        document = documents[0]['id']
    if action in {'link', 'upload'}:
        link = deliveries.drive_link(document)
        parsed = urlsplit(link or '')
        if parsed.scheme == 'https' and parsed.hostname in {'drive.google.com', 'docs.google.com'}:
            answer = f'Here is the Drive link for scan {document}.' if action == 'link' else f'Scan {document} is already on Drive.'
            return {**result, 'answer': answer, 'drive_link': link}
        if action == 'link':
            return {**result, 'answer': f'Scan {document} has no completed Drive upload yet.'}
    recipient = (match[2] or '').strip() if action == 'telegram' else ''
    try:
        draft_id = deliveries.draft({'channel': 'drive' if action == 'upload' else 'telegram',
                                     'document': document, 'recipient': recipient})
    except ValueError as error:
        return {**result, 'answer': str(error)}
    destination = 'Google Drive' if action == 'upload' else 'Telegram'
    return {'view': 'approvals', 'delivery': draft_id,
            'answer': f'Scan {document} is ready for {destination}. Review and approve delivery {draft_id}.'}
