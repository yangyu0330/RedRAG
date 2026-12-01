"""Dedicated trial host's absolute expiry and bounded IPv4 egress allowance.

Only install on the newly created, tagged M5 VM. Never apply to a shared host.
Each boot consumes one of four persistent allowance slots, so rebooting cannot
reset the total maximum (1 GiB general + 128 MiB SSH). Unused bytes are forfeited.
No AWS credentials, IAM role, paid scheduler or account-wide modification.
"""

import argparse
from datetime import datetime,timezone
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time


def run(*args):
    return subprocess.run(args,capture_output=True,check=True,timeout=15)


def quota(root):
    root=Path(root)
    with (root/'egress.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        record=root/'egress.json'
        state=json.loads(record.read_text()) if record.exists() else {'boots':[]}
        if boot in state['boots']:
            # Do not flush/re-add a live quota, which would reset its counter.
            run('iptables','-w','-C','OUTPUT','-j','REDRAG_M5_OUT')
            run('ip6tables','-w','-C','OUTPUT','-j','REDRAG_M5_OUT');return
        state['boots'].append(boot)
        temporary=record.with_suffix('.tmp')
        with temporary.open('w') as stream:
            json.dump(state,stream);stream.flush();os.fsync(stream.fileno())
        temporary.replace(record)
        active=len(state['boots'])<=4
        run('iptables','-w','-N','REDRAG_M5_OUT')
        run('iptables','-w','-A','REDRAG_M5_OUT','-o','lo','-j','ACCEPT')
        if active:run('iptables','-w','-A','REDRAG_M5_OUT','-p','tcp','--sport','22','-m','quota','--quota',str(32*1024*1024),'-j','ACCEPT')
        run('iptables','-w','-A','REDRAG_M5_OUT','-p','tcp','--sport','22','-j','REJECT')
        if active:run('iptables','-w','-A','REDRAG_M5_OUT','-m','quota','--quota',str(256*1024*1024),'-j','ACCEPT')
        run('iptables','-w','-A','REDRAG_M5_OUT','-j','REJECT')
        run('iptables','-w','-I','OUTPUT','1','-j','REDRAG_M5_OUT')
        # This trial requests no IPv6 address. Also close accidental IPv6 egress.
        run('ip6tables','-w','-N','REDRAG_M5_OUT')
        run('ip6tables','-w','-A','REDRAG_M5_OUT','-o','lo','-j','ACCEPT')
        run('ip6tables','-w','-A','REDRAG_M5_OUT','-j','REJECT')
        run('ip6tables','-w','-I','OUTPUT','1','-j','REDRAG_M5_OUT')


def install(root,deadline):
    root=Path(root).resolve()
    if str(root)!='/opt/redrag-m5':raise ValueError('Dedicated M5 directory required')
    moment=datetime.fromisoformat(deadline.replace('Z','+00:00'))
    if moment.tzinfo is None or not time.time()<moment.timestamp()<=time.time()+8*3600:raise ValueError('Absolute deadline must be within eight hours')
    first=json.loads(Path('/etc/redrag-m5-deadline.json').read_text())
    if abs(first['deadline_unix']-moment.timestamp())>1:raise ValueError('Approved creation deadline changed')
    (root/'guard.json').write_text(json.dumps({'format':'redrag-host-guard-1','deadline_unix':moment.timestamp(),
        'general_egress_bytes_max':1024**3,'ssh_egress_bytes_max':128*1024**2,'boot_slots_max':4}))
    def write(name,body):Path('/etc/systemd/system',name).write_text(body)
    write('redrag-m5-egress.service',f'''[Unit]
Description=Bound dedicated M5 trial egress
Before=docker.service
After=network-pre.target
OnFailure=redrag-m5-stop.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/redrag-m5-source/deploy/m5/host_guard.py quota --directory /var/lib/redrag-m5-guard
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
''')
    # Stop all writers and best-effort drain before expiry. A failed recovery
    # remains recorded; the host still stops to bound compute/IP exposure.
    write('redrag-m5-drain.service',f'''[Unit]
Description=Close M5 admission before absolute expiry
[Service]
Type=oneshot
WorkingDirectory={root}
ExecStart=/bin/sh -c 'touch runtime/draining; docker compose -f compose.json stop -t 90 worker; docker compose -f compose.json run --rm ops drain'
TimeoutStartSec=170
''')
    for label,stamp,service in [('drain',moment.timestamp()-600,'redrag-m5-drain.service'),('stop',moment.timestamp(),'redrag-m5-stop.service')]:
        when=datetime.fromtimestamp(stamp,timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        write(f'redrag-m5-{label}.timer',f'''[Unit]
Description=M5 absolute {label} deadline
[Timer]
OnCalendar={when}
Persistent=true
AccuracySec=1s
Unit={service}
[Install]
WantedBy=timers.target
''')
    write('redrag-m5-stop.service','''[Unit]
Description=Stop dedicated trial at approved absolute deadline
[Service]
Type=oneshot
ExecStart=/usr/sbin/shutdown -h now
''')
    # The quota must precede Docker on future boots too, not just the first boot.
    drop=Path('/etc/systemd/system/docker.service.d');drop.mkdir(exist_ok=True)
    (drop/'redrag-m5.conf').write_text('[Unit]\nRequires=redrag-m5-egress.service\nAfter=redrag-m5-egress.service\n')
    run('systemctl','daemon-reload')
    run('systemctl','enable','redrag-m5-egress.service','redrag-m5-drain.timer','redrag-m5-stop.timer')
    run('systemctl','start','redrag-m5-egress.service','redrag-m5-drain.timer','redrag-m5-stop.timer')
    print('Dedicated host egress and absolute expiry guards installed')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['install','quota'])
    parser.add_argument('--directory',required=True);parser.add_argument('--deadline');args=parser.parse_args()
    if args.command=='install':install(args.directory,args.deadline)
    else:quota(args.directory)
