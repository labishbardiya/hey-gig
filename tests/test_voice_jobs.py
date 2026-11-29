import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from gig.delivery import Deliveries
from gig.library import Library
from gig.voice_jobs import VoiceJobs


class VoiceJobsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'workspace.sqlite'
        self.library = Library(self.path)
        self.second = self.library.add_document(b'%PDF-second-to-show', 1)
        self.first = self.library.add_document(b'%PDF-first-to-show', 1)
        self.deliveries = Deliveries(self.library)
        self.jobs = VoiceJobs(self.library, self.deliveries)

    def test_interruption_freezes_scan_order_and_only_approved_scan_is_uploaded(self):
        initial = self.jobs.propose('demo')
        self.assertEqual(initial['documents'], [self.first, self.second])
        self.assertEqual(self.jobs.propose('demo'), initial)
        self.library.add_document(b'%PDF-new', 1)

        revised = self.jobs.revise('demo', 2, initial['revision'])
        self.assertEqual(revised['document'], self.second)
        self.assertEqual(revised['revision'], initial['revision'] + 1)
        self.assertEqual(VoiceJobs(Library(self.path), self.deliveries).current('demo'), revised)
        self.assertEqual(self.deliveries.snapshot(), [])

        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.jobs.decide('demo', initial['revision'], initial['document'], 'approve')
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.jobs.decide('demo', revised['revision'], initial['document'], 'approve')
        with self.assertRaisesRegex(ValueError, 'no longer current'):
            self.jobs.revise('demo', 1, initial['revision'])

        with patch('gig.delivery.drive_configured', return_value=True), patch(
                'gig.delivery.upload_pdf', return_value='https://drive.google.com/file/d/real-scan/view') as upload:
            def decide(_):
                try:
                    return self.jobs.decide('demo', revised['revision'], revised['document'], 'approve')
                except ValueError:
                    return None

            with ThreadPoolExecutor(2) as worker:
                approved, = (result for result in worker.map(decide, range(2)) if result is not None)
            self.assertEqual(approved['state'], 'queued')
            self.assertEqual(self.jobs.events(), [])
            with ThreadPoolExecutor(2) as worker:
                list(worker.map(lambda _: self.deliveries.step(), range(2)))
            upload.assert_called_once_with(b'%PDF-second-to-show', f'hey-gig-{self.second}.pdf')
        confirmed, = self.jobs.events()
        self.assertEqual(confirmed['document'], self.second)
        self.assertEqual(confirmed['delivery'], approved['delivery'])
        self.assertEqual(confirmed['kind'], 'delivery_confirmed')
        self.assertEqual(self.jobs.current('demo')['state'], 'delivered')
        self.assertEqual(self.jobs.events(after=confirmed['id']), [])
        self.assertEqual(self.jobs.event_cursor(), confirmed['id'])

    def test_rollback_keeps_approval_pending_and_ambiguous_upload_is_not_confirmed(self):
        plan = self.jobs.propose('demo')
        with patch('gig.delivery.drive_configured', return_value=False):
            with self.assertRaisesRegex(ValueError, 'Configure Google Drive'):
                self.jobs.decide('demo', plan['revision'], plan['document'], 'approve')
        self.assertEqual(self.jobs.current('demo'), plan)
        self.assertEqual(self.deliveries.snapshot(), [])

        with patch('gig.delivery.drive_configured', return_value=True), patch(
                'gig.delivery.upload_pdf', side_effect=TimeoutError):
            self.jobs.decide('demo', plan['revision'], plan['document'], 'approve')
            self.deliveries.step()
        self.assertEqual(self.jobs.current('demo')['state'], 'unknown')
        self.assertEqual(self.jobs.propose('demo'), self.jobs.current('demo'))
        self.assertEqual(self.jobs.events(), [])

    def test_reminder_once_after_database_reopen(self):
        with self.library.connect() as db:
            db.execute("INSERT INTO reminders (title, due) VALUES ('Demo', '2020-01-01T00:00:00+00:00')")
        self.library.deliver_reminders()
        reopened = Library(self.path)
        reopened.deliver_reminders()
        event, = reopened.events()
        self.assertEqual(event['kind'], 'reminder_due')
        self.assertEqual(event['title'], 'Demo')
