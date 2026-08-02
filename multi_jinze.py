import os
import shutil
import random
import subprocess
import sys

# ============ 清空上次截图 ============
script_dir = os.path.dirname(os.path.abspath(__file__))
court_pic_dir = os.path.join(script_dir, 'court_pic')
if os.path.exists(court_pic_dir):
    shutil.rmtree(court_pic_dir)
os.makedirs(court_pic_dir)
print(f'已清空截图文件夹: {court_pic_dir}')

# ============ 候选人池 ============
CANDIDATES = [
    ('于洋', '18217505025'),
    ('席常钦', '17317788327'),
    ('陈翔', '15601851930'),
    ('孙鸿宇', '13871378861'),
    ('曹彦卓', '18069436311'),
    ('许倩', '18217505032'),
    ('陈武祥', '17521181596'),
    ('高俊杰', '18721554963'),
    ('汤军', '13576869169'),
    ('王紫玲', '13576869169'),
    ('张科', '13576869169'),
    ('王鼎', '18217505032'),
    ('杨家荷', '18217505032'),
    ('陈子昂', '18069436311'),
]

# 固定 6 个场次：场地 3/4/5 × 时间 1/2
COURTS = [3, 3, 4, 4, 5, 5]
TIMES = [1, 2, 1, 2, 1, 2]

# ============ 随机分配人员 ============
random.shuffle(CANDIDATES)
selected = CANDIDATES[:6]

scripts = []
script_path = os.path.join(script_dir, 'jinze_rob.py')
for (name, phone), court, time in zip(selected, COURTS, TIMES):
    cmd = [
        sys.executable,
        script_path,
        '--usr', name,
        '--phone', phone,
        '--court', str(court),
        '--time', str(time),
    ]
    scripts.append(cmd)
    print(f'场地{court} 时段{time} -> {name} ({phone})')

# ============ 启动 ============
for script in scripts:
    subprocess.Popen(['cmd', '/K', subprocess.list2cmdline(script)])
