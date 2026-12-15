"""Generate file-only secrets and a bounded single-host deployment (no AWS API).

Run as root on the dedicated Linux host. The directory must be new. No password,
key, DB URL or source body is printed. Local rehearsals use --directory /lab/...
with the same paths inside their containers.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

PINS={
    'postgres':'postgres@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7',
    'caddy':'caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0',
    'certbot':'certbot/certbot@sha256:c5698da859429ccee0fcc299a8000368198222d1f9e789ab6e388b491e8ce06d',
}


def prepare(directory,origin,*,name='redrag-m5',db_port=55451,tls_port=443,image='redrag-m5-app:local',
            bind_directory=None,loopback_port=None):
    root=Path(directory).resolve()
    parsed=urlsplit(origin)
    if (parsed.scheme!='https' or parsed.netloc!=parsed.hostname or parsed.path or parsed.query or parsed.fragment
            or not re.fullmatch(r'[a-z0-9.-]+',parsed.hostname or '')
            or not re.fullmatch(r'redrag-m5(?:-[a-z0-9-]+)?',name)
            or type(db_port) is not int or not 1024<=db_port<=65535
            or tls_port not in (443,8443)):raise ValueError('Invalid deployment configuration')
    local=loopback_port is not None
    if local and (type(loopback_port) is not int or not 1024<=loopback_port<=65535
                  or origin!='https://127.0.0.1' or tls_port!=8443 or bind_directory is not None):
        raise ValueError('Invalid loopback configuration')
    root.mkdir(mode=0o750,parents=True,exist_ok=False)
    def folder(path,mode=0o750):
        value=root/path;value.mkdir(mode=mode);return value
    def write(path,body,mode=0o440,group=10001):
        value=root/path
        with value.open('x',encoding='utf-8',newline='\n') as stream:stream.write(body)
        value.chmod(mode)
        if hasattr(os,'chown'):os.chown(value,0,group)
    def binary(path,body):
        value=root/path
        with value.open('xb') as stream:stream.write(body)
        value.chmod(0o440)
        if hasattr(os,'chown'):os.chown(value,0,10001)
    for path in ('runtime','initdb','acme','certificates','backups'):folder(path)
    # The official entrypoint becomes the postgres OS user before iterating
    # this directory. Only its initialization SQL is mounted into that path.
    (root/'initdb').chmod(0o755)
    # Service writers need only these two flags/journals; the config and keys
    # remain root-owned. Services mount this directory read-only.
    if hasattr(os,'chown'):os.chown(root/'runtime',0,10001)
    admin=secrets.token_hex(32);password=secrets.token_hex(32)
    write('postgres-admin',admin,0o400,0)
    binary('runtime/vault-1.key',secrets.token_bytes(32))
    binary('backup.key',secrets.token_bytes(32));(root/'backup.key').chmod(0o400)
    write('runtime/database-url',f'postgresql://redrag:{password}@127.0.0.1:{db_port}/redrag')
    config={'format':'redrag-deployment-1','public_origin':origin,'web_port':18001,'ci_port':18002,
        'database_url_file':'database-url','vault_keys':{'m5-1':'vault-1.key'},'current_key':'m5-1'}
    if local:
        from deploy.loopback import certificates
        ca,_,_,_=certificates(root/'certificates',caddy=True)
        write('runtime/workspace-ca.pem',ca.read_text('ascii'),0o444,0)
        del config['public_origin']
        config.update(format='redrag-loopback-proxy-1',loopback_port=loopback_port)
    write('runtime/runtime.json',json.dumps(config,indent=2))
    write('initdb/10-redrag.sql',f"CREATE ROLE redrag LOGIN PASSWORD '{password}';\nCREATE DATABASE redrag OWNER redrag;\n\\connect redrag\nGRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO redrag;\n",0o444,0)
    def common(image,memory):
        return {'image':image,'network_mode':'host','restart':'no','mem_limit':memory,
            'cpus':1,'pids_limit':128,'logging':{'driver':'local','options':{'max-size':'1m','max-file':'1','compress':'false'}}}
    db=common(PINS['postgres'],'384m')
    db.update(container_name=name+'-db',environment={'POSTGRES_PASSWORD_FILE':'/run/secrets/postgres-admin','PGPORT':str(db_port)},
        command=['postgres','-c','listen_addresses=127.0.0.1','-p',str(db_port),'-c','shared_buffers=64MB',
            '-c','max_connections=30','-c','log_statement=none','-c','log_min_error_statement=panic',
            '-c','log_error_verbosity=terse'],
        volumes=['database:/var/lib/postgresql/data',str(root/'postgres-admin')+':/run/secrets/postgres-admin:ro',str(root/'initdb')+':/docker-entrypoint-initdb.d:ro'],
        healthcheck={'test':['CMD','pg_isready','-h','127.0.0.1','-p',str(db_port),'-U','redrag','-d','redrag'],'interval':'3s','timeout':'2s','retries':40})
    services={'db':db}
    for service,command,memory in [('web','serve-web','192m'),('ci','serve-ci','192m'),('worker','worker','256m')]:
        item=common(image,memory)
        item.update(container_name=name+'-'+service,command=[command],read_only=True,user='10001:10001',
            security_opt=['no-new-privileges:true'],cap_drop=['ALL'],tmpfs=['/tmp:size=16m,mode=1777'],
            volumes=[str(root/'runtime')+':/run/redrag:ro'],depends_on={'db':{'condition':'service_healthy'}})
        services[service]=item
    ops=common(image,'256m')
    ops.update(profiles=['ops'],user='0:0',volumes=[str(root/'runtime')+':/run/redrag',
        str(root/'backups')+':/backups',str(root/'backup.key')+':/run/secrets/backup.key:ro',
        '/var/run/docker.sock:/var/run/docker.sock'],command=['readiness'])
    services['ops']=ops
    caddy=common(PINS['caddy'],'64m')
    caddy.update(container_name=name+'-proxy',read_only=True,tmpfs=['/tmp:size=8m,mode=1777','/config:size=1m','/data:size=1m'],
        command=['caddy','run','--config','/etc/caddy/Caddyfile','--adapter','caddyfile'],
        environment={'PUBLIC_HOST':parsed.hostname,'TLS_PORT':str(tls_port)},
        volumes=[str(root/'Caddyfile')+':/etc/caddy/Caddyfile:ro',str(root/'certificates')+':/certificates:ro',str(root/'acme')+':/acme:ro'])
    services['proxy']=caddy
    if local:
        # A private network namespace replaces Linux host networking on Desktop.
        # Only Caddy's HTTPS listener is published. PostgreSQL, web and CI still
        # use the production loopback addresses. Never mount the daemon socket.
        del services['ops']
        del db['network_mode']
        db['ports']=[f'127.0.0.1:{loopback_port}:{tls_port}']
        for service in ('web','ci','worker','proxy'):
            services[service]['network_mode']='service:db'
        caddy['depends_on']={'db':{'condition':'service_healthy'}}
    compose={'name':name,'services':services,'volumes':{'database':{}}}
    if local:
        # One network namespace uses one address. Avoid allocating another /16
        # from Docker Desktop's small default pool. Compose refuses overlapping subnets.
        a,b=sha256(name.encode("ascii")).digest()[:2]
        subnet=f"10.245.{a}.{b & 248}/29"
        compose["networks"]={"default":{"ipam":{"config":[{"subnet":subnet}]}}}
    write('compose.json',json.dumps(compose,indent=2),0o400,0)
    write('Caddyfile',caddy_config(parsed.hostname,tls_port),0o444,0)
    write('bootstrap.Caddyfile','{\n admin off\n auto_https off\n log {\n  output discard\n }\n}\n:80 {\n handle /.well-known/acme-challenge/* {\n  root * /acme\n  file_server\n }\n handle {\n  respond 404\n }\n}\n',0o444,0)
    deployment={'format':'redrag-single-host-1','origin':origin,'name':name,'db_port':db_port,'tls_port':tls_port,'pins':PINS}
    if local:
        deployment.update(format='redrag-local-release-1',origin=f'{origin}:{loopback_port}')
    write('deployment.json',json.dumps(deployment,indent=2),0o400,0)
    if bind_directory is not None:
        # A local Docker Desktop rehearsal stores files in a named Linux volume;
        # its daemon-visible mountpoint differs from this generator's /lab path.
        value=root/'compose.json'
        value.write_text(value.read_text().replace(str(root),str(Path(bind_directory))),encoding='utf-8')
    print('Deployment files prepared; no cloud resources created')


def caddy_config(host,port):
    return f'''{{
 admin off
 auto_https off
 default_sni {host}
 log {{
   output discard
 }}
 servers {{
   protocols h1 h2
   timeouts {{
     read_header 10s
     read_body 30s
     write 180s
     idle 60s
   }}
 }}
}}
:80 {{
 handle /.well-known/acme-challenge/* {{
   root * /acme
   file_server
 }}
 handle {{
   respond 404
 }}
}}
https://{host}:{port} {{
 tls /certificates/fullchain.pem /certificates/privkey.pem
 request_body {{
   max_size 2MB
 }}
 @target path /m5/* /.well-known/redrag-control
 handle @target {{
   header {{
     Content-Security-Policy "default-src 'none'; frame-ancestors 'none'"
     X-Content-Type-Options nosniff
     Cache-Control no-store
   }}
   reverse_proxy 127.0.0.1:18896 {{
     header_up -Cookie
     header_up -Forwarded
     header_up -X-Forwarded-Host
     header_down -Set-Cookie
     transport http {{
       response_header_timeout 150s
     }}
   }}
 }}
 @ci path /v1/ci/*
 handle @ci {{
   reverse_proxy 127.0.0.1:18002 {{
     header_up Host {host}
     header_up X-Forwarded-Proto https
     header_up -Forwarded
     header_up -X-Forwarded-Host
   }}
 }}
 handle {{
   reverse_proxy 127.0.0.1:18001 {{
     header_up Host {host}
     header_up X-Forwarded-Proto https
     header_up -Forwarded
     header_up -X-Forwarded-Host
   }}
 }}
}}
https://:{port} {{
 tls /certificates/fullchain.pem /certificates/privkey.pem
 respond 404
}}
'''


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',required=True);parser.add_argument('--origin',required=True)
    parser.add_argument('--name',default='redrag-m5');parser.add_argument('--db-port',type=int,default=55451)
    parser.add_argument('--tls-port',type=int,default=443);parser.add_argument('--image',default='redrag-m5-app:local')
    parser.add_argument('--bind-directory')
    args=parser.parse_args()
    prepare(args.directory,args.origin,name=args.name,db_port=args.db_port,tls_port=args.tls_port,image=args.image,bind_directory=args.bind_directory)
