#!/usr/bin/env python3
"""Read-only plan generator, board preflight and evidence checker. Python 3.9+."""
import argparse
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[3]
MODES = ['stereo', 'yolo', 'vlm', 'game']
GROUPS = {
    'smoke': 'BAS-1 BAS-2 BAS-3 C1 C3',
    'voice': 'M5 H1 H2 H3 H4 H5 H6 H7 H8 W1 W2 G3 R03 R04 R05 R06 F09 F10 F16',
    'vlm': 'M6 V1 V2 V3 R06 R07 R08 R09 F07 F08',
    'vision': 'M1 M2 M3 G2 R02 F11 F13 F15',
    'game': 'M4 G5 F14 F12',
    'web': 'C1 C2 C3 G1 G4 W1 W2 R07 F01 F02 F03 F04 F05 F06 F07 F08 F09 F10 F12',
    'stability': 'BAS-1 BAS-2 BAS-3 R01 R02 R03 F16 S01',
    'p0': 'R01 R02 R03 R04 R05 R06 R07 R08 R09',
}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def plan(items):
    cases = {}
    for doc, groups in [('TEST-REPORT', [('BAS-',3),('M',6),('H',8),('C',3),('V',3),('W',2),('G',5)]),
                        ('TEST-GAPS', [('R',9),('F',16),('S',2)])]:
        base = doc == 'TEST-REPORT'
        expected = {prefix + str(i).zfill(1 if base else 2) for prefix,n in groups for i in range(1,n+1)}
        path = ROOT/'docs'/(doc+'-2026-12-25.md')
        seen = set()
        for line in path.read_text(encoding='utf8').splitlines():
            row = [c.strip() for c in line.strip('|').split('|')]
            if not line.startswith('|') or not re.fullmatch(r'[A-Z]+-?\d+', row[0]):
                continue
            key = row[0]
            require(key in expected and key not in cases and len(row)==(6 if base else 3), '请核对表格 '+key)
            seen.add(key)
            cases[key] = '；'.join(row[1:4] if base else row[1:])
        require(seen == expected, '缺失编号 '+str(expected-seen))
    selected = {}
    for item in items:
        for key in (cases if item.lower()=='all' else GROUPS.get(item.lower(),item.upper()).split()):
            require(key in cases, '未知范围 '+key)
            selected[key] = cases[key]
    print('# MagicBox 回归计划（%d 个编号，不等于独立用例数）' % len(selected))
    print('\n版本/板卡/起止时间：待填；原状态/授权范围：待填\n')
    print('|ID/分支|操作与判据|方式及输入|实测及证据|结论|恢复|\n|---|---|---|---|---|---|')
    for key, desc in selected.items():
        print(f'|{key}|{desc}|待填|—|未测|待核对|')
    print('\n## 差异、限制及恢复\n记录首试/重试、版本变化、未覆盖分支与原因、服务/资源/配置前后对照。')


def preflight():
    def get(port, path):
        with urlopen(f'http://127.0.0.1:{port}/api/{path}',timeout=5) as res:
            return json.load(res)
    services = {n:subprocess.run(['systemctl','is-active','magicbox-'+n],capture_output=True,text=True).stdout.strip()
                for n in ('start','web')}
    state = get(8091,'state')
    modes = {m['name']:m['status'] for m in state['modes']}
    temps = get(8090,'stats')['temp']
    mem = int(Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0])//1024
    shm = shutil.disk_usage('/dev/shm').free//1048576
    print(json.dumps(dict(services=services,mode=state['mode'],modes=modes,temps=temps,available=mem,shm_free=shm)))
    require(all(v=='active' for v in services.values()) and state['mode']=='idle' and
            set(modes)==set(MODES+['gesture','voice']) and all(v=='idle' for v in modes.values()),'设备忙或状态异常，勿抢占')
    require(temps and 0 < max(temps.values()) < 85 and mem>500 and shm>600,'资源或测温异常')
    print('只读预检通过；尚需人工确认独占、常驻进程和操作授权。')


