from datetime import datetime, timezone
import unittest
from unittest.mock import Mock

from gig.dialogue import advance


class DialogueTests(unittest.TestCase):
    def test_collects_title_date_time_and_saves_only_when_complete(self):
        library = Mock()
        now = datetime(2026, 11, 26, 9, tzinfo=timezone.utc)
        draft = None
        for command, field in [('Remind me', 'title'), ('Check camera', 'due'),
                               ('Tomorrow', 'time'), ('whenever', 'time')]:
            result, draft = advance(library, command, draft, now=now)
            self.assertEqual(result['pending']['field'], field)
            library.add_reminder.assert_not_called()
        result, draft = advance(library, '5 PM', draft, now=now)
        self.assertIsNone(draft)
        self.assertEqual(result['view'], 'reminders')
        library.add_reminder.assert_called_once_with('Check camera', '2026-11-27T17:00:00+00:00')

    def test_call_stays_a_draft(self):
        library = Mock()
        _, draft = advance(library, 'Draft a call')
        result, draft = advance(library, 'Campus lab', draft)
        self.assertEqual(result['pending']['field'], 'task')
        result, draft = advance(library, 'Ask when the lab closes', draft)
        self.assertEqual(result['call_draft'], {'recipient': 'Campus lab', 'task': 'Ask when the lab closes'})
        self.assertIsNone(draft)
        self.assertEqual(library.mock_calls, [])

    def test_project_brief_collects_details_without_external_actions(self):
        library = Mock()
        draft = None
        for command, field in [('Plan a project', 'idea'), ('Page capture for glasses', 'audience'),
                               ('University students', 'first_demo'), ('Capture two pages', 'success')]:
            result, draft = advance(library, command, draft)
            self.assertEqual(result['pending']['field'], field)
        result, draft = advance(library, 'Both pages appear in order in the PDF', draft)
        self.assertIsNone(draft)
        self.assertIn('## Acceptance criteria', result['project_brief'])
        self.assertIn('Capture two pages', result['project_brief'])
        self.assertEqual(library.mock_calls, [])

    def test_reminder_title_followup_can_include_complete_weekday(self):
        library = Mock()
        now = datetime(2026, 11, 26, 9, tzinfo=timezone.utc)
        _, draft = advance(library, 'Remind me', now=now)
        result, draft = advance(library, 'Check camera Friday at 5:30 PM', draft, now=now)
        self.assertIsNone(draft)
        self.assertEqual(result['view'], 'reminders')
        library.add_reminder.assert_called_once_with('Check camera', '2026-11-27T17:30:00+00:00')

    def test_routine_asks_for_valid_actions_then_saves_in_order(self):
        library = Mock()
        result, draft = advance(library, 'Create a routine')
        self.assertEqual(result['pending']['field'], 'name')
        result, draft = advance(library, 'Demo prep', draft)
        self.assertEqual(result['pending']['field'], 'actions')
        result, draft = advance(library, 'Call the campus lab', draft)
        self.assertEqual(result['pending']['field'], 'actions')
        library.add_routine.assert_not_called()
        result, draft = advance(library, 'Pause the camera and mic, then open the scanner', draft)
        self.assertIsNone(draft)
        self.assertEqual(result['view'], 'routines')
        library.add_routine.assert_called_once_with('Demo prep', ['privacy', 'scan'])
