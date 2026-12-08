"""用记录的模板和 HTTP 会话直接预约；可选择仅检查。"""
import argparse
import copy
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import datetime
import html
from html.parser import HTMLParser
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4

import requests

logging.basicConfig(level=logging.INFO, format='%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger(__name__)
SCRIPT_DIR = Path(__file__).resolve().parent
TEMPLATE = SCRIPT_DIR / 'booking_template.json'
CONFIG = SCRIPT_DIR / 'booking_config.local.json'
RECEIPT_DIR = SCRIPT_DIR / 'court_receipts'
LOG_DIR = Path(os.environ.get('ROB_COURT_LOG_DIR', SCRIPT_DIR / 'court_logs' / datetime.date.today().isoformat()))
FORM_URL = 'https://jinshuju.com/f/vcswPJ'
ZONE = datetime.timezone(datetime.timedelta(hours=8))
DEFAULT_REQUEST_START = datetime.time(8, 59, 59)
DEFAULT_OPEN_TIME = datetime.time(9, 0)
DEFAULT_RETRY_INTERVAL = 0.202
DEFAULT_PAGE_INTERVAL = 0.205
CLOSED_MARKERS = ('表单暂未开放', '表单尚未开放', '表单未开放', '表单尚未开始',
                  '表单未开始', '尚未到开放时间', '未到开放时间')
COURT_NAMES = {
    '6U4i': '金盛泽寓 1 号场地', 'qKqt': '金泽中学 1 号场地',
    'HZnm': '金泽镇社区文化活动中心 1 号场地',
    'DLVq': '金泽镇社区文化活动中心 2 号场地',
    'x1F7': '金泽镇社区文化活动中心 3 号场地',
}


def load_defaults(path=CONFIG):
    if not path.exists():
        return {}
    with path.open(encoding='utf-8') as file:
        data = json.load(file)
    defaults = data.get('defaults', {})
    if not isinstance(defaults, dict):
        raise ValueError('本地配置的 defaults 必须是对象')
    return defaults


def classify_result(status, result):
    if not isinstance(result, dict):
        return 'unknown', '响应格式不符合预期'
    if result.get('errors'):
        return 'unknown', '服务器返回 GraphQL 错误，请核实预约记录'
    if not 200 <= status < 300:
        return 'unknown', f'HTTP 状态 {status}，服务器是否处理成功无法确认'
    data = result.get('data') or {}
    entry = data.get('createPublishedFormEntry') if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        return 'unknown', '缺少提交结果'
    if entry.get('errors'):
        errors = entry['errors']
        if entry.get('entryToken'):
            return 'unknown', '响应同时包含记录令牌和错误，请核实预约记录'
        if (isinstance(errors, list) and errors
                and all(isinstance(error, dict) and isinstance(error.get('message'), str)
                        and any(marker in error['message'] for marker in CLOSED_MARKERS)
                        for error in errors)):
            return 'closed', '服务器明确表示表单尚未开放'
        return 'failed', str(errors)
    if entry.get('entryToken'):
        if entry.get('paymentUrl'):
            return 'pending', '服务器返回记录令牌，但还需要完成支付'
        return 'success', '服务器返回预约记录令牌'
    return 'unknown', '服务器没有返回预约记录令牌'


def save_receipt(result):
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = LOG_DIR / f'{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.json'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    return path


def save_unparsed_response(content):
    """保存无法解析的响应正文；内容可能包含敏感信息。"""
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = LOG_DIR / f'unparsed_{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.bin'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as file:
        file.write(content)
    return path


def save_confirmation(result, payload):
    """生成本地记录；说明它来自服务器响应而非场馆签发的凭证。"""
    entry = result['data']['createPublishedFormEntry']
    fields = payload['variables']['input']['entryAttributes']
    slot = fields['field_8'][0]
    name = str(fields.get('field_2', ''))
    court_code = str(slot.get('api_code', ''))
    court = COURT_NAMES.get(court_code, f'场地标识 {court_code}')
    start = datetime.datetime.fromisoformat(slot['scheduled_at'])
    end = datetime.datetime.fromisoformat(slot['end_at'])
    redirect = entry.get('redirectUrl') or ''
    parsed = urlsplit(redirect)
    link = ''
    if parsed.scheme == 'https' and parsed.hostname == 'jinshuju.com' and parsed.path == '/f/vcswPJ/success':
        link = ('<p><a href="' + html.escape(redirect, quote=True)
                + '">尝试打开金数据成功页面</a>（页面可能要求原会话）</p>')
    page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>预约记录</title><body>
<h1>预约记录</h1><p>服务器返回预约记录令牌，未返回表单错误。</p>
<p>预约人：{html.escape(name)}</p><p>场地：{html.escape(court)}</p>
<p>时间：{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}（中国时间）</p>
<p>记录令牌：{html.escape(str(entry['entryToken']))}</p>{link}
<p>本页面由本地程序根据服务器响应生成，并非场馆签发的电子凭证。若需要入场凭证，请以金数据页面、通知或场馆确认为准。</p>
<p>此页面包含预约信息，请勿公开分享。</p></body></html>'''
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = LOG_DIR / f'{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.html'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as file:
        file.write(page)
    return path


def save_confirmation_image(result, payload):
    """将服务器响应和提交信息绘制为本地记录图片。"""
    from PIL import Image, ImageDraw, ImageFont

    fonts = (
        Path('/System/Library/Fonts/STHeiti Light.ttc'),
        Path('C:/Windows/Fonts/msyh.ttc'),
        Path('C:/Windows/Fonts/simhei.ttf'),
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
    )
    font_path = next((str(path) for path in fonts if path.exists()), None)
    if not font_path:
        raise OSError('未找到支持中文的字体')
    def font(size):
        return ImageFont.truetype(font_path, size)
    entry = result['data']['createPublishedFormEntry']
    fields = payload['variables']['input']['entryAttributes']
    slot = fields['field_8'][0]
    start = datetime.datetime.fromisoformat(slot['scheduled_at'])
    end = datetime.datetime.fromisoformat(slot['end_at'])
    court = COURT_NAMES.get(slot['api_code'], f"场地标识 {slot['api_code']}")
    canvas = Image.new('RGB', (960, 1150), '#f2f5f2')
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((64, 55, 896, 1095), radius=24, fill='white')
    draw.text((120, 115), '预约记录', font=font(58), fill='#20382d')
    draw.text((120, 200), '服务器已返回预约记录令牌', font=font(27), fill='#46735a')
    draw.line((120, 265, 840, 265), fill='#e3eae5', width=2)
    rows = (
        ('预约人', str(fields.get('field_2', ''))),
        ('场地', court),
        ('日期', start.strftime('%Y-%m-%d')),
        ('时间', f"{start:%H:%M} – {end:%H:%M}（中国时间）"),
        ('记录令牌', str(entry['entryToken'])),
    )
    for i, (label, value) in enumerate(rows):
        y = 305 + i * 120
        draw.text((120, y), label, font=font(24), fill='#72837a')
        draw.text((120, y + 38), value, font=font(34), fill='#20382d')
    draw.line((120, 925, 840, 925), fill='#e3eae5', width=2)
    draw.text((120, 960), '本地生成的预约记录，非场馆官方凭证', font=font(23), fill='#66776d')
    draw.text((120, 1005), '入场请以金数据通知或场馆确认为准', font=font(23), fill='#66776d')
    RECEIPT_DIR.mkdir(mode=0o700, exist_ok=True)
    path = RECEIPT_DIR / f'{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.png'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as file:
        canvas.save(file, format='PNG')
    return path


def save_official_success_page(session, result):
    """同会话获取并保存官方成功页源码，不将重定向页面当作凭证。"""
    entry = result['data']['createPublishedFormEntry']
    url = entry.get('redirectUrl') or ''
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.hostname != 'jinshuju.com' or parsed.path != '/f/vcswPJ/success':
        return None
    try:
        response = session.get(url, timeout=10, allow_redirects=False)
        final = urlsplit(response.url)
        if (response.status_code != 200 or final.scheme != 'https'
                or final.hostname != 'jinshuju.com' or final.path != '/f/vcswPJ/success'
                or 'text/html' not in response.headers.get('Content-Type', '').lower()
                or not response.content):
            return None
        LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = LOG_DIR / f'official_{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.html'
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as file:
            file.write(response.content)
        return path
    except requests.RequestException:
        return None


def save_official_data_snapshot(official_path):
    """从官方成功页内嵌数据生成可离线查看的本地快照。"""
    source = official_path.read_text(encoding='utf-8')
    marker = 'GD.successFormData = '
    position = source.find(marker)
    if position < 0:
        raise ValueError('官方页面未包含预期的成功数据')
    data, _ = json.JSONDecoder().raw_decode(source[position + len(marker):])
    fields = data['entry_value']
    slots = fields['field_8']
    if not isinstance(slots, list) or len(slots) != 1:
        raise ValueError('官方页面的场地数据不符合预期')
    slot = slots[0]
    start = datetime.datetime.fromisoformat(slot['scheduled_at'].replace('Z', '+00:00')).astimezone(ZONE)
    end = datetime.datetime.fromisoformat(slot['end_at'].replace('Z', '+00:00')).astimezone(ZONE)
    name = html.escape(str(fields['field_2']))
    phone = html.escape(str(fields['field_3']))
    count = fields['field_12']
    people = html.escape(str(int(count) if isinstance(count, (int, float)) and int(count) == count else count))
    item = html.escape(str(slot['item_name']))
    status = html.escape(str(fields['reservation_status_fsf_field']))
    project = '羽毛球' if fields['field_13'] == 'DMex' else html.escape(str(fields['field_13']))
    page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>预约成功 - 本地快照</title>
<style>body{{font-family:-apple-system,BlinkMacSystemFont,"Microsoft YaHei",sans-serif;
background:linear-gradient(115deg,#d6f3ff 0 53%,#ffe3df 53%);color:#242424;margin:0;padding:40px 16px}}
main{{max-width:700px;margin:auto}}section{{background:white;border-radius:12px;margin-bottom:16px;
box-shadow:0 1px 4px #0001;overflow:hidden}}.banner{{height:150px;background:linear-gradient(112deg,#53c2ee 0 61%,#ff958f 61%)}}
.summary{{text-align:center;padding:35px 20px}}.check{{font-size:36px;color:#69b800}}h1{{font-size:22px;font-weight:500}}
h2{{font-size:18px;margin:0;padding:22px 28px;border-bottom:1px solid #eee}}.details{{padding:20px 28px}}
dt{{font-size:14px;font-weight:bold;margin-top:24px}}dd{{background:#f7f7f7;border:1px solid #eee;
border-radius:6px;margin:10px 0 0;padding:14px}}small{{display:block;color:#666;line-height:1.6;padding:0 12px 20px}}
</style><main><section><div class="banner"></div><div class="summary"><div class="check">● ✓</div>
<h1>金泽镇运动场地预约（试运行）</h1><p>预约成功</p><p>{item}（{start:%Y-%m-%d %H:%M}–{end:%H:%M}）</p></div></section>
<section><h2>我的填写</h2><dl class="details"><dt>姓名</dt><dd>{name}</dd><dt>手机</dt><dd>{phone}</dd>
<dt>同行人数</dt><dd>{people}</dd><dt>预约项目</dt><dd>{project}</dd><dt>场地预约</dt>
<dd>预约项目：{item}<br>预约时间：{start:%Y-%m-%d %H:%M}–{end:%H:%M}<br>名额：{html.escape(str(slot['number']))}</dd>
<dt>预约状态</dt><dd>{status}</dd></dl></section>
<small>本地快照：内容取自金数据返回的成功页面，版式由本程序生成，并非原页面截图。包含个人信息，请勿公开分享。</small></main></html>'''
    path = LOG_DIR / f'snapshot_{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.html'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as file:
        file.write(page)
    return path


def submit_once(captured, session, on_result=None):
    url, payload, source_headers = captured
    allowed = ('content-type', 'x-csrf-token', 'user-agent', 'origin', 'referer')
    headers = {key: value for key, value in source_headers.items() if key.lower() in allowed}
    start = time.monotonic()
    try:
        response = session.post(url, json=payload, headers=headers, timeout=20)
    except requests.RequestException as exc:
        if on_result:
            on_result('unknown')
        logger.warning('预约请求发生 %s，服务器是否处理成功无法确认', type(exc).__name__)
        return 'unknown', f'请求异常：{exc}；可能已提交，请先核实，不要重试'
    logger.info('HTTP 提交及响应耗时 %.3f 秒', time.monotonic() - start)
    try:
        result = response.json()
        if isinstance(result, list):
            result = result[0] if len(result) == 1 else None
    except ValueError:
        if on_result:
            on_result('unknown')
        logger.warning('服务器响应不是 JSON（HTTP %s）；预约结果无法确认', response.status_code)
        try:
            path = save_unparsed_response(response.content)
            logger.info('原始响应已保存：%s（可能包含敏感信息，请勿分享）', path)
        except OSError as exc:
            logger.warning('原始响应保存失败：%s', exc)
        return 'unknown', f'服务器响应不是 JSON（HTTP {response.status_code}）；请先核实，不要重试'
    status, reason = classify_result(response.status_code, result)
    if on_result:
        on_result(status)
    if status in ('unknown', 'pending'):
        logger.warning('预约结果 %s：%s', status, reason)
    try:
        path = save_receipt(result)
        logger.info('响应已保存：%s（包含敏感令牌，请勿分享）', path)
    except OSError as exc:
        logger.warning('响应保存失败：%s', exc)
    if status == 'success':
        try:
            path = save_confirmation(result, payload)
            logger.info('本地预约记录已保存：%s', path)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            logger.warning('本地预约记录保存失败：%s', exc)
        try:
            path = save_confirmation_image(result, payload)
            logger.info('本地预约记录图片已保存：%s', path)
        except (ImportError, OSError, KeyError, TypeError, ValueError) as exc:
            logger.warning('预约记录图片生成失败（不会影响预约）：%s', exc)
        try:
            official_path = save_official_success_page(session, result)
        except OSError as exc:
            logger.warning('官方页面保存失败：%s', exc)
            official_path = None
        if official_path:
            logger.info('已保存官方成功页源码：%s；打开效果及入场凭证需人工确认', official_path)
            try:
                snapshot = save_official_data_snapshot(official_path)
                logger.info('已保存官方数据的本地快照：%s', snapshot)
            except (OSError, KeyError, TypeError, ValueError) as exc:
                logger.warning('无法生成官方数据快照：%s', exc)
        else:
            logger.warning('未能确认金数据成功页；可查看本地记录并向场馆核实入场凭证')
    return status, reason


def wait_for_release(release_date, request_start=DEFAULT_REQUEST_START):
    release = datetime.datetime.combine(release_date, request_start)
    if datetime.datetime.now() < release:
        logger.info('等待 %s %s 开始提交', release_date, request_start.strftime('%H:%M:%S'))
    while True:
        remaining = (release - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 0.01 if remaining < 1 else 1.0))


