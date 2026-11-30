"""Collect missing details for assistant actions."""
import re
from calendar import day_name, month_abbr, month_name
from datetime import datetime, timedelta

from gig.voice import dispatch, reminder_request

PROJECT_FIELDS = (
    ('idea', 'What do you want to build?', 'Project idea'),
    ('audience', 'Who will use it?', 'Who it serves'),
    ('first_demo', 'What should the first demo let them do?', 'First demo'),
    ('success', 'How will you know the demo worked?', 'Acceptance criteria'),
)
ROUTINE_ACTIONS = {
    'pause camera and mic': 'privacy',
    'pause the camera and mic': 'privacy',
    'pause camera and microphone': 'privacy',
    'pause the camera and microphone': 'privacy',
    'enable privacy': 'privacy',
    'open scanner': 'scan',
    'open library': 'library',
    'open reminders': 'reminders',
    'open translation': 'translation',
    'open maps': 'maps',
}
ROUTINE_CREATE = re.compile(r'^(?:create|add|save) (?:a )?routine(?: (?:called |named )?(.*))?$', re.I)
DAY_WORDS = '|'.join(name.casefold() for name in day_name)


def project_reply(draft):
    for field, question, _ in PROJECT_FIELDS:
        if not draft.get(field):
            draft['field'] = field
            return {'answer': question, 'pending': {'intent': 'project', 'field': field}}, draft
    sections = [f'## {label}\n\n{draft[field]}' for field, _, label in PROJECT_FIELDS]
    brief = '# Project brief\n\n' + '\n\n'.join(sections) + '\n'
    return {'answer': 'Your project brief is ready to review and copy.', 'project_brief': brief}, None


def reminder_time(text, now):
    text = text.strip().casefold()
    relative = re.fullmatch(r'(?:in |after )?(\d+) (minute|hour|day)s?', text)
    if relative and 1 <= int(relative[1]) <= 1000:
        return now + timedelta(**{relative[2] + 's': int(relative[1])})
    clock = re.fullmatch(rf'(today|tomorrow|(?:next )?(?:{DAY_WORDS})|\d{{4}}-\d{{2}}-\d{{2}})'
                         r'(?: at)? (\d{1,2})(?::(\d{2}))?\s*(am|pm)?', text)
    if clock:
        hour, minute = int(clock[2]), int(clock[3] or 0)
        if clock[4]:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if clock[4] == 'pm' else 0)
        if hour < 24 and minute < 60:
            day = reminder_day(clock[1], now)
            if day:
                return now.replace(year=day.year, month=day.month, day=day.day,
                                   hour=hour, minute=minute, second=0, microsecond=0)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}', text):
        try:
            return datetime.fromisoformat(text).replace(tzinfo=now.tzinfo)
        except ValueError:
            return None
    return None


def reminder_day(text, now):
    text = text.strip().casefold()
    if text in {'today', 'tomorrow'}:
        return (now + timedelta(days=text == 'tomorrow')).date()
    base = text.removeprefix('next ')
    weekdays = [name.casefold() for name in day_name]
    if base in weekdays:
        days = (weekdays.index(base) - now.weekday()) % 7
        return (now + timedelta(days=days or (7 if text != base else 0))).date()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return None
    natural = re.fullmatch(r'(?:on |the )?(\d{1,2})(?:st|nd|rd|th)? (?:of )?([a-z]+)(?: (\d{4}))?', text)
    if natural:
        names = {label.casefold(): index for index in range(1, 13)
                 for label in (month_abbr[index], month_name[index])}
        month = names.get(natural[2])
        if month:
            try:
                return datetime(int(natural[3] or now.year), month, int(natural[1])).date()
            except ValueError:
                pass
    return None


def _reminder_details(text, now):
    title, due = reminder_request('remind me to ' + text, now)
    day_value = None
    clock_value = None
    if due is None:
        timing = re.fullmatch(
            rf'(.*?)(?:\s+)?((?:today|tomorrow|(?:next )?(?:{DAY_WORDS})|\d{{4}}-\d{{2}}-\d{{2}})'
            r'(?: at)? \d{1,2}(?::\d{2})?\s*(?:am|pm)?|in \d+ (?:minute|hour|day)s?)', text, re.I)
        if timing:
            due = reminder_time(timing[2], now)
            if due:
                title = timing[1].strip()
        day = re.search(rf'(?:^|\s)(today|tomorrow|(?:next )?(?:{DAY_WORDS})|\d{{4}}-\d{{2}}-\d{{2}})$', title, re.I)
        if day:
            day_value = reminder_day(day[1], now)
            title = title[:day.start()].strip()
        if due is None and day_value is None:
            clock = re.fullmatch(r'(.*?)(?:\s+)?at (\d{1,2}(?::\d{2})?\s*(?:am|pm)?)', title, re.I)
            if clock:
                time_on_today = reminder_time('today at ' + clock[2], now)
                if time_on_today:
                    title, clock_value = clock[1], time_on_today.timetz()
    return {'title': title, 'due': due, 'day': day_value, 'clock': clock_value}


