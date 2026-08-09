import os
import sys

if sys.platform == 'win32':
    os.system('chcp 65001 > nul')
    sys.stdout.reconfigure(encoding='utf-8')

import time
import datetime
import random
import argparse
import logging

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.common.exceptions import NoSuchElementException, TimeoutException, WebDriverException
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

FORM_URL = 'https://jinshuju.com/f/vcswPJ'
FORM_RENDER_WAIT = 3.0
FORM_CLOSED_REFRESH_WAIT = 1.0
FORM_CLOSED_REFRESH_JITTER = 0.2
FORM_STATE_CHECK_INTERVAL = 0.25
FORM_LOAD_TIMEOUT = 30.0
DATE_STATUS_TIMEOUT = 3.0
CRITICAL_POLL_FREQUENCY = 0.05
FORM_CLOSED_MARKERS = (
    '表单尚未开放',
    '表单未开放',
    '表单尚未开始',
    '表单未开始',
    '距开始',
)


# ============ 命令行参数 ============
parser = argparse.ArgumentParser('Badminton_Tennis')
parser.add_argument('--usr', type=str, default='于洋')
parser.add_argument('--phone', type=str, default='18217505025')
parser.add_argument('--num', type=int, default=6)
parser.add_argument('--type', type=str, default='羽毛球')
parser.add_argument('--court', type=int, default=3, help='场地编号（页面上的第几个）')
parser.add_argument('--date', type=int, default=3, help='从今天往后第几天')
parser.add_argument('--time', type=int, default=1, help='时段编号（第几个可选项）')
parser.add_argument('--dry-run', action='store_true', help='完成选择但不提交预约')
args = parser.parse_args()


# ============ 工具函数 ============