def submit_until_open(captured, session, retry_window, retry_interval, open_at=None):
    """仅当每次都明确拒绝且提示未开放时重试。"""
    deadline = time.monotonic() + retry_window
    attempt = 0
    while True:
        attempt += 1
        if open_at is None:
            logger.info('发起第 %d 次预约请求', attempt)
        else:
            offset = (datetime.datetime.now() - open_at).total_seconds()
            logger.info('发起第 %d 次预约请求，距计划开放时间 %+.3f 秒', attempt, offset)
        status, reason = submit_once(captured, session=session)
        if status != 'closed':
            return status, reason
        remaining = deadline - time.monotonic()
        delay = retry_interval
        if remaining <= delay:
            return 'failed', f'重试窗口结束，服务器仍表示未开放（共 {attempt} 次）'
        logger.info('服务器尚未开放，%.3f 秒后重试', delay)
        time.sleep(delay)
        if time.monotonic() >= deadline:
            return 'failed', f'重试窗口结束，服务器仍表示未开放（共 {attempt} 次）'


def submit_concurrently(captured, session, retry_window, interval, max_inflight, open_at):
    """按间隔提交；发现终止结果即停止发新请求，等待全部在途结果。"""
    stop = threading.Event()
    launch_lock = threading.Lock()
    cookies = copy.deepcopy(session.cookies)
    pending = set()
    results = []
    deadline = time.monotonic() + retry_window
    next_start = time.monotonic()
    attempt = 0

    def report(status):
        if status != 'closed':
            with launch_lock:
                stop.set()

    def send(number, request_session):
        try:
            offset = (datetime.datetime.now() - open_at).total_seconds()
            logger.info('发起第 %d 次预约请求，距计划开放时间 %+.3f 秒', number, offset)
            status, reason = submit_once(captured, request_session, on_result=report)
            report(status)
            logger.info('第 %d 次预约请求结果：%s', number, status)
            return status, reason
        except Exception as exc:
            report('unknown')
            logger.error('第 %d 次预约请求结果不明：%s', number, exc)
            return 'unknown', '请求或结果处理异常，请核实预约记录'
        finally:
            request_session.close()

    with ThreadPoolExecutor(max_workers=max_inflight) as executor:
        while True:
            completed = {future for future in pending if future.done()}
            for future in completed:
                results.append(future.result())
            pending.difference_update(completed)
            now = time.monotonic()
            if stop.is_set() or now >= deadline:
                break
            if now >= next_start and len(pending) < max_inflight:
                with launch_lock:
                    if stop.is_set():
                        break
                    attempt += 1
                    request_session = session if attempt == 1 else requests.Session()
                    if attempt > 1:
                        request_session.cookies = copy.deepcopy(cookies)
                    pending.add(executor.submit(send, attempt, request_session))
                    next_start = time.monotonic() + interval
                continue
            pause = min(0.02, deadline - now)
            if len(pending) < max_inflight:
                pause = min(pause, max(0, next_start - now))
            stop.wait(pause)
        if pending:
            logger.info('已停止发新请求，等待 %d 个在途请求完成', len(pending))
        for future in pending:
            results.append(future.result())
    successes = sum(status == 'success' for status, _ in results)
    uncertain = sum(status in ('unknown', 'pending') for status, _ in results)
    logger.info('提交结果汇总：共 %d 次，成功 %d 次，不确定或待处理 %d 次',
                len(results), successes, uncertain)
    if uncertain:
        return 'unknown', f'成功 {successes} 次，另有 {uncertain} 次结果不确定或待处理，请核实全部记录'
    if successes:
        return 'success', f'服务器接受 {successes} 次；请核实是否重复预约'
    failures = [reason for status, reason in results if status == 'failed']
    if failures:
        return 'failed', failures[0]
    return 'failed', f'提交窗口结束，服务器仍表示未开放（共 {attempt} 次）'


class CsrfParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tokens = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag.lower() == 'meta' and values.get('name') == 'csrf-token' and values.get('content'):
            self.tokens.append(values['content'])


class ClosedSessionPage(Exception):
    """表单明确尚未开放，且关闭页面没有可用的 CSRF 令牌。"""


def prepare_session(session, attempt=None):
    """HTTP 读取表单页，使用同一会话的 CSRF 元数据和 cookie。"""
    label = f'开放后第 {attempt} 次页面读取' if attempt is not None else '提前读取预约页面'
    logger.info('%s：开始', label)
    started = time.monotonic()
    try:
        response = session.get(FORM_URL, timeout=15)
    except requests.RequestException:
        logger.warning('%s：请求失败，耗时 %.3f 秒', label, time.monotonic() - started)
        raise
    logger.info('%s：HTTP %s，耗时 %.3f 秒', label, response.status_code, time.monotonic() - started)
    url = urlsplit(response.url)
    if url.scheme != 'https' or url.hostname != 'jinshuju.com':
        raise ValueError('表单页面跳转到未知地址，未提取会话')
    closed = response.status_code == 403 and '预约暂未开放' in response.text
    if not closed:
        response.raise_for_status()
    parser = CsrfParser()
    parser.feed(response.text)
    if closed and not parser.tokens:
        logger.info('%s：页面明确未开放，未取得 CSRF 令牌', label)
        raise ClosedSessionPage('预约暂未开放，关闭页面没有 CSRF 令牌')
    if len(parser.tokens) != 1:
        raise ValueError('无法唯一确定 CSRF 令牌，页面可能发生变化')
    csrf = parser.tokens[0]
    # Chrome 页面会为同一令牌设置此 cookie；HTTP 不执行页面 JavaScript。
    session.cookies.set('csrf_token', csrf, domain='jinshuju.com', path='/')
    headers = {'content-type': 'application/json;charset=UTF-8', 'x-csrf-token': csrf,
               'origin': 'https://jinshuju.com', 'referer': FORM_URL}
    logger.info('%s：已取得 CSRF 令牌并准备会话%s', label, '（页面仍显示未开放）' if closed else '')
    return headers


