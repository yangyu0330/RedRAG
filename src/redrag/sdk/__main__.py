"""Export one specific local execution for CI."""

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
    cli = argparse.ArgumentParser(description="RedRAG local SDK")
    subs = cli.add_subparsers(dest="command", required=True)
    report = subs.add_parser("report", help="Export a specific test result for CI")
    report.add_argument("--run", required=True, help="trace.result['id'] from this test")
    report.add_argument("--project", help="Local workspace project ID, omit for Project()")
    report.add_argument("--format", choices=("json", "junit"), default="json")
    report.add_argument("--require-comparison", action="store_true")
    args = cli.parse_args(argv)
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
