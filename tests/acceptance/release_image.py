"""Run the actual release container with an isolated database and normal signup.

From a clean checkout on Docker Desktop, run python -m tests.acceptance.release_image.
Only the resources created for this invocation are disposed of. The installed SDK
client uses a synthetic HTTPX model. This check never needs a model API key.
"""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import socket
import tempfile

from deploy import loopback, release
from tests.acceptance.sdk_https_flow import run
from tests.acceptance.project_zip import verify_quickstart


def wheel_in_image(stack, home):
    destination = Path(home) / "sdk"
    release.command("docker", "cp", stack.check_profile() + "-web:/app/sdk", str(destination))
    wheel, = destination.glob("redrag-*-py3-none-any.whl")
    print("Image SDK sha256", sha256(wheel.read_bytes()).hexdigest(), flush=True)
    return wheel


@contextmanager
def isolated_release():
    """Run the current commit with its own loopback TLS port and disposable volumes."""
    loopback.require_local_engine()
    revision = release.current_revision()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    parent = release.ROOT / ".cache"
    parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix="accept-") as folder:
        stack = release.Release(Path(folder) / "isolated", port)
        stack.initialize()
        project = stack.check_profile()
        try:
            stack.up(revision)
            assert release.command("docker", "port", project + "-db", "8443/tcp").decode().strip() == f"127.0.0.1:{port}"
            yield stack, revision
        finally:
            if stack.check_profile() == project:
                stack.compose(revision, "down", "--volumes")


@contextmanager
def deployment(home):
    with isolated_release() as (stack, revision):
        wheel = wheel_in_image(stack, home)
        with stack.client() as site:
            site.headers["Origin"] = stack.origin
            yield site, wheel
            verify_quickstart(site, home)
            stack.stop(revision)
            stack.up(revision)
            assert site.get("/").status_code == 200
            print("Authenticated workspace preserved after container restart", flush=True)


if __name__ == "__main__":
    run(service=deployment)
