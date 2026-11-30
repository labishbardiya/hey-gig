"""Explicit voice and chat actions on saved scans."""
from io import BytesIO
import re
from gig.delivery import valid_drive_link


REFERENT = r'(?:(?:this|that)(?: (?:pdf|scan|document|one))?|it)'
DOCUMENT = rf'(?:(?:scan|pdf|document) (\d{{1,18}})|(?:(?:my|the) )?(?:latest |last )?(?:pdf|scan|document)|{REFERENT})'
DRIVE = r'(?:google )?drive'
PATTERNS = (
    ('upload', re.compile(
        rf'^upload {DOCUMENT}(?: (?:to|on) {DRIVE})?'
        rf'(?: and (?:provide|give|send|show)(?: me)? (?:the )?(?:{DRIVE} )?link(?: (?:to|for) {REFERENT})?)?$', re.I)),
    ('link', re.compile(rf'^(?:(?:get|show|give|provide)(?: me)?|fetch) (?:the )?(?:{DRIVE} )?link(?: (?:for|to) {DOCUMENT})?$', re.I)),
    ('telegram', re.compile(rf'^send {DOCUMENT} (?:on|via|to) telegram(?: to (.{{1,200}}))?$', re.I)),
    ('telegram', re.compile(rf'^send {DOCUMENT} to (.{{1,200}}) (?:on|via) telegram$', re.I)),
)


def document_command(library, deliveries, command, *, active_document=None, telegram_owner=None):
    command = re.sub(r'^(?:(?:can|could|would) you |please )', '',
                     command.strip().rstrip('.?!').strip(), flags=re.I)
    if re.fullmatch(
            rf'(?:access|get|find|give|show|provide)(?: me)? (?:the )?(?:{DRIVE} )?link '
            rf'(?:of|for|to) (?:the )?(?:last|latest) (?:thing|file|pdf|document)(?: I (?:posted|uploaded|saved))? '
            rf'(?:on|to|in) (?:my )?{DRIVE}|(?:show|get) (?:me )?(?:the )?latest (?:hey gig )?{DRIVE} upload',
            command, re.I):
        latest = deliveries.latest_drive_upload()
        scope = 'I can look up files uploaded through Hey GIG. '
        if not latest or not valid_drive_link(latest['result']):
            return {'answer': scope + 'There is no confirmed Hey GIG upload yet.'}
        return {'answer': scope + f"The latest confirmed upload is PDF {latest['document_id']}.",
                'view': 'library', 'drive_link': latest['result'], 'focused_document': latest['document_id']}
    for action, pattern in PATTERNS:
        match = pattern.fullmatch(command)
        if match:
            break
    else:
        return None
    result = {'view': 'library'}
    # Inspect the requested file phrase, not the later "link to that" clause.
    reference = re.match(rf'^upload (?:{REFERENT})(?:$| (?:to|on|and) )', command, re.I)
    if action == 'link':
        reference = re.search(rf'\blink (?:for|to) (?:{REFERENT})$', command, re.I)
    if action == 'telegram':
        reference = re.match(rf'^send (?:{REFERENT}) ', command, re.I)
    if reference and not active_document:
        return {'view': 'library', 'answer': 'Which PDF do you mean? Say “Upload PDF 5” with its number, or “Upload the latest PDF”.'}
    use_active = active_document and (reference or (
        action == 'link' and not re.search(r'\b(?:for|to)\b', command, re.I)))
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
        if valid_drive_link(link):
            answer = f'Here is the Drive link for scan {document}.' if action == 'link' else f'Scan {document} is already on Drive.'
            return {**result, 'answer': answer, 'drive_link': link, 'focused_document': document}
        if action == 'link':
            return {**result, 'answer': f'Scan {document} has no completed Drive upload yet.'}
    recipient = ''
    if action == 'telegram':
        recipient = (match[2] or '').strip()
        if recipient.casefold() in {'', 'me', 'myself', 'paired', 'my paired chat'}:
            recipient = telegram_owner or 'paired'
    try:
        draft_id = deliveries.draft({'channel': 'drive' if action == 'upload' else 'telegram',
                                     'document': document, 'recipient': recipient},
                                    telegram_notice=telegram_owner if action == 'upload' else None)
    except ValueError as error:
        return {**result, 'answer': str(error)}
    destination = 'Google Drive' if action == 'upload' else 'Telegram'
    answer = f'PDF {document} is ready for {destination}. Open Approvals on the tablet to approve delivery {draft_id}.'
    if action == 'upload' and telegram_owner:
        answer += ' I’ll send the link here once Drive confirms the upload.'
    return {'view': 'approvals', 'delivery': draft_id, 'focused_document': document, 'answer': answer}


