"""Local CI: launch or fetch stored facts, export JSON/JUnit, return a real gate.

Credentials are environment/file inputs only. HTTP bodies and exceptions never
reach diagnostic output. Public-network execution remains the HTTPS milestone.
"""

import argparse
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler

from redrag.core.reporting import load_report,junit,ReportError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def _request(base,path,token,payload=None):
    parsed=urlsplit(base)
    if parsed.scheme == 'https':
        from redrag.connector.transport import PublicHTTPS, Budget, Limits, _origin
        if (parsed.username or parsed.password or parsed.path not in ('','/')
                or parsed.query or parsed.fragment or parsed.port not in (None,443)):
            raise ValueError
        # An explicitly configured service URL is not a user target. PublicHTTPS
        # still enforces public DNS/peer/CA verification, no proxy, no redirect,
        # no HTTP retry. The token retains its project/template limits server-side.
        body=json.dumps(payload).encode() if payload is not None else None
        response=PublicHTTPS().request('POST' if payload is not None else 'GET',base.rstrip('/')+path,
            bound_origin=_origin(base),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},
            body=body,budget=Budget(Limits(max_calls=1,request_seconds=15,run_seconds=15)))
        if response.status != 200 and not (payload is not None and response.status == 201):
            raise ValueError
        return response.body
    if (parsed.scheme!='http' or parsed.hostname!='127.0.0.1' or parsed.username or parsed.password or parsed.path not in ('','/')
            or parsed.query or parsed.fragment or parsed.port is None or not 1024 <= parsed.port <= 65535):raise ValueError
    body=json.dumps(payload).encode() if payload is not None else None
    request=Request(base.rstrip('/')+path,data=body,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},method='POST' if payload is not None else 'GET')
    with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=15) as response:
        raw=response.read(4194305)
        if len(raw)>4194304:raise ValueError
        return raw


def _env(name):
    value=os.environ.get(name)
    if not value:raise ValueError
    return value


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    gate=sub.add_parser('gate');gate.add_argument('report');gate.add_argument('--junit')
    issue=sub.add_parser('issue');issue.add_argument('project');issue.add_argument('kind',choices=['sequence','source','publication','run']);issue.add_argument('record')
    issue.add_argument('--token-file',required=True);issue.add_argument('--launch-limit',type=int,default=0);issue.add_argument('--days',type=int,default=7)
    revoke=sub.add_parser('revoke');revoke.add_argument('project');revoke.add_argument('credential')
    for name in ('fetch','launch'):
        command=sub.add_parser(name);command.add_argument('--json',required=True);command.add_argument('--junit',required=True);command.add_argument('--wait-seconds',type=int,default=180)
    args=parser.parse_args(argv)
    try:
        if args.command in {'issue','revoke'}:
            from psycopg.conninfo import conninfo_to_dict
            from redrag.service.store import Store
            from redrag.service.ci_access import CIAccess
            conninfo=_env('REDRAG_WEB_DATABASE_URL')
            config=conninfo_to_dict(conninfo)
            if config.get('host')!='127.0.0.1' or config.get('hostaddr','127.0.0.1')!='127.0.0.1' or 'service' in config:raise ValueError
            store=Store(conninfo);store.migrate()
            if args.command=='revoke':
                CIAccess(store).revoke(args.project,args.credential)
                print('CI credential revoked')
                return 0
            # Reserve file first; never overwrite a credential or existing file.
            descriptor=os.open(args.token_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(descriptor,'w',encoding='ascii') as stream:
                credential,token=CIAccess(store).issue(args.project,args.kind,args.record,days=args.days,launch_limit=args.launch_limit)
                stream.write(token)
            print('CI credential created: '+credential)
            return 0
        if args.command=='gate':
            if args.junit and Path(args.junit).resolve()==Path(args.report).resolve():raise ValueError
            report=load_report(Path(args.report).read_bytes())
            if args.junit:Path(args.junit).write_bytes(junit(report))
        else:
            from redrag.service.store import _id
            if not 0 <= args.wait_seconds <= 3600:raise ValueError
            if Path(args.json).resolve()==Path(args.junit).resolve():raise ValueError
            base,project,kind,record=(_env(name) for name in ('REDRAG_CI_BASE_URL','REDRAG_CI_PROJECT','REDRAG_CI_KIND','REDRAG_CI_RECORD'))
            for value in (project,kind,record):_id(value)
            token_path=os.environ.get('REDRAG_CI_TOKEN_FILE')
            token=Path(token_path).read_text(encoding='ascii').strip() if token_path else _env('REDRAG_CI_TOKEN')
            from redrag.service.store import _token_hash
            _token_hash(token)
            if token_path and Path(token_path).resolve() in {Path(args.json).resolve(),Path(args.junit).resolve()}:raise ValueError
            prefix=f'/v1/ci/projects/{project}/{kind}/'
            if args.command=='launch':
                app,operation=_env('REDRAG_CI_APP_VERSION'),_env('REDRAG_CI_OPERATION_KEY')
                launched=json.loads(_request(base,prefix+record+'/launch',token,{'app_version':app,'operation_key':operation}))
                record=_id(launched['record_id'])
                print('Started a new target execution: '+record)
            else:print('Fetching stored results; target app is not executed')
            deadline=time.monotonic()+args.wait_seconds
            while True:
                report=load_report(_request(base,prefix+record+'/report',token))
                if (args.command!='launch' or report['execution'] in {'completed','interrupted','failed','cancelled'}
                        or report['cleanup']=='required' and report['execution']=='interrupted' or time.monotonic()>=deadline):break
                time.sleep(min(.5,max(0,deadline-time.monotonic())))
            Path(args.json).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            Path(args.junit).write_bytes(junit(report))
        code=report['gate']['exit_code']
        print('Gate: '+str(code)+' (0 complete, 1 recorded violation, 2 incomplete)')
        return code
    except Exception:
        print('CI report/request missing or invalid',file=sys.stderr)
        return 2


if __name__=='__main__':raise SystemExit(main())
