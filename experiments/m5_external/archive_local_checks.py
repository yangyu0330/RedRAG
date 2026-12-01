"""Export only allowlisted local rehearsal summaries, never keys or raw dumps."""

import hashlib
import json
from pathlib import Path
import subprocess

ROOT=Path(__file__).parent


def main():
    code="import json;from pathlib import Path;print(json.dumps({name:json.loads(Path(path).read_text()) for name,path in [('proxy','/lab/normal/proxy-checks.json'),('restore','/lab/restore-live/restore-checks.json'),('failure','/lab/failure/failure-checks.json')]}))"
    result=subprocess.run(['docker','run','--rm','--user','0','--entrypoint','python','--mount','type=volume,source=redrag-m5-lab,target=/lab',
        'redrag-m5-app:local','-c',code],capture_output=True,check=True,timeout=20)
    checks=json.loads(result.stdout)
    if any(type(value) is not bool for group in checks.values() for value in group.values()):raise ValueError('invalid_check_summary')
    body={'format':'m5-local-deployment-rehearsal-1','scope':'Linux amd64 Docker Desktop; private local CA; owned synthetic DB; not AWS/public-CA acceptance',
        'checks':checks,'passed':sum(value for group in checks.values() for value in group.values()),
        'total':sum(len(group) for group in checks.values()),'actual_model_calls':0,
        'additional_verified':['restored web and CI uid10001 running','uid10001 deployment readiness passed','TLS restored health200 and unauthenticated CI401'],
        'limits':['restore inventory in this DB rehearsal is empty; actual native-space readbacks tested separately',
            'config-read failure injected after real pg_restore; storage power-loss not simulated','ARM64 image not run locally','no deployed HTTPS flow yet'],
        'source_sha256':{name:hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in (
            'src/redrag/service/operations.py','src/redrag/service/state_inventory.py','src/redrag/service/deployment.py',
            'experiments/m5_external/deployment_rehearsal.py')}}
    (ROOT/'results/local-deployment-rehearsal.json').write_text(json.dumps(body,indent=2),encoding='utf-8')
    previous=json.loads(Path('.cache/m5/runtime/first-native-f6.json').read_text())
    (ROOT/'results/first-native-f6.json').write_text(json.dumps({key:previous[key] for key in ('format','project_id','sequence_id','result','status','steps')},indent=2),encoding='utf-8')
    print(json.dumps({'checks':body['total'],'passed':body['passed'],'actual_model_calls':0}))


if __name__=='__main__':main()
