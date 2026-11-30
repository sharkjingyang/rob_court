"""按原场次规则并行运行多人纯 HTTP 预约；可选择仅检查。"""
import argparse
import datetime
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile

from direct_jinze import CONFIG, DEFAULT_REQUEST_START, SCRIPT_DIR, date_value

# 特定开放日使用各自配置，其他日期使用周日配置。
WEEKDAY_COURTS = {1: (4, 5), 4: (3,), 6: (3, 4, 5)}
COURTS = {
    3: ('金泽镇社区文化活动中心1号场地', 'HZnm'),
    4: ('金泽镇社区文化活动中心2号场地', 'DLVq'),
    5: ('金泽镇社区文化活动中心3号场地', 'x1F7'),
}
SLOTS = (('19:00', '20:00'), ('20:00', '21:00'))


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('必须是大于 0 的整数')
    return number


def nonnegative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('必须是非负整数')
    return number


def assignments_for_date(release_date, date_offset):
    target = release_date + datetime.timedelta(days=date_offset)
    weekday = release_date.weekday()
    courts = WEEKDAY_COURTS.get(weekday, WEEKDAY_COURTS[6])
    if weekday in WEEKDAY_COURTS and target.weekday() not in (0, 2, 4):
        raise ValueError('目标日期不是这些场地配置的周一、周三或周五，不能套用固定时段')
    return [(number, *SLOTS[slot]) for number in courts for slot in range(len(SLOTS))]


def choose_candidates(candidates, count, seed=None):
    """随机选择候选人，避免同一手机号被用于多个并行预约。"""
    if count == 0:
        return []
    shuffled = list(candidates)
    if seed is None:
        random.shuffle(shuffled)
    else:
        random.Random(seed).shuffle(shuffled)
    selected, phones = [], set()
    for candidate in shuffled:
        if not isinstance(candidate, (list, tuple)) or len(candidate) != 2:
            raise ValueError('候选人配置格式应为 [姓名, 手机]')
        name, phone = candidate
        if not isinstance(name, str) or not isinstance(phone, str) or not name.strip() or not phone.strip():
            raise ValueError('候选人姓名和手机不能为空')
        if phone not in phones:
            phones.add(phone)
            selected.append((name, phone))
            if len(selected) == count:
                return selected
    raise ValueError('不同手机号的候选人数不足')


def make_plan(release_date, date_offset, candidates, count=None, seed=None):
    assignments = assignments_for_date(release_date, date_offset)
    if count is None:
        count = len(assignments)
    if count > len(assignments):
        raise ValueError('启动人数超过当天配置的场次数量')
    people = choose_candidates(candidates, count, seed)
    return [(name, phone, number, start, end)
            for (name, phone), (number, start, end) in zip(people, assignments)]


def main(argv=None):
    parser = argparse.ArgumentParser(description='多人并行纯 HTTP 预约；默认真实提交')
    parser.add_argument('--release-date', type=date_value, default=datetime.date.today(), help='开放日期，默认今天')
    parser.add_argument('--date-offset', type=nonnegative_int, default=3, help='从开放日起往后几天，默认 3')
    parser.add_argument('--count', type=positive_int, help='最多启动人数，默认使用当天所有场次')
    parser.add_argument('--seed', type=int, help='固定随机种子，使检查和正式运行的人员分配一致')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', dest='submit', action='store_false', help='只检查，不访问网络或提交')
    mode.add_argument('--submit', dest='submit', action='store_true', help='真实提交（默认）')
    parser.set_defaults(submit=True)
    args = parser.parse_args(argv)
    try:
        with CONFIG.open(encoding='utf-8') as file:
            config = json.load(file)
        candidates = config.get('candidates', [])
        if not isinstance(candidates, list):
            raise ValueError('本地 candidates 必须是数组')
        plan = make_plan(args.release_date, args.date_offset, candidates, args.count, args.seed)
        if not plan:
            print('开放日没有配置预约场次，不启动。')
            return 0
        target = args.release_date + datetime.timedelta(days=args.date_offset)
        request_start = datetime.datetime.combine(args.release_date, DEFAULT_REQUEST_START)
        if args.submit and datetime.datetime.now() >= request_start:
            raise ValueError('已过请求开始时间，不启动真实预约')
        log_root = SCRIPT_DIR / 'court_logs'
        log_root.mkdir(mode=0o700, exist_ok=True)
        log_dir = log_root / datetime.date.today().isoformat()
        log_dir.mkdir(mode=0o700, exist_ok=True)
        for old_log in log_dir.glob('[0-9][0-9].log'):
            old_log.unlink()
        print(f'目标日期：{target}；开放日：{args.release_date}；'
              f'{"真实提交" if args.submit else "仅检查，不提交"}', flush=True)
        processes = []
        with tempfile.TemporaryDirectory(prefix='rob_court_people_') as temporary:
            try:
                for index, (name, phone, court, start, end) in enumerate(plan, 1):
                    config_path = Path(temporary) / f'{index:02d}.json'
                    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'w', encoding='utf-8') as file:
                        json.dump({'defaults': {'usr': name, 'phone': phone,
                                                'num': config.get('defaults', {}).get('num', 6)}}, file,
                                  ensure_ascii=False)
                    log_path = log_dir / f'{index:02d}.log'
                    command = [sys.executable, '-u', str(SCRIPT_DIR / 'direct_jinze.py'),
                               '--config', str(config_path), '--date', target.isoformat(),
                               '--release-date', args.release_date.isoformat(), '--start', start,
                               '--end', end, '--court-code', COURTS[court][1]]
                    if not args.submit:
                        command.append('--check')
                    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'w', encoding='utf-8') as log:
                        environment = os.environ.copy()
                        environment['ROB_COURT_LOG_DIR'] = str(log_dir)
                        environment['PYTHONIOENCODING'] = 'utf-8'
                        process = subprocess.Popen(command, cwd=SCRIPT_DIR, stdout=log,
                                                   stderr=subprocess.STDOUT, env=environment)
                    processes.append((process, name, court, start, end, log_path))
                    print(f'已启动：{name}，{COURTS[court][0]}，{start}–{end}；日志：{log_path}', flush=True)
                failed = False
                for process, name, court, start, end, log_path in processes:
                    code = process.wait()
                    failed |= code != 0
                    outcome = ('成功' if args.submit else '检查通过') if code == 0 else ('结果不明' if code == 2 else '失败')
                    print(f'{name}，场地 {court}，{start}–{end}：{outcome}；日志：{log_path}', flush=True)
                return 1 if failed else 0
            except (KeyboardInterrupt, OSError):
                for process, *_ in processes:
                    if process.poll() is None:
                        process.terminate()
                for process, *_ in processes:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                print('已停止已启动的进程；若请求已发送，请先核实预约结果。', file=sys.stderr)
                raise
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f'无法启动多人预约：{exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('多人预约已中断；如请求已发送，请先核实预约结果。', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
