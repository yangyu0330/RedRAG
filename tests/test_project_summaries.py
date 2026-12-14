"""Project list summaries come from one run, with its device and scope."""

import unittest

from redrag.service.guided_run_views import project_rows


def example(project, code, **changes):
    summary = dict(run_id="run-" + project, prior_id=None, test_name="location", device_id="this",
                   family="F2", app="edition", status="completed", created_at=100_000,
                   exit=code, normal_failed=False, comparison="not_requested")
    summary.update(changes)
    return dict(project_id=project, display_name="Project " + project, device_id="this",
                test_name="location", summary=summary)


class ProjectSummaryTests(unittest.TestCase):
    def test_each_application_links_to_its_own_scoped_result(self):
        rows = project_rows([example("a", 1), example("b", 0)])
        first, second = rows.split("</li>")[:2]
        self.assertIn("정책 위반 관측", first)
        self.assertIn("검사 범위 통과", second)
        for fragment, app, style in [(first, "a", "fail"), (second, "b", "pass")]:
            self.assertIn("sdk-" + style, fragment)
            self.assertIn("F2 · location", fragment)
            self.assertIn(f'href="/projects/{app}/start/runs/run-{app}"', fragment)
            self.assertIn(f'href="/projects/{app}/start"', fragment)

    def test_preparation_pending_previous_and_missing_do_not_look_complete(self):
        prep = example("setup", 0)
        del prep["summary"]
        for row, label in [
            (prep, "검사 기준 작성"),
            (example("other", 0, device_id="prior"), "이전 연결 기록"),
            (example("wait", 0, status="waiting"), "새 요청 대기 중"),
            (example("stop", 1, status="cancelled"), "일부 위반 관측"),
            (example("missing", 2), "확인 필요"),
            (example("normal", 2, normal_failed=True), "정상 기능 미충족"),
        ]:
            fragment = project_rows([row])
            self.assertIn(label, fragment)
            self.assertNotIn("sdk-pass", fragment)
            self.assertNotIn("sdk-fail", fragment)
