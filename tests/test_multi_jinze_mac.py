import unittest
import datetime
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import multi_jinze_mac as multi


class MultiTests(unittest.TestCase):
    def setUp(self):
        self.schedule = multi.assignments_for_date
        patcher = patch.object(multi, 'assignments_for_date', return_value=[(4, 1), (4, 2), (5, 1), (5, 2)])
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_weekday_schedule(self):
        self.assertEqual(self.schedule(datetime.date(2026, 11, 24)), [(4, 1), (4, 2), (5, 1), (5, 2)])
        self.assertEqual(self.schedule(datetime.date(2026, 11, 27)), [(3, 1), (3, 2)])
        self.assertEqual(self.schedule(datetime.date(2026, 11, 29)), [(3, 1), (3, 2), (4, 1), (4, 2), (5, 1), (5, 2)])
        self.assertEqual(self.schedule(datetime.date(2026, 11, 25)), [])

    def test_commands_follow_assignments_and_forward_options(self):
        with patch.object(multi.random, 'sample', return_value=[('A', '111'), ('B', '222')]):
            commands = multi.make_commands(multi.parse_args(['--count', '2', '--date', '0', '--dry-run']))
        self.assertEqual([(name, court, slot) for name, court, slot, _ in commands],
                         [('A', 4, 1), ('B', 4, 2)])
        for _, _, _, command in commands:
            self.assertIn('--dry-run', command)
            self.assertEqual(command[command.index('--date') + 1], '0')

    def test_rejects_invalid_arguments(self):
        for arguments in (['--count', '0'], ['--count', '99'], ['--date', '-1']):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                multi.parse_args(arguments)

    def test_launches_all_processes_before_waiting_and_reports_failure(self):
        events = []
        first, second = Mock(), Mock()
        first.wait.side_effect = lambda: events.append('wait') or 0
        second.wait.return_value = 1

        def launch(*args, **kwargs):
            events.append('launch')
            return first if len(events) == 1 else second

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(multi, 'SCRIPT_DIR', Path(directory)), \
                    patch.object(multi.random, 'sample', return_value=[('A', '111'), ('B', '222')]), \
                    patch.object(multi.subprocess, 'Popen', side_effect=launch):
                self.assertEqual(multi.main(['--count', '2', '--dry-run']), 1)
        self.assertEqual(events, ['launch', 'launch', 'wait'])


if __name__ == '__main__':
    unittest.main()
