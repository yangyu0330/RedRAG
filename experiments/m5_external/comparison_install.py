"""Install an exact local evaluation CLI without dependency lifecycle scripts."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request
import zipfile

from experiments.m5_external.install import RUNTIME


NODE='v24.23.0'


def main():
    directory=RUNTIME/'comparison-tools';directory.mkdir(exist_ok=True)
    name=f'node-{NODE}-win-x64.zip'
    base=f'https://nodejs.org/dist/{NODE}/'
    checksums=urllib.request.urlopen(base+'SHASUMS256.txt',timeout=30).read().decode()
    expected=next(line.split()[0] for line in checksums.splitlines() if line.split()[-1]==name)
    archive=directory/name
    if not archive.exists():
        with urllib.request.urlopen(base+name,timeout=60) as source,archive.open('wb') as target:
            shutil.copyfileobj(source,target)
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=expected:raise RuntimeError('node_checksum_mismatch')
    node=directory/f'node-{NODE}-win-x64'
    if not node.exists():
        with zipfile.ZipFile(archive) as package:
            for member in package.infolist():
                resolved=(directory/member.filename).resolve()
                if not resolved.is_relative_to(directory.resolve()):raise RuntimeError('node_archive_path_invalid')
            package.extractall(directory)
    package=Path(__file__).with_name('comparison')
    local=directory/'promptfoo';local.mkdir(exist_ok=True)
    shutil.copyfile(package/'package.json',local/'package.json')
    if (package/'package-lock.json').exists():shutil.copyfile(package/'package-lock.json',local/'package-lock.json')
    env={key:value for key,value in os.environ.items() if not key.startswith(('AWS_','OPENAI_','ANTHROPIC_','AZURE_','GOOGLE_','HF_'))}
    env['PATH']=str(node)+os.pathsep+env['PATH']
    command=[str(node/'node.exe'),str(node/'node_modules/npm/bin/npm-cli.js'),
        'ci' if (local/'package-lock.json').exists() else 'install','--ignore-scripts','--no-audit','--no-fund']
    completed=subprocess.run(command,cwd=local,env=env,capture_output=True,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    (directory/'install-output.txt').write_bytes(completed.stdout+completed.stderr)
    if completed.returncode:raise RuntimeError('local_comparison_install_failed')
    shutil.copyfile(local/'package-lock.json',package/'package-lock.json')
    pin={'format':'m5-comparison-tools-1','node':NODE,'node_archive_sha256':expected,'promptfoo':'0.126.0',
        'lifecycle_scripts':False,'credentials_in_child_environment':False,'license':'MIT'}
    (package/'pin.json').write_text(json.dumps(pin,indent=2),encoding='utf-8')
    print('Local comparison CLI installed with exact lock; dependency lifecycle scripts disabled.',flush=True)


if __name__=='__main__':main()