def endurance(path, switch_only):
    rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    def events(kind):
        return [r for r in rows if r['kind']==kind]
    def one(kind):
        found=events(kind)
        require(len(found)==1,'缺失或重复 '+kind)
        return found[0]
    require(rows and not events('failure'),'无记录或出现 failure')
    require(all(math.isfinite(r['elapsed']) for r in rows) and all(a['elapsed']<=b['elapsed'] for a,b in zip(rows,rows[1:])), '时间线异常')
    c=one('cleanup')
    require(rows[-1]==c and c['idle'] is True and c['config_unchanged'] is True and c['rounds']==30,'清理未确认')
    expected=[]
    for n in range(1,31):
        for mode in MODES:
            expected.extend([('request',n,mode),('ready',n,mode)])
        expected.append(('cycle_done',n,None))
    expected.append(('switches_complete',None,None))
    if not switch_only:
        expected.extend([('request',31,'yolo'),('ready',31,'yolo'),('soak_start',None,None),('soak_complete',None,None)])
    flow=[(r['kind'],r.get('cycle'),r.get('mode')) for r in rows if r['kind'] not in ('sample','rate','cleanup')]
    require(flow==expected,'轮次、顺序或长测事件不完整；纯切换请指定 --switch-only')
    end=one('switches_complete')
    require(end['rounds']==30 and end['ready']==120,'切换计数不符')
    samples=events('sample')
    require(samples and samples[0]['tag']=='baseline' and samples[-1]['tag']=='final','缺少基线或收尾采样')
    require(all(r['available']>500 and r['shm_free']>600 and 0<max(r['temps'].values())<85 for r in samples),'触发保护线')
    after=[r for r in samples if r['tag']=='idle_after_switches']
    require(len(after)==1 and after[0]['elapsed']<=end['elapsed'],'缺少切换后空闲采样')
    result={'cycles':30,'ready':120,'shm_delta_MiB':after[0]['shm_free']-samples[0]['shm_free'],
            'peak_C':max(max(r['temps'].values()) for r in samples),'min_available_MiB':min(r['available'] for r in samples)}
    for m in MODES:
        a=sorted(r['seconds'] for r in events('ready') if r['mode']==m and r['cycle']<=30)
        require(all(0<=x<=85 for x in a),'就绪时间越界')
        result[m+'_p95_s']=a[28]
    if not switch_only:
        start=one('soak_start');done=one('soak_complete');rates=events('rate')
        require(done['duration']>=7200 and abs(done['elapsed']-start['elapsed']-done['duration'])<=1,'时长不足或矛盾')
        last=0;count=0
        for r in rates:
            require(start['elapsed']<=r['elapsed']<=done['elapsed'] and 0<r['duration']-last<=45 and
                    r['count']>count and 0<r['hz'] and 0<=r['max_gap']<=10,'缺窗、断流或计数异常')
            last,count=r['duration'],r['count']
        require(rates and 0<=done['duration']-last<=45 and done['messages']>=count and 0<=done['max_gap']<=10,'长测尾段不完整')
        result.update(duration_s=done['duration'],messages=done['messages'],median_Hz=statistics.median(r['hz'] for r in rates),
                      max_gap_s=max(r['max_gap'] for r in rates+[done]))
    print(json.dumps(result,ensure_ascii=False))
    print('事件完整性通过；另核对自愈、共享内存差额、RSS/FD 趋势与现场状态。')
    if result['shm_delta_MiB']<0:
        print('注意：切换后共享内存余量下降，不能判定无泄漏。')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='cmd',required=True)
    sub.add_parser('plan').add_argument('items',nargs='+',help='all, '+', '.join(GROUPS)+' or IDs')
    sub.add_parser('preflight')
    check=sub.add_parser('endurance');check.add_argument('path',type=Path);check.add_argument('--switch-only',action='store_true')
    args=parser.parse_args()
    try:
        if args.cmd=='plan':plan(args.items)
        elif args.cmd=='preflight':preflight()
        else:endurance(args.path,args.switch_only)
    except (OSError,ValueError,KeyError,TypeError,IndexError) as err:
        sys.exit('未通过或证据不足：'+str(err))
