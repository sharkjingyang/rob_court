import datetime
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import direct_jinze as direct


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.template = json.loads(direct.TEMPLATE.read_text(encoding='utf-8'))

    def test_payload_replaces_person_and_exact_slot_without_mutating_template(self):
        payload = direct.build_payload(self.template, 'Test', '000', 4, datetime.date(2026, 11, 30),
                                       datetime.time(12, 30), datetime.time(14, 30))
        fields = payload['variables']['input']['entryAttributes']
        self.assertEqual([fields['field_2'], fields['field_3'], fields['field_12']], ['Test', '000', '4'])
        self.assertEqual(fields['field_8'][0]['scheduled_at'], '2026-11-30T12:30:00+08:00')
        self.assertEqual(fields['field_8'][0]['end_at'], '2026-11-30T14:30:00+08:00')
        self.assertEqual(fields['field_8'][0]['api_code'], '6U4i')
        self.assertEqual(self.template['payload']['variables']['input']['entryAttributes']['field_2'], '{{NAME}}')

    def test_rejects_invalid_time_and_template(self):
        with self.assertRaises(ValueError):
            direct.build_payload(self.template, 'Test', '000', 1, datetime.date.today(), datetime.time(14), datetime.time(12))
        self.template['payload']['variables']['input']['entryAttributes']['field_2'] = 'changed'
        with self.assertRaises(ValueError):
            direct.build_payload(self.template, 'Test', '000', 1, datetime.date.today(), datetime.time(12), datetime.time(14))

    def test_session_extracts_csrf_and_sets_cookie(self):
        session = Mock()
        session.cookies = requests.cookies.RequestsCookieJar()
        response = session.get.return_value
        response.url = 'https://jinshuju.com/f/vcswPJ'
        response.text = '<meta content="example-token" name="csrf-token">'
        headers = direct.prepare_session(session)
        self.assertEqual(headers['x-csrf-token'], 'example-token')
        self.assertEqual(session.cookies.get('csrf_token'), 'example-token')
        session.get.assert_called_once()

    def test_page_request_logs_timing_and_success_without_token(self):
        session = Mock()
        session.cookies = requests.cookies.RequestsCookieJar()
        response = session.get.return_value
        response.url = direct.FORM_URL
        response.status_code = 200
        response.text = '<meta name="csrf-token" content="secret-token">'
        with self.assertLogs(direct.logger, level='INFO') as captured:
            direct.prepare_session(session)
        logs = '\n'.join(captured.output)
        self.assertIn('提前读取预约页面：开始', logs)
        self.assertIn('HTTP 200，耗时', logs)
        self.assertIn('已取得 CSRF 令牌并准备会话', logs)
        self.assertNotIn('secret-token', logs)

    def test_missing_csrf_is_rejected(self):
        session = Mock()
        session.get.return_value.url = 'https://jinshuju.com/f/vcswPJ'
        session.get.return_value.text = '<html></html>'
        with self.assertRaises(ValueError):
            direct.prepare_session(session)

    def test_closed_page_can_provide_csrf(self):
        session = Mock()
        session.cookies = requests.cookies.RequestsCookieJar()
        response = session.get.return_value
        response.url = direct.FORM_URL
        response.status_code = 403
        response.text = '预约暂未开放<meta name="csrf-token" content="example-token">'
        self.assertEqual(direct.prepare_session(session)['x-csrf-token'], 'example-token')
        response.raise_for_status.assert_not_called()

    def test_closed_page_without_token_waits_then_retries_get(self):
        session = Mock()
        chosen = Mock()
        with patch.object(direct, 'prepare_session', side_effect=direct.ClosedSessionPage()), \
             patch.object(direct, 'wait_for_release') as wait, \
             patch.object(direct, 'prepare_concurrently', return_value=(chosen, {'x-csrf-token': 'token'})):
            result_session, headers = direct.prepare_and_wait(session, datetime.date(2099, 1, 1),
                                                               datetime.time(8, 59, 59), 15, 0.2)
        self.assertIs(result_session, chosen)
        self.assertEqual(headers['x-csrf-token'], 'token')
        wait.assert_called_once()
        session.close.assert_called_once()

    def test_page_reads_overlap_and_success_uses_its_own_session(self):
        first_started = threading.Event()
        release_first = threading.Event()
        calls = []

        def read(session, attempt):
            calls.append((session, time.monotonic()))
            if len(calls) == 1:
                first_started.set()
                release_first.wait(2)
                raise direct.ClosedSessionPage()
            self.assertTrue(first_started.is_set())
            return {'x-csrf-token': 'token'}

        try:
            with patch.object(direct, 'prepare_session', side_effect=read):
                session, headers = direct.prepare_concurrently(1, 0.2)
            self.assertIs(session, calls[1][0])
            self.assertEqual(headers['x-csrf-token'], 'token')
            self.assertGreaterEqual(calls[1][1] - calls[0][1], 0.17)
            self.assertFalse(release_first.is_set())
        finally:
            release_first.set()

    def test_wait_returns_if_preparation_crossed_release_time(self):
        with patch.object(direct.time, 'sleep') as sleep:
            direct.wait_for_release(datetime.date(2000, 1, 1), datetime.time(8, 59, 59))
        sleep.assert_not_called()

    def test_unrelated_403_is_not_treated_as_closed(self):
        session = Mock()
        response = session.get.return_value
        response.url = direct.FORM_URL
        response.status_code = 403
        response.text = 'Forbidden'
        response.raise_for_status.side_effect = requests.HTTPError('Forbidden')
        with self.assertRaises(requests.HTTPError):
            direct.prepare_session(session)

    def test_requires_token_for_success(self):
        entry = {'data': {'createPublishedFormEntry': {'entryToken': 'token', 'errors': None}}}
        self.assertEqual(direct.classify_result(200, entry)[0], 'success')
        entry['data']['createPublishedFormEntry']['entryToken'] = None
        self.assertEqual(direct.classify_result(200, entry)[0], 'unknown')
        self.assertEqual(direct.classify_result(200, {'errors': [{'message': 'error'}]})[0], 'unknown')

    def test_payment_required_is_not_reported_as_success(self):
        result = {'data': {'createPublishedFormEntry': {'entryToken': 'token', 'errors': None,
                                                        'paymentUrl': 'https://example.com'}}}
        self.assertEqual(direct.classify_result(200, result)[0], 'pending')

    def test_local_confirmation_escapes_values_and_identifies_source(self):
        payload = direct.build_payload(self.template, '<Test>', '000', 1, datetime.date(2026, 11, 30),
                                       datetime.time(12, 30), datetime.time(14, 30))
        result = {'data': {'createPublishedFormEntry': {'entryToken': 'token',
                  'redirectUrl': 'https://jinshuju.com/f/vcswPJ/success?e_token=test'}}}
        with tempfile.TemporaryDirectory() as directory, patch.object(direct, 'LOG_DIR', Path(directory)):
            path = direct.save_confirmation(result, payload)
            content = path.read_text(encoding='utf-8')
            self.assertIn('&lt;Test&gt;', content)
            self.assertIn('并非场馆签发', content)
            self.assertIn('2026-11-30 12:30', content)

    def test_confirmation_image_is_saved_as_private_png(self):
        payload = direct.build_payload(self.template, 'Test', '000', 1, datetime.date(2026, 11, 30),
                                       datetime.time(12, 30), datetime.time(14, 30))
        result = {'data': {'createPublishedFormEntry': {'entryToken': 'token'}}}
        with tempfile.TemporaryDirectory() as directory, patch.object(direct, 'RECEIPT_DIR', Path(directory)):
            try:
                path = direct.save_confirmation_image(result, payload)
            except (ImportError, OSError) as exc:
                self.skipTest(f'缺少 Pillow 或中文字体：{exc}')
            self.assertEqual(path.read_bytes()[:8], b'\x89PNG\r\n\x1a\n')
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_success_page_redirect_back_to_form_is_not_confirmation(self):
        session = Mock()
        session.get.return_value.status_code = 302
        session.get.return_value.url = 'https://jinshuju.com/f/vcswPJ/success?e_token=test'
        result = {'data': {'createPublishedFormEntry': {
            'redirectUrl': 'https://jinshuju.com/f/vcswPJ/success?e_token=test'}}}
        self.assertIsNone(direct.save_official_success_page(session, result))
        self.assertFalse(session.get.call_args.kwargs['allow_redirects'])

    def test_official_success_html_is_archived_privately(self):
        session = Mock()
        response = session.get.return_value
        response.status_code = 200
        response.url = 'https://jinshuju.com/f/vcswPJ/success?e_token=test'
        response.headers = {'Content-Type': 'text/html; charset=utf-8'}
        response.content = b'<html>official page</html>'
        result = {'data': {'createPublishedFormEntry': {
            'redirectUrl': 'https://jinshuju.com/f/vcswPJ/success?e_token=test'}}}
        with tempfile.TemporaryDirectory() as directory, patch.object(direct, 'LOG_DIR', Path(directory)):
            path = direct.save_official_success_page(session, result)
            self.assertEqual(path.read_bytes(), response.content)
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_official_data_snapshot_uses_server_fields_and_escapes_text(self):
        success = {'entry_value': {'field_2': '<Test>', 'field_3': '000', 'field_12': 6.0,
                                  'field_13': 'DMex', 'reservation_status_fsf_field': '已预约',
                                  'field_8': [{'scheduled_at': '2026-11-29T02:00:00.000Z',
                                               'end_at': '2026-11-29T04:00:00.000Z',
                                               'item_name': '金泽中学1号场地', 'number': 1}]}}
        with tempfile.TemporaryDirectory() as directory, patch.object(direct, 'LOG_DIR', Path(directory)):
            source = Path(directory) / 'official.html'
            source.write_text('GD.successFormData = ' + json.dumps(success, ensure_ascii=False), encoding='utf-8')
            output = direct.save_official_data_snapshot(source)
            text = output.read_text(encoding='utf-8')
            self.assertIn('&lt;Test&gt;', text)
            self.assertIn('2026-11-29 10:00', text)
            self.assertIn('已预约', text)
            self.assertIn('并非原页面截图', text)
            self.assertEqual(output.stat().st_mode & 0o077, 0)

    def test_success_submission_fetches_official_page_with_same_session(self):
        session = Mock()
        response = session.post.return_value
        response.status_code = 200
        response.json.return_value = {'data': {'createPublishedFormEntry': {
            'entryToken': 'token', 'errors': None,
            'redirectUrl': 'https://jinshuju.com/f/vcswPJ/success?e_token=test'}}}
        page = session.get.return_value
        page.status_code = 200
        page.url = 'https://jinshuju.com/f/vcswPJ/success?e_token=test'
        page.headers = {'Content-Type': 'text/html'}
        page.content = b'<html>official</html>'
        payload = direct.build_payload(self.template, 'Test', '000', 1, datetime.date(2026, 11, 30),
                                       datetime.time(12, 30), datetime.time(14, 30))
        with tempfile.TemporaryDirectory() as directory, patch.object(direct, 'LOG_DIR', Path(directory)), \
                patch.object(direct, 'save_confirmation_image'):
            status, _ = direct.submit_once(('https://jinshuju.com/graphql/f/vcswPJ', payload, {}), session)
            self.assertEqual(status, 'success')
            self.assertEqual(len(list(Path(directory).glob('official_*.html'))), 1)
        session.post.assert_called_once()
        session.get.assert_called_once()

    def test_timeout_does_not_retry(self):
        session = Mock()
        session.post.side_effect = requests.Timeout('timeout')
        status, _ = direct.submit_once(('https://jinshuju.com/graphql/f/vcswPJ', {}, {}), session)
        self.assertEqual(status, 'unknown')
        session.post.assert_called_once()

    def test_non_json_response_is_saved_privately_and_remains_unknown(self):
        session = Mock()
        response = session.post.return_value
        response.status_code = 502
        response.json.side_effect = ValueError('not JSON')
        response.content = b'<html>private response</html>'
        on_result = Mock()
        with tempfile.TemporaryDirectory() as directory, patch.object(direct, 'LOG_DIR', Path(directory)):
            with self.assertLogs(direct.logger, level='INFO') as captured:
                status, reason = direct.submit_once(('url', {}, {}), session, on_result)
            files = list(Path(directory).glob('unparsed_*.bin'))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].read_bytes(), response.content)
            self.assertEqual(files[0].stat().st_mode & 0o077, 0)
            self.assertNotIn('private response', '\n'.join(captured.output))
        self.assertEqual(status, 'unknown')
        self.assertIn('HTTP 502', reason)
        on_result.assert_called_once_with('unknown')
        session.post.assert_called_once()

    def test_only_explicit_closed_business_error_is_retryable(self):
        def result(errors, token=None):
            return {'data': {'createPublishedFormEntry': {'entryToken': token, 'errors': errors}}}
        closed = [{'message': '表单尚未开放'}]
        self.assertEqual(direct.classify_result(200, result(closed))[0], 'closed')
        self.assertEqual(direct.classify_result(200, result(closed, 'token'))[0], 'unknown')
        self.assertEqual(direct.classify_result(200, result(closed + [{'message': '场地约满'}]))[0], 'failed')
        self.assertEqual(direct.classify_result(200, {'errors': closed})[0], 'unknown')

    def test_actual_not_opened_response_retries_then_stops_on_quota(self):
        closed = {'data': {'createPublishedFormEntry': {'entryToken': None, 'errors': [
            {'code': 403, 'message': '表单暂未开放', 'path': None,
             'details': {'status': 'not_opened', 'open_info': ['每日开启时间为 09:00-15:00']}}]}}}
        full = {'data': {'createPublishedFormEntry': {'entryToken': None, 'errors': [
            {'code': 400, 'message': '场地名额不足'}]}}}
        session = Mock()
        response_closed, response_full = Mock(), Mock()
        response_closed.status_code = response_full.status_code = 200
        response_closed.json.return_value = closed
        response_full.json.return_value = full
        session.post.side_effect = [response_closed, response_full]
        with patch.object(direct, 'save_receipt'), patch.object(direct.time, 'sleep') as sleep:
            status, _ = direct.submit_until_open(('url', {}, {}), session, 15, 0.2)
        self.assertEqual(status, 'failed')
        self.assertEqual(session.post.call_count, 2)
        sleep.assert_called_once_with(0.2)
        entry = closed['data']['createPublishedFormEntry']
        entry['entryToken'] = 'token'
        self.assertEqual(direct.classify_result(200, closed)[0], 'unknown')
        entry['entryToken'] = None
        entry['errors'].append({'message': '场地名额不足'})
        self.assertEqual(direct.classify_result(200, closed)[0], 'failed')

    @patch.object(direct.time, 'sleep')
    @patch.object(direct, 'submit_once')
    def test_actual_full_quota_response_stops_without_retry(self, submit, sleep):
        error = {'code': 400, 'message': '金盛泽寓1号场地名额不足',
                 'path': ['entry_attributes', 'field_8'],
                 'details': {'error': 'reservation_quota_empty', 'item': '金盛泽寓1号场地'}}
        result = {'data': {'createPublishedFormEntry': {'entryToken': None, 'errors': [error]}}}
        submit.return_value = direct.classify_result(200, result)
        self.assertEqual(direct.submit_until_open(('url', {}, {}), Mock(), 15, 0.5)[0], 'failed')
        submit.assert_called_once()
        sleep.assert_not_called()

    @patch.object(direct.time, 'sleep')
    @patch.object(direct, 'submit_once', side_effect=[('closed', 'closed'), ('success', 'ok')])
    def test_retries_only_after_explicit_closed(self, submit, sleep):
        self.assertEqual(direct.submit_until_open(('url', {}, {}), Mock(), 15, 0.2)[0], 'success')
        self.assertEqual(submit.call_count, 2)
        sleep.assert_called_once_with(0.2)

    def test_concurrent_submissions_stop_and_collect_uncertain_result(self):
        second_started = threading.Event()
        lock = threading.Lock()
        calls = []
        def submit(captured, session, on_result):
            with lock:
                calls.append(session)
                number = len(calls)
            if number == 1:
                self.assertTrue(second_started.wait(2))
                on_result('unknown')
                return 'unknown', 'timeout'
            second_started.set()
            on_result('success')
            return 'success', 'ok'
        with patch.object(direct, 'submit_once', side_effect=submit):
            status, reason = direct.submit_concurrently(('url', {}, {}), requests.Session(),
                                                        1, 0.02, 2, datetime.datetime.now())
        self.assertEqual(status, 'unknown')
        self.assertIn('成功 1 次', reason)
        self.assertEqual(len(calls), 2)
        self.assertIsNot(calls[0], calls[1])

    def test_concurrent_submissions_reuse_cookies_and_stop_on_failure(self):
        cookie_values = []
        def submit(captured, session, on_result):
            cookie_values.append(session.cookies.get('csrf_token'))
            status = 'closed' if len(cookie_values) == 1 else 'failed'
            on_result(status)
            return status, 'quota full'
        session = requests.Session()
        session.cookies.set('csrf_token', 'test-token', domain='jinshuju.com')
        with patch.object(direct, 'submit_once', side_effect=submit):
            status, _ = direct.submit_concurrently(('url', {}, {}), session, 1, 0.02, 2,
                                                    datetime.datetime.now())
        self.assertEqual(status, 'failed')
        self.assertEqual(cookie_values, ['test-token', 'test-token'])

    @patch.object(direct.time, 'sleep')
    @patch.object(direct, 'submit_once', return_value=('unknown', 'timeout'))
    def test_unknown_result_stops_without_retry(self, submit, sleep):
        self.assertEqual(direct.submit_until_open(('url', {}, {}), Mock(), 15, 0.5)[0], 'unknown')
        submit.assert_called_once()
        sleep.assert_not_called()

    @patch.object(direct.time, 'monotonic', side_effect=[0, 15])
    @patch.object(direct, 'submit_once', return_value=('closed', 'closed'))
    def test_stops_when_retry_window_expires(self, submit, clock):
        self.assertEqual(direct.submit_until_open(('url', {}, {}), Mock(), 15, 0.5)[0], 'failed')
        submit.assert_called_once()

    @patch.object(direct.requests, 'Session')
    def test_check_does_not_access_network(self, session):
        self.assertEqual(direct.main(['--date', '2099-01-03', '--release-date', '2099-01-01',
                                      '--start', '12:30', '--end', '14:30', '--check']), 0)
        session.assert_not_called()

    @patch.object(direct, 'submit_concurrently', return_value=('success', 'ok'))
    @patch.object(direct, 'wait_for_release')
    @patch.object(direct, 'prepare_session', return_value={})
    @patch.object(direct.requests, 'Session')
    def test_submit_prepares_then_waits_then_submits_once(self, session, prepare, wait, submit):
        events = []
        prepare.side_effect = lambda _: events.append('prepare') or {}
        wait.side_effect = lambda *_: events.append('wait')
        submit.side_effect = lambda *a, **kw: (events.append('submit') or ('success', 'ok'))
        with patch.object(direct, 'prepare_and_wait', wraps=direct.prepare_and_wait) as prepare_wait:
            self.assertEqual(direct.main(['--date', '2000-01-03', '--release-date', '2000-01-01',
                                          '--start', '12:30', '--end', '14:30']), 0)
        self.assertEqual(submit.call_args.args[2:5], (15.0, 0.202, 3))
        self.assertEqual(prepare_wait.call_args.args[-1], 0.205)
        self.assertEqual(events, ['prepare', 'wait', 'submit'])
        wait.assert_called_once_with(datetime.date(2000, 1, 1), datetime.time(8, 59, 59))
        submit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
