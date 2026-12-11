import unittest

import main


class MainSchedulerTest(unittest.TestCase):
    def test_notification_jobs_are_configured_with_single_instance(self):
        jobs = {job.id: job for job in main.scheduler.get_jobs()}

        self.assertIn('notification_dispatch', jobs)
        self.assertIn('notification_reconciliation', jobs)
        self.assertEqual(jobs['notification_dispatch'].max_instances, 1)
        self.assertEqual(jobs['notification_reconciliation'].max_instances, 1)
