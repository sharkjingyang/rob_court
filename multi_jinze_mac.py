"""在 macOS 上并行运行多人预约；支持不提交的试运行。"""
import argparse
import datetime
import random
import subprocess
import sys
import tempfile
from pathlib import Path

from multi_jinze import CANDIDATES


SCRIPT_DIR = Path(__file__).resolve().parent
WEEKDAY_COURTS = {1: (4, 5), 4: (3,), 6: (3, 4, 5)}
TIME_SLOTS = (1, 2)


def assignments_for_date(date):
    return [(court, slot) for court in WEEKDAY_COURTS.get(date.weekday(), ()) for slot in TIME_SLOTS]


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


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='在本机并行启动多人预约')
    parser.add_argument('--dry-run', action='store_true', help='选择时段但不提交')
    parser.add_argument('--date', type=nonnegative_int, default=3, help='从今天往后第几天')
    parser.add_argument('--count', type=positive_int, help='最多启动人数，默认使用当天全部场次')
    args = parser.parse_args(argv)
    assignments = assignments_for_date(datetime.date.today())
    if args.count is None:
        args.count = len(assignments)
    if args.count > min(len(CANDIDATES), len(assignments)):
        parser.error('启动人数超过候选人或场次数量')
    args.assignments = assignments[:args.count]
    return args


def make_commands(args):
    candidates = random.sample(CANDIDATES, args.count)
    commands = []
    for (name, phone), (court, slot) in zip(candidates, args.assignments):
        command = [
            sys.executable, '-u', str(SCRIPT_DIR / 'jinze_rob.py'),
            '--usr', name, '--phone', phone, '--court', str(court),
            '--time', str(slot), '--date', str(args.date),
        ]
        if args.dry_run:
            command.append('--dry-run')
        commands.append((name, court, slot, command))
    return commands


def main(argv=None):
    args = parse_args(argv)
    if not args.assignments:
        print('今天没有配置预约场次，不启动浏览器。')
        return 0
    log_root = SCRIPT_DIR / 'court_logs'
    log_root.mkdir(exist_ok=True)
    log_dir = Path(tempfile.mkdtemp(prefix='run_', dir=log_root))
    processes = []
    try:
        for index, (name, court, slot, command) in enumerate(make_commands(args), 1):
            log_path = log_dir / f'{index:02d}.log'
            with log_path.open('w', encoding='utf-8') as log:
                process = subprocess.Popen(command, cwd=SCRIPT_DIR, stdout=log, stderr=subprocess.STDOUT)
            processes.append((process, name, court, slot, log_path))
            print(f'已启动：{name}，场地 {court}，时段 {slot}；日志：{log_path}', flush=True)
        print('所有进程已启动，等待结果。', flush=True)
        failed = False
        for process, name, court, slot, log_path in processes:
            code = process.wait()
            failed |= code != 0
            print(f'{name}，场地 {court}，时段 {slot}：'
                  f'{"完成" if code == 0 else "失败"}（退出码 {code}，日志：{log_path}）', flush=True)
        return 1 if failed else 0
    except (KeyboardInterrupt, OSError) as exc:
        print(f'启动或等待被中断：{exc}', file=sys.stderr)
        for process, *_ in processes:
            if process.poll() is None:
                process.terminate()
        for process, *_ in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        return 1


if __name__ == '__main__':
    sys.exit(main())
