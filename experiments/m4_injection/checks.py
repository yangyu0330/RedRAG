"""Local disposable DB setup without printing credentials or passing CLI secrets."""

import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    # Reuse only the named task container. Do not inspect other projects.
    if not os.environ.get('REDRAG_TEST_DATABASE_URL'):
        raw=subprocess.check_output(['docker','inspect','redrag-m3-postgres'],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        container=json.loads(raw)[0]
        env=dict(item.split('=',1) for item in container['Config']['Env'] if '=' in item)
        from urllib.parse import quote
        from psycopg import connect,sql
        user=env.get('POSTGRES_USER','postgres')
        password=env.get('POSTGRES_PASSWORD','')
        admin=f'postgresql://{quote(user,safe="")}:{quote(password,safe="")}@127.0.0.1:55439/{env.get("POSTGRES_DB",user)}'
        with connect(admin,autocommit=True) as db:
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='redrag_ci'").fetchone():
                db.execute(sql.SQL('CREATE ROLE redrag_ci LOGIN PASSWORD {}').format(sql.Literal(password)))
            if not db.execute("SELECT 1 FROM pg_database WHERE datname='redrag_ci'").fetchone():
                db.execute('CREATE DATABASE redrag_ci OWNER redrag_ci')
        os.environ['REDRAG_TEST_DATABASE_URL']=f'postgresql://redrag_ci:{quote(password,safe="")}@127.0.0.1:55439/redrag_ci'
    args=sys.argv[1:] or ['-m','unittest','discover','-s','tests','-p','test_injection_sequences.py','-v']
    result=subprocess.run([sys.executable,*args],env=os.environ,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    raise SystemExit(result.returncode)


if __name__=='__main__':
    main()