def prepare_and_wait(session, release_date, request_start, retry_window, retry_interval):
    """尽量提前准备会话；关闭页面没有令牌时等待开放并重试只读页面。"""
    try:
        headers = prepare_session(session)
    except ClosedSessionPage:
        logger.info('关闭页面没有令牌，将等待开放后获取会话')
        wait_for_release(release_date, request_start)
        session.close()
        return prepare_concurrently(retry_window, retry_interval)
    wait_for_release(release_date, request_start)
    return session, headers


def prepare_concurrently(retry_window, retry_interval):
    """按固定间隔启动独立只读请求，首个可用会话用于提交。"""
    def read_page(attempt):
        candidate = requests.Session()
        try:
            headers = prepare_session(candidate, attempt)
        except Exception:
            candidate.close()
            raise
        return candidate, headers

    def close_unused(future):
        if not future.cancelled():
            try:
                candidate, _ = future.result()
                candidate.close()
            except Exception:
                pass

    executor = ThreadPoolExecutor(max_workers=math.ceil(retry_window / retry_interval))
    pending = set()
    start = time.monotonic()
    deadline = start + retry_window
    attempt = 0
    try:
        while True:
            now = time.monotonic()
            next_start = start + attempt * retry_interval
            if (now >= next_start and now < deadline and next_start < deadline
                    and not any(future.done() for future in pending)):
                attempt += 1
                pending.add(executor.submit(read_page, attempt))
                continue
            if not pending and now >= deadline:
                raise ClosedSessionPage('重试窗口结束，未取得会话')
            timeout = max(0, min(next_start, deadline) - now) if now < deadline else None
            completed, pending = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
            for future in completed:
                try:
                    result = future.result()
                except ClosedSessionPage:
                    continue
                except Exception:
                    for other in completed - {future}:
                        close_unused(other)
                    raise
                for other in completed - {future}:
                    close_unused(other)
                return result
    finally:
        for future in pending:
            if not future.cancel():
                future.add_done_callback(close_unused)
        executor.shutdown(wait=False, cancel_futures=True)


