"""Resolve each queued target independently; proof expiry is a waiting state."""

import threading

from redrag.service.state_sequence_worker import StateSequenceWorker
from redrag.service.state_sequences import StateSequences
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.store import StoreError


class PublicDispatcher:
    def __init__(self,connections):
        self.connections=connections
        self.store=connections.store

    def run_one(self,stop=None):
        stop=stop or threading.Event()
        for target in self.connections.enrolled():
            project,name=target['project_id'],target['target_id']
            try:
                self.connections.require_proof(project,name)
                identity=self.connections.identity_for(project,name)
                if identity._endpoint.profile.state is None:continue
                state=self.connections.state_for(project,name)
                # Existing external changes take precedence over a new queued
                # test that cannot fit in the remaining control-proof window.
                if state.recover_expired():return True
                with self.store._connect() as db:
                    queued=db.execute("SELECT run_seconds FROM redrag.state_sequences WHERE (project_id,target_id)=(%s,%s) AND status='queued' ORDER BY created_at LIMIT 1",
                        (project,name)).fetchone()
                if queued is not None and not self.connections.work_window(project,name,queued['run_seconds']):
                    # Reverify the same control file; never send a credential or
                    # exhaust recovery calls while permission is already absent.
                    continue
                if StateSequenceWorker(StateSequences(self.store),identity,state).run_one(stop):return True
            except StoreError as error:
                if error.code not in {'control_unverified','key_unavailable','not_found','deployment_draining'}:raise
                continue
        return WebSourceReviews(self.store).verify_next(self.connections.vault)

    def serve(self,stop):
        while not stop.is_set():
            if not self.run_one(stop):stop.wait(.5)
