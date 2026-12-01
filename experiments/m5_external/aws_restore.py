"""Prepare an independent local Linux DB for the actual AWS encrypted backup.

Uses the exact deployed source archive and new task-only Docker names. Preparing
an empty environment is not evidence that any AWS backup has been restored.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile

from experiments.m5_external.aws_acceptance import origin, save


REPO = Path(__file__).resolve().parents[2]
NAME = 'redrag-m5-aws-restore'
FILES = NAME + '-files'
SHA = 'd37b874975858a1e97057d920183021edca42465'
ARCHIVE_SHA = 'e6be0c17ad297853be1890cd01c2a2ea1260f501ac141dfe598633290c80c2ca'
IMAGE = NAME + ':d37b874'
DB_PORT = 55455


def docker(root, label, *arguments, timeout=60):
    result = subprocess.run(['docker', *map(str, arguments)], capture_output=True, timeout=timeout)
    (root / (label + '.log')).write_bytes(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError('Independent restore preparation unconfirmed: ' + label)
    return result.stdout


def prepare(trial, *, directory=None, name=NAME, sha=SHA, archive_sha=ARCHIVE_SHA, archive=None, db_port=DB_PORT):
    NAME,FILES,SHA,ARCHIVE_SHA,IMAGE,DB_PORT = name,name+'-files',sha,archive_sha,name+':'+sha[:7],db_port
    root = Path(directory) if directory is not None else REPO / '.cache/m5/independent-restore'
    root.mkdir(exist_ok=False)
    # All prior task containers/volumes, including failed rehearsals, remain.
    existing = docker(root, 'existing-containers', 'ps', '-a', '--format', '{{.Names}}').decode().splitlines()
    volumes = docker(root, 'existing-volumes', 'volume', 'ls', '--format', '{{.Name}}').decode().splitlines()
    if any(name.startswith(NAME) for name in existing) or any(name.startswith(NAME) for name in volumes):
        raise RuntimeError('Independent restore names already exist; preserve existing data')
    archive = Path(archive) if archive is not None else REPO / '.cache/m5/deployment/source-d37b874.tar'
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA:
        raise RuntimeError('Deployed source archive mismatch')
    source = root / 'source'
    source.mkdir()
    with tarfile.open(archive) as stream:
        stream.extractall(source, filter='data')
    docker(root, 'build', 'build', '--build-arg', 'REDRAG_RELEASE_SHA=' + SHA,
           '-f', source / 'deploy/m5/Dockerfile', '-t', IMAGE, source, timeout=900)
    label = docker(root, 'image-label', 'image', 'inspect', '--format',
                   '{{index .Config.Labels "org.opencontainers.image.revision"}}', IMAGE).decode().strip()
    if label != SHA:
        raise RuntimeError('Independent image release mismatch')
    docker(root, 'volume-create', 'volume', 'create', '--label', 'redrag.task=m5-aws-independent-restore', FILES)
    mount = json.loads(docker(root, 'volume-inspect', 'volume', 'inspect', FILES))[0]['Mountpoint']
    if mount != '/var/lib/docker/volumes/' + FILES + '/_data':
        raise RuntimeError('Unexpected dedicated Linux volume location')
    docker(root, 'prepare', 'run', '--rm', '--network', 'none', '--user', '0', '--entrypoint', 'python',
           '--mount', 'type=volume,source=' + FILES + ',target=/lab',
           '--mount', 'type=bind,source=' + str(source) + ',target=/source,readonly',
           IMAGE, '/source/deploy/m5/prepare.py', '--directory', '/lab/restore',
           '--bind-directory', mount + '/restore', '--name', NAME, '--db-port', str(DB_PORT),
           '--origin', origin(trial), '--image', IMAGE)
    compose = docker(root, 'compose-read', 'run', '--rm', '--network', 'none', '--user', '0',
                     '--entrypoint', 'python', '--mount', 'type=volume,source=' + FILES + ',target=/lab',
                     IMAGE, '-c', "from pathlib import Path;import sys;sys.stdout.buffer.write(Path('/lab/restore/compose.json').read_bytes())")
    config = json.loads(compose)
    if config['name'] != NAME or config['services']['db']['container_name'] != NAME + '-db':
        raise RuntimeError('Dedicated restore container mismatch')
    (root / 'compose.json').write_bytes(compose)
    docker(root, 'db-start', 'compose', '-f', root / 'compose.json', 'up', '-d', '--wait', 'db', timeout=120)
    # No migrations or application writes: the restore must target an empty DB.
    code = """from pathlib import Path
import json
from redrag.service.deployment import load_runtime
r=load_runtime(Path('/lab/restore/runtime/runtime.json'))
with r.store._connect() as db:
 empty=db.execute("SELECT to_regnamespace('redrag') IS NULL AS empty").fetchone()['empty']
if not empty:raise SystemExit(2)
print(json.dumps({'clean_application_database':True,'database_port':DB_PORT,'migrations_applied':False}))
"""
    code = code.replace('DB_PORT',str(DB_PORT))
    clean = json.loads(docker(root, 'empty-database', 'run', '--rm', '--network', 'host', '--user', '0',
                      '--entrypoint', 'python', '--mount', 'type=volume,source=' + FILES + ',target=/lab', IMAGE, '-c', code))
    save(root / 'prepared.json', {'format': 'm5-independent-restore-preparation-1',
         'created_utc': datetime.now(timezone.utc).isoformat(), 'release_sha': SHA,
         'source_archive_sha256': ARCHIVE_SHA, 'environment': 'local Docker Linux amd64, separate from AWS VM/EBS',
         'files_volume': FILES, 'database_container': NAME + '-db', 'checks': clean,
         'actual_aws_backup_restored': False, 'additional_model_sends': 0})
    print('Independent Linux restore target prepared from deployed source; application DB empty; AWS restore still pending')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare'])
    parser.add_argument('--directory', required=True, type=Path)
    args = parser.parse_args()
    prepare(args.directory.resolve())


if __name__ == '__main__': main()
