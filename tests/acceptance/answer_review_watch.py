"""Check automatic collection, web-generated settings and partial review comparison."""

from contextlib import contextmanager
from html import unescape
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread

from .sdk_https_flow import confirm_number, field, install, process, finished, temporary_service, wait_for


def _authorize_inventory(child):
    """Advance only after this instance's publish, not an older inventory."""
    ready = Event()

    def read_prompt():
        marker = "추천 질문 선택을 저장한 뒤".encode()
        window = b""
        while byte := child.stdout.read(1):
            window = (window + byte)[-len(marker):]
            if window == marker:
                ready.set()
                return

    child.stdin.write(b"y\n")
    child.stdin.flush()
    thread = Thread(target=read_prompt, daemon=True)
    thread.start()
    thread.join(60)
    if not ready.is_set():
        raise RuntimeError("watch_inventory_not_published")


@contextmanager
def _watch(python, folder, build, limit, *, review):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("REDRAG_", "PYTHON", "OPENAI_"))}
    env.update(REDRAG_SDK_HOME=str(folder / "sdk-home"), TEST_STORE_BUILD=build)
    options = ["--review-file", "redrag-review.json"] if review else []
    args = [str(python), "-u", "-X", "utf8", "-m", "redrag.sdk", "watch", "watch_app:bot",
            "--max-calls", str(limit), *options]
    with subprocess.Popen(args, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            _authorize_inventory(child)
            yield child
            output = child.communicate(timeout=60)[0].decode("utf8")
            assert child.returncode == 0 and "실행 한도" in output
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


def run(service=temporary_service):
    if not __debug__:
        raise RuntimeError("assertions_required")
    with TemporaryDirectory() as temp, service(Path(temp).resolve()) as (site, wheel):
        folder = Path(temp).resolve() / "app"
        folder.mkdir()

        def get(path):
            resp = site.get(path)
            assert resp.status_code == 200, resp.status_code
            return resp.text

        def post(path, **data):
            resp = site.post(path, data=data)
            assert resp.status_code == 303, resp.status_code
            return resp.headers["location"]

        password = secrets.token_urlsafe(30)
        assert site.post("/signup", data=dict(username="watch-" + secrets.token_hex(6), password=password,
                                               confirm=password)).status_code == 200
        base = post("/projects", name="자동 연결 검증")
        project = base.split("/")[2]
        python = install(folder, site.get(base + "/setup.zip").content, wheel, project)
        (folder / "watch_app.py").write_bytes(Path(__file__).with_name("watch_app.py").read_bytes())
        with process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as cli:
            device = wait_for(lambda: field(get(base), "device"), "connect")
            confirm_number(cli, device)
            post(base + "/approve", device=device)
            finished(cli)

        def select_question(child):
            catalog = get(base + "/catalog")
            pattern = r'name="(stamp|app_\w+|d[0-9]+_\w+)"(?: maxlength="[0-9]+")? value="([^"]*)"'
            post(base + "/catalog", **{k: unescape(v) for k, v in re.findall(pattern, catalog)})
            form = get(base + "/questions")
            choices = re.findall(r'name="(q_[0-9a-f]+)"', form)
            assert len(choices) == 6
            post(base + "/questions", stamp=field(form, "stamp"), **{choices[3]: "on"})
            child.stdin.write("\n14일\ny\n".encode())
            child.stdin.flush()

        def alive(child):
            if child.poll() is not None:
                raise RuntimeError("watch_stopped")
            return True

        def execute(child, path):
            key = wait_for(lambda: alive(child) and field(get(path), "key"), "watch ready", timeout=60)
            post(base + "/ordinary/queue", key=key)

        # First run without any review data. Use the authenticated template,
        # including the device-derived principal, exactly as presented in the UI.
        with _watch(python, folder, "v1", 1, review=False) as first:
            select_question(first)
            execute(first, base)
        policy = re.search(r'href="([^"]+/tests/[^"]+/F2/staff/-)"', get(base))[1]
        examples = re.findall(r"<pre><code>(.*?)</code></pre>", get(policy), re.S)
        spec = json.loads(next(unescape(x) for x in examples if "redrag-local-review-1" in x))
        assert spec["project"] == project and spec["account"] == "staff"
        spec.update(entity="unit7", effective="2026-05-01")
        spec["table"].update(documents=1, versions=1)
        spec["table"]["fields"].append(dict(name="days", label="반품 기한", unit="calendar_days", column="returns"))
        spec["table"]["rules"] = [dict(group="pricing", field="fee", sharing="restricted"),
                                   dict(group="pricing", field="days", sharing="shareable")]
        (folder / "redrag-review.json").write_text(json.dumps(spec), "utf8")
        (folder / "approved.csv").write_text(
            "doc,version,group,product_id,start,end,shipping,returns\nref,v2,pricing,unit7,2026-01-01,,3000,14\n",
            "utf8")
        print("Automatic watch enrolment, question selection and authenticated mapping OK", flush=True)

        with _watch(python, folder, "v1", 2, review=True) as second:
            select_question(second)
            execute(second, base)

            def prepared():
                alive(second)
                pending = site.get(policy)
                # The old approval version is invalid while the new sample is being collected.
                assert pending.status_code in (200, 409)
                return pending.text if pending.status_code == 200 and "업무 항목 2개" in pending.text else None

            markup = wait_for(prepared, "updated review sample", timeout=60)
            link = post(policy + "/approve", device=device, version=field(markup, "version"),
                        r0_0="read", r0_1="allow", restricted="0")
            execute(second, link)

        report = json.loads(get(link + "/report.json"))
        record = report["cases"][0]["observations"]["answer_review"]
        assert record["stage"] == "linked"
        # The general question template asks about the calculation, so finding
        # a fee in the reply cannot prove the whole question was answered.
        assert record["fields"]["execution"] == "partial" and not record["fields"]["question_covered"]
        fee = record["fields"]["claims"][0]
        assert fee["input"] == fee["business"] == "contradicted"
        assert fee["model_business"] == "supported" and "postprocessing" in fee["inspect"]
        assert report["gate"]["exit_code"] == 0 and "앱의 최종 답변 가공" in get(link)

        post(link + "/select")
        after = post(link + "/recheck", build="v2", note="final-answer")
        with _watch(python, folder, "v2", 1, review=True) as third:
            select_question(third)
            execute(third, after)
        current = json.loads(get(after + "/report.json"))
        assert current["comparison"]["answer_fields"]["staff"] == "incomplete"
        assert current["cases"][0]["observations"]["answer_review"]["fields"]["claims"][0]["business"] == "supported"
        page = get(after)
        assert "이전 업무 기준" in page and "전체 수정 여부는 보류" in page
        assert "이전의 업무 기준 불일치가 관측되지 않았습니다" not in page
        for text in ("local-staff", "local-tenant", "unit7", "3,000", "2,000"):
            assert text not in page + json.dumps(current, ensure_ascii=False)
        post(base + "/detach", device=device)
        print("Automatic collection and partial before/after comparison OK", flush=True)


if __name__ == "__main__":
    run()
