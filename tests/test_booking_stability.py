import itertools
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException

import jinze_rob as booking


class ImmediateWait:
    def __init__(self, driver, timeout, **kwargs):
        self.driver = driver

    def until(self, condition):
        for _ in range(5):
            result = condition(self.driver)
            if result:
                return result
        raise TimeoutException()


def element(text='', **attributes):
    item = Mock()
    item.text = text
    item.get_attribute.side_effect = lambda name: attributes.get(name)
    item.is_displayed.return_value = True
    item.is_enabled.return_value = True
    return item


class BookingTests(unittest.TestCase):
    def test_pause_starts_refresh_before_release(self):
        driver = Mock()
        now = datetime.datetime.combine(datetime.date.today(), datetime.time(8, 59, 58))
        with patch.object(booking.datetime, 'datetime', wraps=datetime.datetime) as clock:
            clock.now.return_value = now
            booking.pause(driver, '08:59:58.000', '09:00:00.050')
        driver.refresh.assert_called_once()
        driver.find_elements.assert_not_called()

    def test_pause_after_release_uses_loaded_page(self):
        driver = Mock()
        now = datetime.datetime.combine(datetime.date.today(), datetime.time(9, 0, 1))
        with patch.object(booking.datetime, 'datetime', wraps=datetime.datetime) as clock:
            clock.now.return_value = now
            booking.pause(driver, '08:59:58.000', '09:00:00.050')
        driver.refresh.assert_not_called()

    def test_refresh_wait_preserves_partial_rendering(self):
        empty = [None] * 4
        partial = [object(), None, None, None]
        self.assertEqual(booking.form_refresh_wait(empty, '表单未开放', 0.5), 0.5)
        self.assertEqual(booking.form_refresh_wait(partial, '表单未开放', 0.5), booking.FORM_RENDER_WAIT)
        self.assertEqual(booking.form_refresh_wait(empty, None, 0.5), booking.FORM_RENDER_WAIT)

    def test_partial_form_is_missing_required_fields(self):
        fields = []
        for name in ('姓名', '手机', '同行人数', '预约项目'):
            field = Mock()
            field.find_element.return_value.text = name
            fields.append(field)
        self.assertIsNone(booking.match_form_fields(fields[:3])[3])
        self.assertEqual(booking.match_form_fields(fields), fields)

    def test_invalid_numeric_arguments(self):
        for option, value in [('--time', '0'), ('--court', '-1'), ('--date', '-1'), ('--num', '0')]:
            with self.subTest(option=option), self.assertRaises(SystemExit):
                booking.parser.parse_args([option, value])
        self.assertEqual(booking.parser.parse_args(['--date', '0']).date, 0)

    def test_disabled_on_slot_or_parent(self):
        parent = element(**{'aria-disabled': 'true'})
        slot = element()
        slot.find_element.return_value = parent
        self.assertTrue(booking.is_disabled(slot))
        parent.get_attribute.side_effect = lambda name: None
        slot.get_attribute.side_effect = lambda name: {'aria-disabled': 'true'}.get(name)
        self.assertTrue(booking.is_disabled(slot))

    @patch.object(booking, 'WebDriverWait', ImmediateWait)
    def test_time_waits_for_loaded_and_enabled_target(self):
        parent = element()
        slot = element('19:00 - 20:00')
        slot.find_element.return_value = parent
        slot.get_attribute.side_effect = itertools.chain([None, 'true'], itertools.repeat(None))
        time_list = Mock()
        time_list.find_elements.side_effect = [[], [slot], [slot], [slot]]
        court = Mock()
        court.find_element.return_value = time_list
        args = SimpleNamespace(time=1)
        self.assertIs(booking.wait_for_time_slot(Mock(), court, args), slot)
        self.assertEqual(time_list.find_elements.call_count, 4)

    @patch.object(booking, 'WebDriverWait', ImmediateWait)
    def test_time_does_not_select_disabled(self):
        slot = element('19:00', **{'aria-disabled': 'true'})
        slot.find_element.return_value = element()
        court = Mock()
        court.find_element.return_value.find_elements.return_value = [slot]
        with self.assertRaises(TimeoutException):
            booking.wait_for_time_slot(Mock(), court, SimpleNamespace(time=1))

    @patch.object(booking, 'WebDriverWait', ImmediateWait)
    def test_date_waits_through_disabled_and_stale_states(self):
        disabled = element('日期', **{'class': 'is-disabled'})
        ready = element('日期', **{'class': 'is-selectable', 'title': '2026年11月28日'})
        court = Mock()
        court.find_elements.side_effect = [StaleElementReferenceException(), [disabled], [ready], [ready]]
        self.assertTrue(booking.select_date(Mock(), court, '2026年11月28日', '2026年11月'))
        ready.click.assert_called_once()

    @patch.object(booking, 'WebDriverWait', ImmediateWait)
    def test_submission_requires_new_success_message(self):
        driver = Mock()
        driver.find_elements.return_value = []
        driver.find_element.return_value.text = '预约成功'
        self.assertEqual(booking.wait_for_submission_result(driver), (True, ''))
        success, reason = booking.wait_for_submission_result(driver, ('预约成功',))
        self.assertFalse(success)
        self.assertIn('超时', reason)
        driver.find_element.return_value.text = '提交失败'
        success, _ = booking.wait_for_submission_result(driver)
        self.assertFalse(success)
        driver.find_elements.return_value = [element('时段已满')]
        self.assertEqual(booking.wait_for_submission_result(driver), (False, '时段已满'))


if __name__ == '__main__':
    unittest.main()