def build_payload(template, name, phone, people, date, start, end, court_code='6U4i'):
    payload = copy.deepcopy(template['payload'])
    if template.get('url') != 'https://jinshuju.com/graphql/f/vcswPJ':
        raise ValueError('模板提交地址不符合预期')
    if payload.get('operationName') != 'CreatePublishedFormEntry':
        raise ValueError('模板操作类型不符合预期')
    entry = payload['variables']['input']['entryAttributes']
    if (entry.get('field_2') != '{{NAME}}' or entry.get('field_3') != '{{PHONE}}'
            or entry.get('field_12') != '{{PEOPLE}}' or entry.get('field_13') != 'DMex'):
        raise ValueError('模板字段不符合预期')
    reservations = entry.get('field_8')
    if not isinstance(reservations, list) or len(reservations) != 1:
        raise ValueError('模板场地字段不符合预期')
    slot = reservations[0]
    if slot.get('scheduled_at') != '{{START}}' or slot.get('end_at') != '{{END}}':
        raise ValueError('模板时段字段不符合预期')
    start_at = datetime.datetime.combine(date, start, ZONE)
    end_at = datetime.datetime.combine(date, end, ZONE)
    if end_at <= start_at:
        raise ValueError('结束时间必须晚于开始时间')
    entry['field_2'], entry['field_3'], entry['field_12'] = name, phone, str(people)
    slot['api_code'] = court_code
    slot['scheduled_at'], slot['end_at'] = start_at.isoformat(), end_at.isoformat()
    return payload


