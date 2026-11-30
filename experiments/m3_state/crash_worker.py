"""Fault injector: terminate after target response, before DB confirmation."""

import argparse
import os
from pathlib import Path

from redrag.service.secrets import SecretVault
from redrag.service.state_control import LocalStateEndpoint, StateControl, StateWorker
from redrag.service.store import Store
from redrag.service.web_identity import LocalIdentityEndpoint


def main():
    parser = argparse.ArgumentParser()
    for field in ("identity","control","certificate","vault-key","project","operation","crash-action"):
        parser.add_argument("--"+field,required=True)
    args = parser.parse_args()

    class CrashEndpoint(LocalStateEndpoint):
        def exchange(self, request, credential):
            response = super().exchange(request,credential)
            if request["action"] == args.crash_action:
                os._exit(73)
            return response

    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    vault = SecretVault(store,{"m3":Path(args.vault_key).read_bytes()},current_revision="m3")
    endpoint = CrashEndpoint(LocalIdentityEndpoint(args.identity,Path(args.certificate).read_bytes()),args.control)
    worker = StateWorker(StateControl(store),vault,endpoint)
    if args.crash_action == "apply":
        worker.apply(args.project,args.operation)
    else:
        worker.recover(args.project,args.operation)


if __name__ == "__main__":
    main()
