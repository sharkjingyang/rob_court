import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import multi_direct_jinze as multi


class MultiDirectTests(unittest.TestCase):
    def test_original_schedule_and_actual_time_slots(self):
        self.assertEqual(multi.assignments_for_date(datetime.date(2026, 11, 24), 3),
                         [(4, '19:00', '20:00'), (4, '20:00', '21:00'),
                          (5, '19:00', '20:00'), (5, '20:00', '21:00')])
        self.assertEqual(multi.assignments_for_date(datetime.date(2026, 11, 27), 3),
                         [(3, '19:00', '20:00'), (3, '20:00', '21:00'),
                          (4, '19:00', '20:00'), (4, '20:00', '21:00')])
        self.assertEqual(len(multi.assignments_for_date(datetime.date(2026, 11, 29), 3)), 6)
        for day in (25, 26, 28, 30):
            with self.subTest(day=day):
                self.assertEqual(multi.assignments_for_date(datetime.date(2026, 11, day), 3), [])
        with self.assertRaises(ValueError):
            multi.assignments_for_date(datetime.date(2026, 11, 24), 2)

    def test_candidates_use_distinct_numbers(self):
        candidates = [('A', '111'), ('B', '111'), ('C', '222')]
        with patch.object(multi.random, 'shuffle', lambda seq: None):
            self.assertEqual(multi.choose_candidates(candidates, 2), [('A', '111'), ('C', '222')])
            with self.assertRaises(ValueError):
                multi.choose_candidates(candidates, 3)
        self.assertEqual(multi.choose_candidates(candidates, 2, seed=123),
                         multi.choose_candidates(candidates, 2, seed=123))

    def test_check_starts_all_children_before_waiting(self):
        events = []
        commands = []
        encodings = []
        def launch(command, **kwargs):
            events.append('launch')
            commands.append(command)
            encodings.append(kwargs['env']['PYTHONIOENCODING'])
            process = Mock()
            process.wait.side_effect = lambda: events.append('wait') or 0
            return process
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'config.json'
            config.write_text(json.dumps({'candidates': [['A', '111'], ['B', '222']],
                                          'defaults': {'num': 6}}), encoding='utf8')
            with patch.object(multi, 'CONFIG', config), patch.object(multi, 'SCRIPT_DIR', root), \
                    patch.object(multi.subprocess, 'Popen', side_effect=launch):
                self.assertEqual(multi.main(['--release-date', '2026-11-27', '--count', '2', '--check']), 0)
        self.assertEqual(events, ['launch', 'launch', 'wait', 'wait'])
        self.assertTrue(all('--check' in command for command in commands))
        self.assertEqual(encodings, ['utf-8', 'utf-8'])
        self.assertTrue(all('111' not in command and '222' not in command for command in commands))

    def test_default_launches_children_in_submit_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / 'config.json'
            config.write_text(json.dumps({'candidates': [['A', '111'], ['B', '222']]}), encoding='utf8')
            old_dir = root / 'court_logs' / datetime.date.today().isoformat()
            old_dir.mkdir(parents=True)
            old_log = old_dir / '01.log'
            old_log.write_text('previous run', encoding='utf8')
            process = Mock()
            process.wait.return_value = 0
            with patch.object(multi, 'CONFIG', config), patch.object(multi, 'SCRIPT_DIR', root), \
                    patch.object(multi.subprocess, 'Popen', return_value=process) as launch:
                self.assertEqual(multi.main(['--release-date', '2026-11-27', '--count', '2']), 0)
            self.assertEqual(launch.call_count, 2)
            self.assertTrue(all('--check' not in call.args[0] for call in launch.call_args_list))
            self.assertEqual(old_log.read_text(encoding='utf8'), 'previous run')


if __name__ == '__main__':
    unittest.main()