def date_value(value):
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('日期格式应为 YYYY-MM-DD') from exc


def time_value(value):
    try:
        return datetime.datetime.strptime(value, '%H:%M').time()
    except ValueError as exc:
        raise argparse.ArgumentTypeError('时刻格式应为 HH:MM') from exc


def start_time_value(value):
    try:
        return datetime.datetime.strptime(value, '%H:%M:%S').time()
    except ValueError as exc:
        raise argparse.ArgumentTypeError('请求开始时间格式应为 HH:MM:SS') from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description='使用本地模板和 HTTP 会话直接预约；默认真实提交')
    parser.add_argument('--date', type=date_value, required=True, help='预约日期 YYYY-MM-DD')
    parser.add_argument('--start', type=time_value, required=True, help='开始时间 HH:MM')
    parser.add_argument('--end', type=time_value, required=True, help='结束时间 HH:MM')
    parser.add_argument('--release-date', type=date_value, default=datetime.date.today(), help='开放预约日期，默认今天')
    parser.add_argument('--config', type=Path, default=CONFIG, help='本地预约人配置文件')
    parser.add_argument('--usr', help='预约人，默认读取本地配置')
    parser.add_argument('--phone', help='手机号，默认读取本地配置')
    parser.add_argument('--num', type=int, help='同行人数，默认读取本地配置')
    parser.add_argument('--court-code', default='6U4i', help='场地标识；默认金盛泽寓 1 号场地')
    parser.add_argument('--request-start', type=start_time_value, default=DEFAULT_REQUEST_START,
                        help='开始发请求的本地时间，格式 HH:MM:SS，默认 08:59:59')
    parser.add_argument('--open-time', type=start_time_value, default=DEFAULT_OPEN_TIME,
                        help='预计开放的本地时间，格式 HH:MM:SS，默认 09:00:00')
    parser.add_argument('--retry-window', type=float, default=15.0, help='明确未开放时的重试窗口秒数，默认 15')
    parser.add_argument('--retry-interval', type=float, default=DEFAULT_RETRY_INTERVAL,
                        help='预约请求发起间隔秒数，默认 0.202')
    parser.add_argument('--max-inflight', type=int, default=3, help='每个场次最多同时在途的预约请求数，默认 3')
    parser.add_argument('--page-interval', type=float, default=DEFAULT_PAGE_INTERVAL,
                        help='开放后读取页面的发起间隔秒数，默认 0.205')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', dest='submit', action='store_false', help='只检查，不访问网络或提交')
    mode.add_argument('--submit', dest='submit', action='store_true', help='真实提交（默认）')
    parser.set_defaults(submit=True)
    args = parser.parse_args(argv)
    try:
        defaults = load_defaults(args.config)
    except (OSError, ValueError) as exc:
        parser.error(f'本地配置无效：{exc}')
    args.usr = args.usr if args.usr is not None else defaults.get('usr', '')
    args.phone = args.phone if args.phone is not None else defaults.get('phone', '')
    args.num = args.num if args.num is not None else defaults.get('num', 6)
    if args.num < 1 or not args.usr.strip() or not args.phone.strip() or not args.court_code.strip():
        parser.error('预约人、手机、场地标识不能为空，人数必须大于 0')
    if args.date < args.release_date:
        parser.error('预约日期不能早于开放日期')
    if not 1 <= args.max_inflight <= 10:
        parser.error('同时在途的预约请求数必须在 1 到 10 之间')
    if (not math.isfinite(args.retry_window) or not 0 < args.retry_window <= 120
            or not math.isfinite(args.retry_interval) or args.retry_interval < 0.2
            or args.retry_interval > args.retry_window
            or not math.isfinite(args.page_interval) or args.page_interval < 0.2
            or args.page_interval > args.retry_window):
        parser.error('重试窗口须大于 0 且不超过 120 秒；间隔须至少 0.2 秒且不超过窗口')
    submission_started = False
    try:
        template = json.loads(TEMPLATE.read_text(encoding='utf-8'))
        payload = build_payload(template, args.usr, args.phone, args.num, args.date, args.start, args.end, args.court_code)
        logger.info('目标：场地标识 %s，%s %s–%s；请求开始于 %s %s', args.court_code, args.date,
                    args.start.strftime('%H:%M'), args.end.strftime('%H:%M'), args.release_date,
                    args.request_start.strftime('%H:%M:%S'))
        if not args.submit:
            logger.info('模板检查完成，未发出预约请求')
            return 0
        session = requests.Session()
        session, headers = prepare_and_wait(session, args.release_date, args.request_start,
                                            args.retry_window, args.page_interval)
        submission_started = True
        status, reason = submit_concurrently((template['url'], payload, headers), session,
                                             args.retry_window, args.retry_interval, args.max_inflight,
                                             datetime.datetime.combine(args.release_date, args.open_time))
        if status == 'success':
            logger.info('服务器已接受预约：%s', reason)
            return 0
        if status == 'pending':
            logger.warning('预约待处理：%s；请查看保存的响应', reason)
            return 2
        logger.error('预约%s：%s', '失败' if status == 'failed' else '结果不明', reason)
        return 1 if status == 'failed' else 2
    except Exception as exc:
        if submission_started:
            logger.error('提交结果不明，请先核实，不要自动重试：%s', exc)
            return 2
        logger.error('未发送预约请求：%s', exc)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