def _routine_reply(library, draft):
    if not draft.get('name') or len(draft['name']) > 200:
        field, question = 'name', 'What should I call the routine?'
    elif not draft.get('actions'):
        field = 'actions'
        question = 'What should it do? For example, “pause the camera and mic, then open scanner”.'
    else:
        phrase = draft['actions'].casefold().strip()
        phrase = re.sub(r'\bopen the ', 'open ', phrase)
        pieces = re.split(r',?\s+(?:and then|then|and(?= open))\s+', phrase)
        actions = [ROUTINE_ACTIONS.get(piece.strip()) for piece in pieces]
        if all(actions) and (len(actions) == 1 or
                             (len(actions) == 2 and actions[0] == 'privacy' and actions[1] != 'privacy')):
            library.add_routine(draft['name'], actions)
            return {'answer': f'Routine {draft["name"]} saved. Say “run {draft["name"]}” to start it.',
                    'view': 'routines'}, None
        field = 'actions'
        question = 'Choose one local action, such as open scanner or open library. You can ask to pause the camera and mic first.'
    draft['field'] = field
    return {'answer': question, 'pending': {'intent': 'routine', 'field': field}}, draft


def advance(library, command, draft=None, *, now=None):
    now = now or datetime.now().astimezone()
    command = command.strip().rstrip('.?!').strip()
    lower = command.casefold()
    if not command:
        raise ValueError('Enter a reply or command.')
    if lower in {'cancel', 'cancel draft', 'never mind'}:
        return {'answer': 'Draft cancelled.'}, None

    project = re.fullmatch(r'(?:plan a project|plan project)(?:(?:\s*:\s*|\s+)(.*))?', command, re.I)
    if project:
        return project_reply({'intent': 'project', 'idea': (project[1] or '').strip()})

    routine = ROUTINE_CREATE.fullmatch(command)
    if routine:
        name, actions = (re.split(r'\s+to\s+', routine[1] or '', maxsplit=1, flags=re.I) + [''])[:2]
        return _routine_reply(library, {'intent': 'routine', 'name': name.strip(), 'actions': actions.strip()})

    starts_new = lower.startswith(('remind me', 'draft a call'))
    if draft and not starts_new and (draft['intent'] == 'routine' or not lower.startswith('call ')):
        draft = dict(draft)
        if draft['intent'] == 'reminder' and draft['field'] in {'due', 'time', 'day'}:
            draft['due'] = reminder_time(command, now)
            day = reminder_day(command, now)
            if day and day >= now.date():
                draft['day'] = day
                if draft.get('clock'):
                    draft['due'] = datetime.combine(day, draft['clock'])
            if draft.get('day') and re.fullmatch(r'\d{1,2}(?::\d{2})?\s*(?:am|pm)?', command.casefold()):
                time_on_day = reminder_time('today at ' + command, now)
                if time_on_day:
                    draft['due'] = datetime.combine(draft['day'], time_on_day.timetz())
        elif draft['intent'] == 'reminder' and draft['field'] == 'title':
            for key, value in _reminder_details(command, now).items():
                if value:
                    draft[key] = value
        else:
            draft[draft['field']] = command
        if draft['intent'] == 'project':
            return project_reply(draft)
        if draft['intent'] == 'routine':
            return _routine_reply(library, draft)
    elif lower.startswith('remind me'):
        match = re.fullmatch(r'remind me(?: to)?(?: (.*))?', command, re.I)
        if not match:
            return dispatch(library, command, now=now), None
        draft = {'intent': 'reminder', **_reminder_details(match[1] or '', now)}
    elif re.match(r'^(?:draft a call|call)(?:\s|$)', lower):
        match = re.fullmatch(r'(?:draft a call(?: to)?|call)(?: (.*))?', command, re.I)
        recipient, _, task = re.sub(r' and ', ' to ', match[1] or '', count=1, flags=re.I).partition(' to ')
        draft = {'intent': 'call', 'recipient': recipient.strip(), 'task': task.strip()}
    else:
        return dispatch(library, command, now=now), None

    if draft['intent'] == 'reminder':
        if not draft.get('title') or len(draft['title']) > 200:
            field, question = 'title', 'What should I remind you about?'
        elif not draft.get('due') or draft['due'] <= now:
            if draft.get('day') and draft['day'] >= now.date():
                field, question = 'time', f'What time on {draft["day"]:%d %b}?'
            elif draft.get('clock'):
                field, question = 'day', 'Which date should I use? Try “tomorrow” or give a calendar date.'
            else:
                field, question = 'due', 'When should I remind you? Try “in 20 minutes” or “tomorrow at 5 PM”.'
        else:
            library.add_reminder(draft['title'], draft['due'].isoformat())
            return {'answer': f'Reminder set for {draft["title"]}.', 'view': 'reminders'}, None
    else:
        if not draft.get('recipient') or len(draft['recipient']) > 200:
            field, question = 'recipient', 'Who should I call?'
        elif not draft.get('task'):
            field, question = 'task', 'What should I ask or tell them?'
        else:
            return {'answer': 'I prepared a call draft. Review it on the tablet and choose a call mode before submitting for approval.',
                    'call_draft': {key: draft[key] for key in ('recipient', 'task')}}, None
    draft['field'] = field
    return {'answer': question, 'pending': {'intent': draft['intent'], 'field': field}}, draft
