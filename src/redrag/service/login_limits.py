"""Durable bounded public login work; forwarded addresses grant no privilege."""

import hashlib
from threading import BoundedSemaphore


class PublicLogin:
    """One deployed web process, at most two simultaneous password KDFs.

    Reserve inside the worker thread and release only after KDF completion, even
    if the HTTP caller disconnects. Overflow does not wait in an unbounded queue.
    """
    def __init__(self,store,workspace):
        self.store,self.workspace=store,workspace
        self.slots=BoundedSemaphore(2)

    def login(self,username,password):
        if not self.slots.acquire(blocking=False):return False,None
        try:
            if not reserve_login(self.store,username):return False,None
            return True,self.workspace.login(username,password)
        finally:self.slots.release()


def reserve_login(store,username):
    # The global ceiling also bounds arbitrary-name rows and password KDF work.
    buckets=[(b'global',60),('user\0'+username,5)]
    with store._connect() as db:
        db.execute('DELETE FROM redrag.web_login_windows WHERE window_end<=clock_timestamp()')
        for label,ceiling in buckets:
            encoded=label if type(label) is bytes else label.encode('utf-8')
            bucket=hashlib.sha256(b'redrag-public-login-1\0'+encoded).digest()
            row=db.execute('''INSERT INTO redrag.web_login_windows(bucket,window_end,calls)
                VALUES (%s,clock_timestamp()+interval '1 minute',1)
                ON CONFLICT(bucket) DO UPDATE SET calls=redrag.web_login_windows.calls+1
                WHERE redrag.web_login_windows.calls<%s RETURNING 1''',(bucket,ceiling)).fetchone()
            if row is None:return False
    return True
