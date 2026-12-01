"""Transaction boundary between new work and an administrative drain."""

from redrag.service.store import StoreError

LOCK=5928227285204487478


def require_admission(db):
    db.execute('SELECT pg_advisory_xact_lock_shared(%s)',(LOCK,))
    row=db.execute('SELECT draining FROM redrag.deployment_control WHERE singleton').fetchone()
    if row is None or row['draining']:raise StoreError('deployment_draining')


def close_admission(db):
    db.execute('SELECT pg_advisory_xact_lock(%s)',(LOCK,))
    db.execute('UPDATE redrag.deployment_control SET draining=true WHERE singleton')
