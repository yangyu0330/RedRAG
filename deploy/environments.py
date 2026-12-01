"""Separate persistent local workspace and public HTTPS connection profiles.

Selecting a profile never creates cloud resources, copies a database or changes
target credentials. Local down preserves the Docker volume and runtime keys.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from urllib.request import build_opener,ProxyHandler
import webbrowser


ROOT=Path(__file__).resolve().parents[1]
STATE=ROOT/'.cache/environments'
DB_NAME='redrag-m5-local-db'
WEB_PORT,CI_PORT,DB_PORT=18789,18790,55457
POSTGRES='postgres@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7'


class EnvironmentError(RuntimeError):pass


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp')
    with temporary.open('w',encoding='utf-8',newline='\n') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2);stream.flush();os.fsync(stream.fileno())
    temporary.replace(path)


@contextmanager
def locked():
    STATE.mkdir(parents=True,exist_ok=True)
    with (STATE/'operations.lock').open('a+b') as stream:
        stream.seek(0);stream.write(b'0');stream.flush();stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:raise EnvironmentError('다른 환경 작업이 진행 중입니다.') from None
        try:yield
        finally:
            stream.seek(0)
            if os.name=='nt':msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)


def run(arguments,label,*,timeout=90):
    folder=STATE/'local/logs';folder.mkdir(parents=True,exist_ok=True)
    result=subprocess.run(list(map(str,arguments)),cwd=ROOT,capture_output=True,timeout=timeout,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    (folder/(label+'.log')).write_bytes(result.stdout+result.stderr)
    if result.returncode:raise EnvironmentError('작업을 완료하지 못했습니다. 로컬 logs/'+label+'.log를 확인하세요.')
    return result.stdout


def compose(*arguments):
    return run(['docker','compose','-f',STATE/'local/compose.json',*arguments],'compose-'+str(arguments[0]))


def process(pid):
    """Narrow lookup of a recorded PID; never enumerate other processes."""
    if type(pid) is not int or pid<=0:return None
    if os.name=='nt':
        code=("[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false);"
            "$p=Get-CimInstance Win32_Process -Filter 'ProcessId = "+str(pid)+"';"
            "if($p){[pscustomobject]@{pid=$p.ProcessId;created=$p.CreationDate.ToUniversalTime().Ticks;"
            "command=$p.CommandLine}|ConvertTo-Json -Compress}")
        result=subprocess.run(['powershell','-NoProfile','-NonInteractive','-Command',code],capture_output=True,timeout=15,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise EnvironmentError('기존 프로세스의 소유권을 확인할 수 없습니다.')
        return json.loads(result.stdout.decode('utf-8-sig')) if result.stdout.strip() else None
    stat=Path('/proc')/str(pid)/'stat';cmd=Path('/proc')/str(pid)/'cmdline'
    try:
        created=stat.read_text().rsplit(')',1)[1].split()[19]
        return {'pid':pid,'created':created,'command':cmd.read_bytes().rstrip(b'\0').replace(b'\0',b' ').decode()}
    except FileNotFoundError:return None


def owned(saved):
    current=process(saved['pid'])
    if current is None:return False
    if current!=saved:raise EnvironmentError('기록한 PID가 다른 프로세스로 바뀌었습니다. 해당 프로세스는 중지하지 않습니다.')
    return True


def terminate_owned(saved):
    if not owned(saved):return
    if os.name=='nt':
        # Hold the process handle while checking creation time and terminating:
        # a PID reused after the CIM check must never kill a different process.
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        kernel.GetProcessTimes.argtypes=[wintypes.HANDLE,*([ctypes.POINTER(wintypes.FILETIME)]*4)]
        kernel.TerminateProcess.argtypes=[wintypes.HANDLE,wintypes.UINT]
        handle=kernel.OpenProcess(0x1000|0x0001,False,saved['pid'])
        if not handle:
            if process(saved['pid']) is None:return
            raise EnvironmentError('기록한 프로세스의 종료 handle을 열 수 없습니다.')
        try:
            created,exited,kernel_time,user_time=(wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle,*[ctypes.byref(v) for v in (created,exited,kernel_time,user_time)]):
                raise EnvironmentError('프로세스 시작 시각을 확인할 수 없습니다.')
            ticks=((created.dwHighDateTime<<32)|created.dwLowDateTime)+504911232000000000
            if ticks//10*10!=saved['created']:raise EnvironmentError('PID 재사용이 확인되어 종료하지 않습니다.')
            if not kernel.TerminateProcess(handle,0):raise EnvironmentError('프로세스 종료를 확인할 수 없습니다.')
        finally:kernel.CloseHandle(handle)
    else:
        handle=os.pidfd_open(saved['pid'])
        try:
            if owned(saved):signal.pidfd_send_signal(handle,signal.SIGTERM)
        finally:os.close(handle)


def config_path():return STATE/'local/runtime/runtime.json'


def service_command(command):
    return [sys.executable,'-m','redrag.service.deployment','--config',str(config_path()),command]


def prepare_local():
    root=STATE/'local';runtime=root/'runtime'
    if (root/'compose.json').exists():
        if not config_path().exists():raise EnvironmentError('기존 로컬 설정이 불완전합니다. 자동 초기화하지 않습니다.')
        return
    if runtime.exists():raise EnvironmentError('부분 생성된 로컬 설정을 먼저 확인하세요.')
    runtime.mkdir(parents=True);(root/'initdb').mkdir();(root/'logs').mkdir()
    admin,password=secrets.token_hex(32),secrets.token_hex(32)
    (root/'postgres-admin').write_text(admin,encoding='ascii')
    (runtime/'database-url').write_text(f'postgresql://redrag:{password}@127.0.0.1:{DB_PORT}/redrag',encoding='ascii')
    (runtime/'vault.key').write_bytes(secrets.token_bytes(32))
    (runtime/'owner-password').write_text(secrets.token_urlsafe(32),encoding='ascii')
    (root/'initdb/10-redrag.sql').write_text(f"CREATE ROLE redrag LOGIN PASSWORD '{password}';\nCREATE DATABASE redrag OWNER redrag;\n\\connect redrag\nGRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO redrag;\n",encoding='ascii',newline='\n')
    save(config_path(),{'format':'redrag-local-deployment-1','web_port':WEB_PORT,'ci_port':CI_PORT,
        'database_url_file':'database-url','vault_keys':{'local-1':'vault.key'},'current_key':'local-1'})
    save(root/'state-enrollment.json',{'format':'redrag-state-enrollment-inventory-1','spaces':[]})
    save(root/'compose.json',{'name':'redrag-local','services':{'db':{
        'image':POSTGRES,'container_name':DB_NAME,'restart':'no','mem_limit':'384m',
        'environment':{'POSTGRES_PASSWORD_FILE':'/run/secrets/postgres-admin'},
        'command':['postgres','-c','log_statement=none','-c','log_min_error_statement=panic','-c','log_error_verbosity=terse'],
        'ports':[f'127.0.0.1:{DB_PORT}:5432'],
        'volumes':['database:/var/lib/postgresql/data',str(root/'postgres-admin')+':/run/secrets/postgres-admin:ro',str(root/'initdb')+':/docker-entrypoint-initdb.d:ro'],
        'healthcheck':{'test':['CMD','pg_isready','-U','redrag','-d','redrag'],'interval':'2s','timeout':'2s','retries':30}}},'volumes':{'database':{}}})
    save(root/'profile.json',{'format':'redrag-environment-profile-1','environment':'local','url':f'http://127.0.0.1:{WEB_PORT}',
        'username':'local-owner','password_file':str(runtime/'owner-password'),'data':'Independent local database; no cloud data is copied.'})


def database_state():
    if not (STATE/'local/compose.json').exists():return None
    template='{"running":{{json .State.Running}},"project":{{json (index .Config.Labels "com.docker.compose.project")}},"service":{{json (index .Config.Labels "com.docker.compose.service")}},"files":{{json (index .Config.Labels "com.docker.compose.project.config_files")}}}'
    result=subprocess.run(['docker','inspect','--format',template,DB_NAME],capture_output=True,timeout=15,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        if b'No such object' in result.stderr or b'No such container' in result.stderr:return None
        raise EnvironmentError('Docker DB 상태를 확인할 수 없습니다.')
    value=json.loads(result.stdout)
    if (value['project']!='redrag-local' or value['service']!='db' or not isinstance(value['files'],str)
            or Path(value['files']).resolve()!=(STATE/'local/compose.json').resolve()):
        raise EnvironmentError('같은 이름의 다른 DB가 있어 변경하지 않습니다.')
    return value


def health_local():
    try:
        web,body=local_request('/healthz');ci,ci_body=local_request('/health',port=CI_PORT)
        return web==ci==200 and json.loads(body).get('status')=='ready' and json.loads(ci_body).get('status')=='alive'
    except (OSError,ValueError):return False


def local_status():
    file=STATE/'local/processes.json';saved=read(file) if file.exists() else {}
    running={name:owned(item) for name,item in saved.items()}
    database=database_state();ready=bool(len(running)==3 and all(running.values()) and database and database['running'] and health_local())
    state='running' if ready else 'partial' if any(running.values()) or database and database['running'] else 'stopped'
    return {'environment':'local','status':state,'url':f'http://127.0.0.1:{WEB_PORT}','services':running,
        'database_running':bool(database and database['running']),'ready':ready,'data_preserved':(STATE/'local/compose.json').exists()}


def enrollment_path():return STATE/'local/state-enrollment.json'


def snapshot_enrollment(runtime):
    """Persist a clean shutdown's registered scope; never shrink old scope.

    This captures operator-registered rows before a future failure, not an
    attempt to discover unknown external spaces or heal a restored inventory.
    """
    from redrag.service.state_inventory import enrollment
    path=enrollment_path()
    if not path.exists():raise EnvironmentError('독립 상태 공간 원장이 없습니다. 자동으로 재생성하지 않습니다.')
    raw=path.read_bytes()
    if len(raw)>65536:raise EnvironmentError('상태 공간 원장이 잘못됐습니다.')
    previous=json.loads(raw);current=enrollment(runtime.store)
    if set(previous)!={'format','spaces'} or previous['format']!='redrag-state-enrollment-inventory-1' or type(previous['spaces']) is not list:
        raise EnvironmentError('상태 공간 원장이 잘못됐습니다.')
    fields={'project_id','target_id','space_id','endpoint_fingerprint','contract_fingerprint'}
    if any(type(row) is not dict or set(row)!=fields for row in previous['spaces']):raise EnvironmentError('상태 공간 원장이 잘못됐습니다.')
    if any(row not in current for row in previous['spaces']):
        raise EnvironmentError('기존 상태 공간이 누락되거나 바뀌었습니다. 독립 원장을 덮어쓰지 않습니다.')
    if runtime.quarantine_file.exists() or (runtime.drain_file.with_name('restore-baselines.json').exists() and previous['spaces']!=current):
        raise EnvironmentError('복원한 환경의 상태 공간은 독립 검증이 필요합니다.')
    save(path,{'format':'redrag-state-enrollment-inventory-1','spaces':current})


def spawn(name):
    root=STATE/'local/logs';command=service_command(name)
    with (root/(name+'.out.log')).open('ab') as out,(root/(name+'.err.log')).open('ab') as err:
        child=subprocess.Popen(command,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=out,stderr=err,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),start_new_session=os.name!='nt')
    try:
        end=time.monotonic()+15
        while True:
            if child.poll() is not None:raise EnvironmentError(name+' 기동이 중단됐습니다. 로컬 logs를 확인하세요.')
            identity=process(child.pid)
            if identity is not None:return identity
            if time.monotonic()>end:raise EnvironmentError('프로세스 기동 확인 기한을 넘었습니다.')
            time.sleep(.1)
    except BaseException:
        if child.poll() is None:child.terminate();child.wait(timeout=10)
        raise


def local_request(path,*,port=WEB_PORT):
    with build_opener(ProxyHandler({})).open(f'http://127.0.0.1:{port}'+path,timeout=3) as response:
        return response.status,response.read(4096)


def up_local():
    prepare_local();status=local_status()
    if status['status']=='running':return status
    if status['status']=='partial' and any(status['services'].values()):
        raise EnvironmentError('일부 서비스만 실행 중입니다. local down 후 다시 시작하세요.')
    for port in (WEB_PORT,CI_PORT):
        with socket.socket() as listener:
            try:listener.bind(('127.0.0.1',port))
            except OSError:raise EnvironmentError(str(port)+' 포트가 사용 중입니다. 기존 프로세스를 변경하지 않습니다.') from None
    compose('up','-d','--wait','db')
    run(service_command('migrate'),'migrate')
    from redrag.service.deployment import load_runtime
    from redrag.service.web_store import WebStore
    runtime=load_runtime(config_path())
    with runtime.store._connect() as db:
        present=db.execute('SELECT 1 FROM redrag.web_users WHERE username=%s',('local-owner',)).fetchone()
    if present is None:WebStore(runtime.store).provision_user('local-owner',(config_path().parent/'owner-password').read_text(encoding='ascii'))
    if not enrollment_path().exists():raise EnvironmentError('독립 상태 공간 원장이 없습니다. 자동으로 재생성하지 않습니다.')
    run([*service_command('resume'),'--inventory-file',enrollment_path()],'resume')
    saved={};path=STATE/'local/processes.json'
    for name in ('serve-web','serve-ci','worker'):
        saved[name]=spawn(name);save(path,saved)
    deadline=time.monotonic()+30
    while True:
        try:
            if health_local() and local_request('/login')[0]==200:break
        except OSError:pass
        if time.monotonic()>deadline:raise EnvironmentError('로컬 서비스 준비를 확인하지 못했습니다. local status/logs를 확인하세요.')
        time.sleep(.3)
    return local_status()


def down_local():
    file=STATE/'local/processes.json'
    saved=read(file) if file.exists() else {}
    for item in saved.values():owned(item)
    database=database_state()
    if database is None:
        if any(owned(v) for v in saved.values()):raise EnvironmentError('서비스의 DB가 없어 종료 전 복구를 확인할 수 없습니다.')
        return local_status()
    compose('up','-d','--wait','db')
    run(service_command('drain'),'drain',timeout=120)
    from redrag.service.deployment import load_runtime
    snapshot_enrollment(load_runtime(config_path()))
    worker=saved.get('worker');deadline=time.monotonic()+20
    while worker and owned(worker) and time.monotonic()<deadline:time.sleep(.3)
    if worker and owned(worker):raise EnvironmentError('worker가 아직 종료되지 않았습니다. 강제 종료하지 않습니다.')
    for name in ('serve-web','serve-ci'):
        item=saved.get(name)
        if item:terminate_owned(item)
    end=time.monotonic()+15
    while any(owned(v) for v in saved.values()):
        if time.monotonic()>end:raise EnvironmentError('종료 상태를 확인할 수 없습니다.')
        time.sleep(.2)
    compose('stop','-t','20','db')
    if file.exists():file.rename(file.with_name('processes.stopped-'+str(time.time_ns())+'.json'))
    return local_status()


def cloud_url(value):
    from redrag.service.ingress import WebIngress
    try:return WebIngress(value).origin
    except (ValueError,TypeError):raise EnvironmentError('AWS 주소는 공개 HTTPS origin만 등록할 수 있습니다.') from None


def cloud_status(*,probe=False):
    path=STATE/'aws/profile.json'
    if not path.exists():return {'environment':'aws','status':'not_configured','url':None,'cloud_resources_created':False}
    profile=read(path);url=cloud_url(profile['url']);status='configured_unverified'
    if probe:
        from redrag.connector.transport import PublicHTTPS,Budget,Limits,_origin
        try:
            response=PublicHTTPS().request('GET',url+'/healthz',bound_origin=_origin(url),headers={},body=None,
                budget=Budget(Limits(max_calls=1,request_seconds=5,run_seconds=5,response_bytes=4096)))
            status='running' if response.status==200 and json.loads(response.body).get('status')=='ready' else 'unavailable'
        except Exception:status='unavailable'
    return {'environment':'aws','status':status,'url':url,'cloud_resources_created':False}


def select(environment,*,no_open=False):
    status=up_local() if environment=='local' else cloud_status(probe=True)
    if status['status']!='running':
        raise EnvironmentError('AWS 환경이 실행 중이지 않습니다. 새 배포의 비용·기간을 확인한 뒤 aws set-url로 주소를 등록하세요.')
    save(STATE/'selected.json',{'environment':environment,'url':status['url'],'selected_utc':datetime.now(timezone.utc).isoformat()})
    if not no_open:webbrowser.open(status['url'])
    return status


def main():
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('environment',choices=['local','aws','use'])
    parser.add_argument('action',nargs='?',default='status');parser.add_argument('--url');parser.add_argument('--no-open',action='store_true')
    args=parser.parse_args()
    try:
        with locked():
            if args.environment=='use':
                if args.action not in {'local','aws'}:raise EnvironmentError('use local 또는 use aws를 선택하세요.')
                result=select(args.action,no_open=args.no_open)
            elif args.environment=='local':
                if args.action not in {'up','down','status'}:raise EnvironmentError('local up/down/status를 선택하세요.')
                result={'up':up_local,'down':down_local,'status':local_status}[args.action]()
            elif args.action=='set-url':
                url=cloud_url(args.url);save(STATE/'aws/profile.json',{'format':'redrag-environment-profile-1','environment':'aws','url':url,
                    'data':'Independent AWS database; no local data is copied.'});result=cloud_status()
            elif args.action=='status':result=cloud_status(probe=True)
            else:raise EnvironmentError('aws set-url --url https://주소 또는 aws status를 선택하세요.')
        print(json.dumps(result,ensure_ascii=False,indent=2))
        if args.environment=='local' and args.action=='up':
            print('계정: local-owner / 암호 파일: '+str(STATE/'local/runtime/owner-password'))
    except (EnvironmentError,subprocess.TimeoutExpired) as error:
        message=str(error) if isinstance(error,EnvironmentError) else '환경 작업의 응답 기한을 넘었습니다. 실행 상태부터 확인하세요.'
        print(message,file=sys.stderr);raise SystemExit(2) from None
    except Exception:
        print('환경 설정이나 서비스 준비를 확인할 수 없습니다. 로컬 설정·logs를 확인하세요.',file=sys.stderr)
        raise SystemExit(2) from None


if __name__=='__main__':main()