def pdf_request(library, deliveries, command, *, telegram_owner=None):
    question = command.strip().rstrip('.?!').strip()
    retrieve = re.fullmatch(
        r'(?:(?:can|could|would) you |please )?(?:provide|show|give|get|fetch|open|download|send)'
        r'(?: me)? (?:my |the )?(?:(?:latest|last) (?:pdf|scan|document)(?: that you have| you have)?'
        r'|(?:pdf|scan|document) (\d{1,18}))', question, re.I)
    if retrieve:
        if retrieve[1]:
            document = int(retrieve[1])
        else:
            with library.connect() as db:
                row = db.execute('SELECT id FROM documents ORDER BY id DESC LIMIT 1').fetchone()
                document = row['id'] if row else None
        if document is None or library.document(document) is None:
            return {'answer': 'I couldn’t find that PDF in the Hey GIG library.'}
        return {'answer': f'Here is PDF {document} from your library.', 'view': 'library', 'pdf': document}

    if re.fullmatch(r'(?:what (?:pdfs?|documents?) (?:do )?you have|list (?:my |the )?(?:pdfs|documents))', question, re.I):
        documents = library.snapshot()['documents']
        if not documents:
            return {'answer': 'There are no saved PDFs in the Hey GIG library.'}
        labels = ', '.join(f"PDF {doc['id']} ({doc['pages']} {'page' if doc['pages'] == 1 else 'pages'})"
                           for doc in documents[:8])
        return {'view': 'library', 'answer': f'Newest saved files: {labels}. Ask for a PDF by number.'}
    create = re.match(r'^(?:(?:can|could|would) you |please )?'
                      r'(?:write|create|make|generate|send me (?:a |one )?pdf)\b', question, re.I)
    if not create:
        return None
    if not re.search(r'\bpdf\b', question, re.I):
        return None
    match = re.search(r'["“]([^"”]{1,250})["”]', question)
    if not match:
        match = re.search(r"(?<!\w)'([^']{1,250})'(?!\w)", question)
    if not match:
        match = re.search(r'\bpdf with (.{1,250}?) written (?:on|in) it(?:$| and )', question, re.I)
    if not match:
        match = re.search(r'\bpdf (?:with|that says|saying) (.{1,250}?)(?: and (?:upload|send|save|put)\b|$)',
                          question, re.I)
    if not match:
        return {'answer': 'What text should I put on the PDF? You can say “Make a PDF with Labish written on it”.'}
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    from xml.sax.saxutils import escape

    content = match[1].strip()
    if not content:
        return {'answer': 'Put at least one character in the quoted PDF text.'}
    if not content.isascii() or any(not char.isprintable() for char in content):
        return {'answer': 'This plain-text PDF command currently supports printable English text.'}
    output = BytesIO()
    styles = getSampleStyleSheet()
    SimpleDocTemplate(output, pagesize=A4).build([Paragraph(escape(content), styles['Normal'])])
    document = library.add_document(output.getvalue(), 1, page_texts=[content])
    if re.search(r'\b(?:upload|send|save|put)\b.*\b(?:google )?drive\b', question, re.I):
        result = document_command(library, deliveries, f'upload pdf {document} to drive',
                                  telegram_owner=telegram_owner)
        return {**result, 'focused_document': document, 'answer': f"Created PDF {document}. {result['answer']}"}
    return {'answer': f'Created PDF {document} with the text you provided.', 'view': 'library', 'pdf': document}
