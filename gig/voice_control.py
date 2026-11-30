"""Route speech about a Drive proposal to the revision-checked workflow."""
import re


UPLOAD = re.compile(
    r'^(?:please )?upload (?:this(?: (?:pdf|scan|document))?|it|'
    r'(?:the |my )?(?:latest |last )?(?:pdf|scan|document)|scan (\d{1,18}))'
    r'(?: (?:to|on) (?:google )?drive)?(?: please)?$', re.I,
)
CORRECTION = re.compile(
    r'^(?:(?:no|actually|wait)[, ]+)*(?:use|choose|switch to|make it) (?:the )?'
    r'(first|second|third|fourth|fifth|\d{1,2}(?:st|nd|rd|th)?) (?:scan|pdf|one)(?: instead)?$', re.I,
)
ORDINALS = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4, 'fifth': 5}


def voice_proposal(jobs, conversation, command, active_document=None):
    command = command.strip().rstrip('.!?').strip()
    turns = command.splitlines()
    if len(turns) > 1:
        preceding = turns[-2].strip().rstrip('.!?')
        latest = turns[-1].strip()
        if UPLOAD.fullmatch(preceding) and CORRECTION.fullmatch(latest):
            voice_proposal(jobs, conversation, preceding, active_document)
        command = latest
    upload = UPLOAD.fullmatch(command)
    correction = CORRECTION.fullmatch(command)
    if upload:
        refers_to_active = re.search(r'\b(?:this|it)\b', command, re.I)
        if refers_to_active and active_document is None:
            return {'answer': 'Which PDF do you mean? Tell me its number or ask for the latest PDF.'}
        document = int(upload[1]) if upload[1] else active_document if refers_to_active else None
        plan = jobs.propose(conversation, document)
    elif correction:
        word = correction[1].casefold()
        ordinal = ORDINALS.get(word)
        if ordinal is None:
            ordinal = int(re.sub(r'\D', '', word))
        plan = jobs.revise(conversation, ordinal)
    elif re.match(r'^(?:approve|confirm)(?:\b|$)', command, re.I) and jobs.current(conversation):
        return {'answer': 'Review the scan number and tap Approve in Hey GIG to send it.'}
    else:
        return None
    return {'answer': f'{plan["title"]} is selected. Check the scan and approve it on the tablet.',
            'voice_plan': plan}
