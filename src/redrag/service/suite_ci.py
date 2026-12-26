"""One project, one device, one approved case. Tokens never grant workspace access."""

from __future__ import annotations

import re

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError
from redrag.service.store import StoreError, _token_hash
from redrag.service.suite_store import enqueue, get_run
from redrag.service.web_runs import show
from redrag.service.web_suite_views import root, view
from redrag.service.web_suites import export, public_report


def workflow(origin, project, name, mode):
    """No checkout or third-party actions. Credentials are passed via the environment."""
    local = origin.startswith("https://127.0.0.1:")
    runner = "[self-hosted, redrag-local]" if local else "ubuntu-24.04"
    ca = 'cafile=os.environ["REDRAG_CA_FILE"]' if local else ""
    inputs = (
        ""
        if mode == "queue"
        else """
    inputs:
      run:
        description: 'RedRAG run ID'
        required: true
        type: string"""
    )
    start = (
        'result = api("/queue", b"")\n          run = result["run"]'
        if mode == "queue"
        else 'run = os.environ["RUN_ID"]'
    )
    return f"""name: 'RedRAG {name}'
on:
  workflow_dispatch:{inputs}
permissions: {{}}
jobs:
  verify:
    runs-on: {runner}
    timeout-minutes: 16
    steps:
      - name: Check the approved app request
        env:
          REDRAG_CI_TOKEN: ${{{{ secrets.REDRAG_CI_TOKEN }}}}
          RUN_ID: ${{{{ inputs.run }}}}
        shell: python
        run: |
          import json, os, re, ssl, time, urllib.request
          class Direct(urllib.request.HTTPRedirectHandler):
              def redirect_request(self, *args):
                  return None
          ctx = ssl.create_default_context({ca})
          opener = urllib.request.build_opener(Direct, urllib.request.ProxyHandler({{}}),
                                                urllib.request.HTTPSHandler(context=ctx))
          def api(path, data=None):
              req = urllib.request.Request("{origin}/suite-ci/{project}" + path, data=data,
                    headers={{"Origin": "{origin}", "Authorization": "Bearer " + os.environ["REDRAG_CI_TOKEN"]}})
              try:
                  with opener.open(req, timeout=15) as res:
                      return json.load(res)
              except (OSError, ValueError):
                  raise SystemExit(2)
          {start}
          if not re.fullmatch("[a-f0-9]{{32}}", run):
              raise SystemExit(2)
          for _ in range(90):
              report = api("/runs/" + run)
              if report["status"] in ("done", "blocked", "cancelled"):
                  result = report["result"] or {{}}
                  print(report["status"], result.get("verdict", "INCOMPLETE"), run)
                  raise SystemExit(result.get("exit_code", 2))
              time.sleep(10)
          raise SystemExit(2)
"""


def secret_view(user, project, name, token, origin, mode):
    where = (
        "로컬 HTTPS에는 같은 호스트의 격리된 전용 실행기가 필요합니다. "
        "신뢰하는 비공개 저장소에서만 redrag-local 라벨을 지정하고 "
        "실행기 환경 변수 REDRAG_CA_FILE에 workspace-ca.pem의 절대 경로를 설정하세요. "
        "개인키를 지정하지 마세요."
        if origin.startswith("https://127.0.0.1:")
        else "공개 HTTPS에 연결할 수 있는 GitHub 실행기를 사용합니다."
    )
    body = f"""<section class="panel"><h2>GitHub Actions 연결</h2>
      <p>저장소의 Actions 비밀값 <code>REDRAG_CI_TOKEN</code>으로 등록하세요. 키를 파일이나 로그에 붙여 넣지 마세요.
      기존 키는 폐기했습니다. 이 키는 30일 동안 현재 승인된 {show(name)}에만 유효합니다.</p>
      <details><summary>한 번만 표시되는 키</summary><code>{token}</code></details>
      <p>아래 파일을 <code>.github/workflows/redrag.yml</code>로 저장하세요. 앱 실행기가 필요합니다.
      {where}</p>
      <pre>{show(workflow(origin, project, name, mode))}</pre>
      <a href="{root(project)}">정책 검사로 돌아가기</a></section>"""
    return view(user, project, "CI 키 보관", body)


def install(app, store):
    def service(project, request, run=None, kind=None):
        auth = request.headers.getlist("authorization")
        if request.cookies or len(auth) != 1 or not re.fullmatch("Bearer [a-f0-9]{64}", auth[0]):
            return JSONResponse({"error": "unauthorized"}, 401)
        with store._connect() as db:
            token = _token_hash(auth[0][7:])
            db.execute("SELECT 1 FROM redrag.web_projects WHERE project_id=%s FOR UPDATE", (project,))
            item = db.execute(
                """
                SELECT t.device_id,t.name,t.approval,t.can_queue,c.plan
                FROM redrag.suite_ci t JOIN redrag.suite_cases c USING(project_id,device_id,name)
                JOIN redrag.guided_devices d USING(project_id,device_id)
                WHERE project_id=%s AND d.state='active' AND t.token_hash=%s AND t.expires>clock_timestamp()
            """,
                (project, token),
            ).fetchone()
            if not item or not item["plan"] or digest(item["plan"]) != item["approval"]:
                return JSONResponse({"error": "unauthorized"}, 401)
            if run is None:
                if not item["can_queue"]:
                    return JSONResponse({"error": "forbidden"}, 403)
                try:
                    rid = enqueue(
                        db, (project, item["device_id"]), item["name"], item["approval"], trigger="ci"
                    )
                except LocalError:
                    return JSONResponse({"error": "unavailable"}, 409)
                return JSONResponse({"run": rid}, 202)
            try:
                row = get_run(db, project, run)
                if (
                    row["device_id"] != item["device_id"]
                    or row["name"] != item["name"]
                    or digest(row["plan"]) != item["approval"]
                ):
                    raise StoreError("not_found")
                return export(row, kind) if kind else JSONResponse(public_report(row))
            except StoreError:
                return JSONResponse({"error": "not_found"}, 404)

    @app.post("/suite-ci/{project}/queue")
    async def queue(project: str, request: Request):
        if request.headers.get("content-length", "0") != "0" or "transfer-encoding" in request.headers:
            return Response(status_code=400)
        return await run_in_threadpool(service, project, request)

    @app.get("/suite-ci/{project}/runs/{run}")
    @app.get("/suite-ci/{project}/runs/{run}/{kind}")
    def report(project: str, run: str, request: Request, kind: str | None = None):
        return service(project, request, run, kind)
