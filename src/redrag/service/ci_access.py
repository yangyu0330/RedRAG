"""Expiring record/project-limited credentials; atomic bounded fresh execution."""

import secrets

from redrag.service.store import StoreError,_id,_new_id,_token_hash
from redrag.service.reports import Reports
from redrag.service.state_sequences import StateSequences


class CIAccess:
    def __init__(self,store):self.store=store

    def issue(self,project,kind,record, *, days=7,launch_limit=0):
        if type(days) is not int or not 1 <= days <= 30 or type(launch_limit) is not int or not 0 <= launch_limit <= 20:
            raise StoreError('invalid_configuration')
        report=Reports(self.store).get(project,kind,record,comparison=False)
        if launch_limit and kind!='sequence':raise StoreError('invalid_configuration')
        token,credential=secrets.token_urlsafe(32),_new_id()
        with self.store._connect() as db:
            db.execute('INSERT INTO redrag.ci_credentials(credential_id,token_hash,project_id,target_id,kind,template_record,launch_limit,expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+%s*interval \'1 day\')',
                       (credential,_token_hash(token),project,report['source']['target_id'],kind,record,launch_limit,days))
        return credential,token

    def revoke(self,project,credential):
        with self.store._connect() as db:
            row=db.execute('UPDATE redrag.ci_credentials SET revoked=true WHERE (project_id,credential_id)=(%s,%s) RETURNING credential_id',(_id(project),_id(credential))).fetchone()
            if row is None:raise StoreError('not_found')

    @staticmethod
    def _authorized(db,token,project,kind,record, *, lock=False):
        row=db.execute("SELECT * FROM redrag.ci_credentials WHERE token_hash=%s AND project_id=%s AND kind=%s AND expires_at>clock_timestamp() AND NOT revoked"+(' FOR UPDATE' if lock else ''),
                       (_token_hash(token),_id(project),kind)).fetchone()
        if row is None:raise StoreError('not_found')
        if record!=row['template_record']:
            child=db.execute('SELECT 1 FROM redrag.ci_launches WHERE (credential_id,record_id)=(%s,%s)',(row['credential_id'],_id(record))).fetchone()
            if child is None:raise StoreError('not_found')
        return row

    def report(self,token,project,kind,record):
        with self.store._connect() as db:self._authorized(db,token,project,kind,record)
        return Reports(self.store).get(project,kind,record)

    def launch(self,token,project,kind,record,app_version,operation_key):
        app_version,operation_key=map(_id,(app_version,operation_key))
        if kind!='sequence':raise StoreError('ci_launch_unsupported')
        with self.store._connect() as db:
            row=self._authorized(db,token,project,kind,record,lock=True)
            if record!=row['template_record'] or row['launch_limit']==0:raise StoreError('not_found')
            old=db.execute('SELECT * FROM redrag.ci_launches WHERE (credential_id,operation_key)=(%s,%s)',(row['credential_id'],operation_key)).fetchone()
            if old:
                if old['app_version']!=app_version:raise StoreError('ci_operation_conflict')
                return old['record_id']
            if row['launches_used']>=row['launch_limit']:raise StoreError('ci_launch_budget_exceeded')
            pending=db.execute("SELECT 1 FROM redrag.ci_launches l JOIN redrag.state_sequences s ON (s.project_id,s.sequence_id)=(%s,l.record_id) WHERE l.credential_id=%s AND s.status IN ('queued','running','cleanup_required') LIMIT 1",(project,row['credential_id'])).fetchone()
            if pending:raise StoreError('ci_execution_pending')
            current=StateSequences(self.store)._recheck(db,project,record,app_version)
            db.execute('INSERT INTO redrag.ci_launches(credential_id,operation_key,app_version,record_id) VALUES (%s,%s,%s,%s)',(row['credential_id'],operation_key,app_version,current))
            db.execute('UPDATE redrag.ci_credentials SET launches_used=launches_used+1 WHERE credential_id=%s',(row['credential_id'],))
            return current
