"""Pair an SDK installation or export a recorded result for CI."""

import argparse
import json
import sqlite3
import sys
from xml.etree import ElementTree as ET

from redrag.sdk import LocalError, Project


def _exit_code(result, require_comparison):
    if result["status"] == "FAIL":
        return 1
    if result["status"] != "PASS" or not result["complete"]:
        return 2
    if require_comparison and result["comparison_state"] not in {"not_observed", "still_satisfied"}:
        return 2
    return 0


def _junit(result, code):
    suite = ET.Element("testsuite", name="redrag.local", tests="1",
                       failures=str(int(code == 1)), errors=str(int(code == 2)))
    test = ET.SubElement(suite, "testcase", classname="redrag.local", name=result["case"])
    if code:
        reason = "policy deviation" if code == 1 else "missing evidence or comparison"
        ET.SubElement(test, "failure" if code == 1 else "error", message=reason)
    ET.SubElement(test, "system-out").text = json.dumps(result, ensure_ascii=True)
    return ET.tostring(suite, encoding="unicode")


def main(argv=None):
    cli = argparse.ArgumentParser(description="RedRAG SDK")
    subs = cli.add_subparsers(dest="command", required=True)
    link = subs.add_parser("connect", help="Pair this app with its RedRAG HTTPS project")
    link.add_argument("settings", nargs="?", default="redrag-project.json")
    link.add_argument("--no-browser", action="store_true", help="Use the current project tab to approve")
    report = subs.add_parser("report", help="Export a specific test result for CI")
    report.add_argument("--run", required=True, help="trace.result['id'] from this test")
    report.add_argument("--project", help="Local workspace project ID, omit for Project()")
    report.add_argument("--format", choices=("json", "junit"), default="json")
    report.add_argument("--require-comparison", action="store_true")
    linked = subs.add_parser("linked-report", help="Read a specific approved run from the paired HTTPS project")
    linked.add_argument("--project", required=True)
    linked.add_argument("--run", required=True)
    linked.add_argument("--format", choices=("json", "junit"), default="json")
    linked.add_argument("--require-comparison", action="store_true")
    args = cli.parse_args(argv)
    if args.command == "linked-report":
        try:
            from redrag.core.reporting import comparison_exit, junit, validate_report
            from redrag.sdk.linked import LinkedProject
            result = validate_report(LinkedProject(args.project).report(args.run))
            if result["source"]["project_id"] != args.project or result["source"]["record_id"] != args.run:
                raise ValueError
            code = comparison_exit(result, args.require_comparison)
            if args.format == "junit":
                print(junit(result, require_comparison=args.require_comparison).decode("utf-8"))
            else:
                print(json.dumps(result, ensure_ascii=True))
            return code
        except (ValueError, OSError, ImportError, KeyError, TypeError):
            print("프로젝트 연결과 검사 번호, 기록 보관 기간을 확인하세요.", file=sys.stderr)
            return 2
    if args.command == "connect":
        try:
            from redrag.sdk.linked import connect
            connect(args.settings, browser=not args.no_browser)
        except ImportError:
            cli.error("Install the linked SDK package shown on your project page.")
        except (LocalError, OSError) as exc:
            reasons = {"connection_file_unavailable": "다운로드한 설정 파일이 있는 폴더에서 실행하세요.",
                       "already_connected": "이미 연결된 프로젝트입니다. 교체하려면 먼저 기존 연결을 해제하세요.",
                       "workspace_unavailable": "웹 실행 상태와 설정 파일을 확인하세요.",
                       "device_expired": "승인 대기 시간이 끝났습니다. 연결을 다시 시작하세요."}
            print(reasons.get(str(exc), "프로젝트와 설정 파일을 확인한 뒤 다시 연결하세요."), file=sys.stderr)
            return 2
        return 0
    try:
        result = Project(args.project).report(args.run)
    except (LocalError, OSError, sqlite3.Error):
        print("RedRAG could not read that local run.", file=sys.stderr)
        return 2
    code = _exit_code(result, args.require_comparison)
    print(_junit(result, code) if args.format == "junit" else json.dumps(result, ensure_ascii=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
