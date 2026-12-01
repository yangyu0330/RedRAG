"""Exercise real quota rules only in an isolated --network none namespace.

Requires the task-only test image's iptables/iproute2 and CAP_NET_ADMIN. Never
run this on a shared host namespace: the CLI launcher below enforces none.
"""

import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory


def command(*args):return subprocess.check_output(args,stderr=subprocess.DEVNULL).decode()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--exhausted',action='store_true');args=parser.parse_args()
    sys.path.insert(0,'/workspace/deploy/m5')
    from host_guard import quota
    checks={}
    # No normal NIC is permitted here; the dummy has no connection to a peer.
    links=json.loads(command('ip','-j','link'))
    if {item['ifname'] for item in links}!={'lo'}:raise RuntimeError('isolated_network_namespace_required')
    with TemporaryDirectory() as directory:
        root=Path(directory)
        if args.exhausted:(root/'egress.json').write_text(json.dumps({'boots':['simulated-boot-'+str(n) for n in range(4)]}))
        quota(root)
        checks['ipv4_jump_installed']='REDRAG_M5_OUT' in command('iptables','-S','OUTPUT')
        checks['ipv6_jump_installed']='REDRAG_M5_OUT' in command('ip6tables','-S','OUTPUT')
        rules=command('iptables','-S','REDRAG_M5_OUT')
        checks['boot_allowance_policy']=('-m quota' not in rules) if args.exhausted else ('268435456' in rules and '33554432' in rules)
        command('ip','link','add','test0','type','dummy');command('ip','addr','add','192.0.2.2/24','dev','test0')
        command('ip','link','set','test0','up');command('ip','route','add','default','dev','test0')
        sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        try:
            try:sock.sendto(b'x'*1000,('1.1.1.1',59999));sent=True
            except OSError:sent=False
        finally:sock.close()
        checks['dummy_egress_behavior']=not sent if args.exhausted else sent
        before=command('iptables-save','-c')
        quota(root)
        checks['same_boot_does_not_reset_live_counters']=command('iptables-save','-c')==before
        checks['persistent_boot_slot_count']=len(json.loads((root/'egress.json').read_text())['boots'])==(5 if args.exhausted else 1)
    print(json.dumps({'format':'m5-isolated-quota-checks-1','exhausted':args.exhausted,'checks':checks,'scope':'local Linux isolated network-none namespace, not EC2 boot proof'}))
    if not all(checks.values()):raise RuntimeError('isolated_quota_validation_failed')


if __name__=='__main__':main()