def pause(driver, early_time, release_time):
    """提前刷新一次；若表单未开放，在正式放行时间补刷。"""
    early_target = datetime.datetime.combine(
        datetime.date.today(),
        datetime.datetime.strptime(early_time, '%H:%M:%S.%f').time()
    )
    release_target = datetime.datetime.combine(
        datetime.date.today(),
        datetime.datetime.strptime(release_time, '%H:%M:%S.%f').time()
    )

    if datetime.datetime.now() >= release_target:
        logger.info('开始时间已过，使用当前已加载页面直接执行')
        return time.monotonic()

    logger.info(
        '页面已预加载，计划 %s 提前刷新；若未开放，%s 补刷',
        early_time,
        release_time,
    )
    while True:
        remaining = (early_target - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            break
        if remaining > 10:
            time.sleep(min(remaining - 10, 60))
        elif remaining > 1:
            time.sleep(min(0.25, remaining - 1))
        elif remaining > 0.1:
            time.sleep(0.01)
        else:
            time.sleep(0.002)

    critical_started = time.monotonic()
    logger.info('到达提前刷新时间，执行第一次刷新')
    driver.refresh()
    logger.info('提前刷新已返回，检查表单是否开放')

    while True:
        if driver.find_elements(By.XPATH, "//div[@data-api-code]"):
            logger.info('提前刷新后表单已开放，立即进入填写流程')
            return critical_started

        remaining = (release_target - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(CRITICAL_POLL_FREQUENCY, remaining))

    logger.info('提前刷新后仍未发现表单，到达正式放行时间，执行补刷')
    driver.refresh()
    logger.info('正式放行补刷已返回，等待表单渲染')
    return critical_started


def configure_fast_loading(driver):
    """屏蔽不影响表单操作的统计资源，失败时保持正常加载。"""
    try:
        driver.execute_cdp_cmd('Network.enable', {})
        driver.execute_cdp_cmd(
            'Network.setBlockedURLs',
            {
                'urls': [
                    '*://www.google-analytics.com/*',
                    '*://www.googletagmanager.com/*',
                    '*://hm.baidu.com/*',
                    '*://js-agent.newrelic.com/*',
                    '*://bam.nr-data.net/*',
                ]
            },
        )
        logger.info('已屏蔽图片和非必要统计资源')
    except WebDriverException as e:
        logger.warning('资源加速配置失败，将使用正常加载模式：%s', e)


def find_form_closed_marker(driver):
    """仅识别页面明确展示的未开放状态，避免把普通说明文字当成关闭。"""
    try:
        body_text = driver.find_element(By.TAG_NAME, 'body').text
    except (NoSuchElementException, WebDriverException):
        return None
    return next((marker for marker in FORM_CLOSED_MARKERS if marker in body_text), None)


def select_date(driver, court, target_date, target_month):
    """点击选择目标日期。"""
    month_xpath = (
        ".//div[contains(@class, 'reservation-calendar-tbody') "
        f"and @title='{target_month}']"
    )
    date_xpath = f"{month_xpath}//div[@title='{target_date}']"
    try:
        wait = WebDriverWait(driver, 10, poll_frequency=CRITICAL_POLL_FREQUENCY)
        elements = wait.until(lambda _: court.find_elements(By.XPATH, date_xpath))
        if len(elements) != 1:
            logger.error('日期定位异常：%s 在目标月份匹配到 %s 个元素', target_date, len(elements))
            return False

        element = elements[0]
        cell_class = element.get_attribute('class') or ''
        if 'is-selectable' in cell_class and 'is-disabled' in cell_class and 'is-make-full' not in cell_class:
            logger.info('日期余量仍在加载：%s，等待状态稳定', target_date)
            try:
                WebDriverWait(
                    driver,
                    DATE_STATUS_TIMEOUT,
                    poll_frequency=CRITICAL_POLL_FREQUENCY,
                ).until(
                    lambda _: 'is-make-full' in (element.get_attribute('class') or '')
                    or not all(
                        state in (element.get_attribute('class') or '')
                        for state in ('is-selectable', 'is-disabled')
                    )
                )
            except TimeoutException:
                logger.error(
                    '日期状态等待超时：%s 在 %.1f 秒后仍为加载/禁用状态，class=%s',
                    target_date,
                    DATE_STATUS_TIMEOUT,
                    element.get_attribute('class') or '',
                )
                return False

        cell_class = element.get_attribute('class') or ''
        cell_text = ' '.join(element.text.split())
        if 'is-make-full' in cell_class:
            logger.error('日期不可预约：%s 已约满，页面状态=%s', target_date, cell_text or '约满')
            return False
        if 'is-disabled' in cell_class or 'is-selectable' not in cell_class:
            logger.error('日期不可预约：%s 当前被禁用，class=%s', target_date, cell_class)
            return False

        wait.until(lambda _: element.is_displayed() and element.is_enabled())
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
        try:
            element.click()
        except Exception:
            driver.execute_script("arguments[0].click();", element)
        logger.info('成功选中日期：%s', element.get_attribute('title'))
    except Exception as e:
        selectable = court.find_elements(
            By.XPATH,
            f"{month_xpath}//div[contains(@class, 'is-selectable')]",
        )
        available_dates = sorted({ele.get_attribute('title') for ele in selectable})
        logger.error(
            '日期选择失败：目标=%s，可选日期=%s，错误=%s',
            target_date,
            available_dates or '无',
            e,
        )
        return False
    return True


# ============ 主流程 ============

def fill_in_form(driver, args):
    target = datetime.datetime.now() + datetime.timedelta(days=args.date)
    target_date = f'{target.year}年{target.month}月{target.day}日'
    target_month = f'{target.year}年{target.month:02d}月'
    logger.info(
        '开始预约：项目=%s，场地序号=%s，日期=%s，时段序号=%s，dry_run=%s',
        args.type,
        args.court,
        target_date,
        args.time,
        args.dry_run,
    )

    preload_started = time.monotonic()
    driver.get(FORM_URL)
    logger.info('预约页面预加载完成，耗时 %.3f 秒', time.monotonic() - preload_started)

    # 9 点前先预加载；提前刷新一次，未开放则在正式放行时间补刷。
    critical_started = pause(driver, '08:59:59.500', '09:00:00.050')

    # 等待页面表单加载
    load_started = time.monotonic()
    render_started = load_started
    next_state_check = load_started
    closed_marker = None
    closed_refresh_wait = (
        FORM_CLOSED_REFRESH_WAIT
        + random.uniform(0, FORM_CLOSED_REFRESH_JITTER)
    )
    load_attempts = 0
    while True:
        try:
            elements = driver.find_elements(By.XPATH, "//div[@data-api-code]")
            if not elements:
                now = time.monotonic()
                if now - load_started > FORM_LOAD_TIMEOUT:
                    logger.error('表单加载失败：%.0f 秒内始终未找到 data-api-code 字段', FORM_LOAD_TIMEOUT)
                    return False

                if now >= next_state_check:
                    detected_marker = find_form_closed_marker(driver)
                    if detected_marker and detected_marker != closed_marker:
                        logger.info(
                            '检测到页面明确未开放：%s；采用 %.1f-%.1f 秒错峰刷新',
                            detected_marker,
                            FORM_CLOSED_REFRESH_WAIT,
                            FORM_CLOSED_REFRESH_WAIT + FORM_CLOSED_REFRESH_JITTER,
                        )
                    closed_marker = detected_marker
                    next_state_check = now + FORM_STATE_CHECK_INTERVAL

                # 明确未开放时快速刷新；可能仍在渲染时保留完整保护窗口。
                refresh_wait = closed_refresh_wait if closed_marker else FORM_RENDER_WAIT
                if now - render_started < refresh_wait:
                    time.sleep(CRITICAL_POLL_FREQUENCY)
                    continue

                load_attempts += 1
                if closed_marker:
                    logger.warning(
                        '页面仍明确未开放，第 %s 次快速错峰刷新',
                        load_attempts,
                    )
                else:
                    logger.warning(
                        '页面可能仍在加载，已保护等待 %.1f 秒，第 %s 次节流刷新',
                        FORM_RENDER_WAIT,
                        load_attempts,
                    )
                driver.refresh()
                render_started = time.monotonic()
                next_state_check = render_started
                closed_marker = None
                closed_refresh_wait = (
                    FORM_CLOSED_REFRESH_WAIT
                    + random.uniform(0, FORM_CLOSED_REFRESH_JITTER)
                )
                continue
            logger.info(
                '表单加载完成：发现 %s 个字段，放行后耗时 %.3f 秒',
                len(elements),
                time.monotonic() - critical_started,
            )
            break
        except (NoSuchElementException, TimeoutException, WebDriverException) as e:
            if time.monotonic() - load_started > FORM_LOAD_TIMEOUT:
                logger.error('表单加载失败：持续发生浏览器错误，最后错误=%s', e)
                return False
            logger.warning('读取表单时暂时出错，继续等待当前页面渲染：%s', e)
            time.sleep(CRITICAL_POLL_FREQUENCY)

    # 匹配表单字段
    data = [args.usr, args.phone, args.num, args.type]
    names = ['姓名', '手机', '同行人数', '预约项目']
    items = [None] * 4

    for ele in elements:
        try:
            label = ele.find_element(By.XPATH, ".//label[@title]//span").text
        except NoSuchElementException:
            continue
        for i, name in enumerate(names):
            if name in label:
                items[i] = ele

    missing_fields = [names[i] for i, item in enumerate(items) if item is None]
    if missing_fields:
        logger.error('表单结构不匹配：未找到字段 %s', '、'.join(missing_fields))
        return False

    # 填写姓名、手机、同行人数
    for i in range(3):
        items[i].find_element(By.XPATH, ".//input").send_keys(data[i])
    logger.info('已填写姓名、手机、同行人数')

    # 选择项目
    project_selected = False
    project_choices = []
    for ele in items[3].find_elements(By.XPATH, ".//div[@data-value]"):
        radio = ele.find_element(By.XPATH, ".//input[@type='radio']")
        label = ele.find_element(By.XPATH, ".//span[@class='other-choice-option-name']")
        project_choices.append(label.text)
        if label.text == data[3]:
            if not radio.is_selected():
                radio.click()
            project_selected = True
            break
    if not project_selected:
        logger.error('项目选择失败：目标=%s，页面选项=%s', data[3], project_choices)
        return False
    logger.info('已选择项目：%s', data[3])

    # 选择场地
    try:
        field = WebDriverWait(driver, 10, poll_frequency=CRITICAL_POLL_FREQUENCY).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, 'div.reservation-field'))
        )
        courts = field.find_elements(By.XPATH, "./div")
        if not 1 <= args.court <= len(courts):
            logger.error('场地序号越界：目标=%s，页面共 %s 个场地', args.court, len(courts))
            return False
        court = courts[args.court - 1]
        court_name = court.find_element(By.CSS_SELECTOR, '.reservation-item-option__name').text
        court.find_element(By.CSS_SELECTOR, 'a.reservation-item-option-bar__right').click()
        logger.info('已展开场地：序号=%s，名称=%s', args.court, court_name)
    except Exception as e:
        logger.error('场地选择失败：场地序号=%s，错误=%s', args.court, e)
        return False

    # 选择日期
    if not select_date(driver, court, target_date, target_month):
        return False

    # 选择时间
    try:
        time_list = WebDriverWait(driver, 10, poll_frequency=CRITICAL_POLL_FREQUENCY).until(
            lambda _: court.find_element(By.CSS_SELECTOR, 'div.with-calendar-time-range-list')
        )
    except Exception as e:
        logger.error('时段列表加载失败：日期=%s，错误=%s', target_date, e)
        return False

    time_slots = time_list.find_elements(By.CSS_SELECTOR, 'a.time-range-item')
    if len(time_slots) < args.time:
        empty_text = ' '.join(time_list.text.split())
        logger.error(
            '时段不存在：场地=%s，目标序号=%s，页面时段数=%s，页面提示=%s',
            args.court,
            args.time,
            len(time_slots),
            empty_text or '无',
        )
        return False

    slot = time_slots[args.time - 1]
    slot_text = ' '.join(slot.text.split()) or f'第{args.time}时段'

    # 检查 disabled
    slot_class = (slot.get_attribute('class') or '') + (slot.get_attribute('aria-disabled') or '')
    parent_class = slot.find_element(By.XPATH, '..').get_attribute('class') or ''
    if any(kw in slot_class.lower() or kw in parent_class.lower() for kw in ['disabled', 'soldout', 'unavailable']):
        logger.error(
            '时段不可预约：场地=%s，时段=%s，class=%s，父级class=%s',
            args.court,
            slot_text,
            slot_class,
            parent_class,
        )
        return False

    try:
        slot.click()
        WebDriverWait(driver, 3, poll_frequency=CRITICAL_POLL_FREQUENCY).until(
            lambda _: 'is-selected' in (slot.get_attribute('class') or '').split()
        )
    except Exception as e:
        logger.error('时段点击失败：场地=%s，时段=%s，错误=%s', args.court, slot_text, e)
        return False

    logger.info('已选择时段：序号=%s，时间=%s', args.time, slot_text)
    logger.info('从放行到选中时段共耗时 %.3f 秒', time.monotonic() - critical_started)

    if args.dry_run:
        logger.info('[DRY-RUN] 场地和时段选择验证成功，未提交真实预约')
        return True

    # 提交
    submit_btn = driver.find_element(By.CSS_SELECTOR, 'button.published-form__submit')
    original_url = driver.current_url
    submit_btn.click()
    logger.info('已点击提交，等待结果页面')

    # 等待跳转
    try:
        WebDriverWait(driver, 10).until(lambda d: d.current_url != original_url)
    except TimeoutException:
        messages = driver.find_elements(
            By.CSS_SELECTOR,
            '.ant-form-item-explain-error, .ant-message-notice-content, [role="alert"]',
        )
        error_messages = [' '.join(ele.text.split()) for ele in messages if ele.text.strip()]
        logger.error(
            '提交后未进入结果页：当前URL=%s，页面提示=%s',
            driver.current_url,
            error_messages or '无可见错误提示',
        )
        return False

    # 截图
    screenshot_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'court_pic')
    os.makedirs(screenshot_dir, exist_ok=True)

    timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f'{timestamp}_场地{args.court}_时段{args.time}_{args.usr}.png'
    filepath = os.path.join(screenshot_dir, filename)
    driver.get_screenshot_as_file(filepath)

    logger.info('抢场成功：场地=%s，时段=%s，预约人=%s', args.court, slot_text, args.usr)
    logger.info('结果截图已保存：%s', filepath)
    return True


def main():
    options = webdriver.ChromeOptions()
    options.page_load_strategy = 'eager'
    options.add_experimental_option('detach', True)
    options.add_experimental_option('excludeSwitches', ['enable-logging'])
    options.add_experimental_option(
        'prefs',
        {'profile.managed_default_content_settings.images': 2},
    )
    # chrome_driver_path = 'D:/rob_court/chromedriver-win64/chromedriver.exe'  # 当driver路径出错时手动设置
    # driver = webdriver.Chrome(service=Service(executable_path=chrome_driver_path), options=options)  # 当service路径出错时手动设置
    driver = None
    try:
        chrome_started = time.monotonic()
        driver = webdriver.Chrome(options=options)
        driver.maximize_window()
        logger.info('Chrome 启动完成，耗时 %.3f 秒', time.monotonic() - chrome_started)
        configure_fast_loading(driver)
        success = fill_in_form(driver, args)
        if not success:
            logger.error('本次预约流程失败，请根据上方最后一条 ERROR 定位原因')
            return 1
        return 0
    except WebDriverException as e:
        logger.exception('浏览器启动或运行失败：%s', e)
        return 1
    finally:
        if driver is not None and args.dry_run:
            driver.quit()


if __name__ == '__main__':
    sys.exit(main())
