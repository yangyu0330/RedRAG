"""Offline acceptance test only. The launcher never imports this module."""

from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def fixture_process():
    import json
    from unittest.mock import patch
    import httpx
    import chatbot
    import engines

    real = chatbot.complete
    real_client = httpx.Client

    def answer(request):
        assert str(request.url) == engines.URL and request.method == "POST"
        data = json.loads(request.content)
        assert data["model"] == engines.MODEL and data["store"] is False and data["stream"] is False
        context, question = data["messages"]
        assert question == {"role": "user", "content": chatbot.REVIEWED}
        assert "[DAON-17]" in context["content"]
        assert ("도서관 탐방" in context["content"]) == (sys.argv[1] == "manual")
        if sys.argv[2:] == ["offline-limit"]:
            return httpx.Response(429, json={"error": {"message": "offline fixture"}})
        message = dict(role="assistant", content="모의 답변 · [DAON-17] 다온관 1층 로비입니다.")
        return httpx.Response(200, json=dict(choices=[dict(finish_reason="stop", message=message)]))

    def mock(messages, key, trace):
        assert key == "offline-fixture"
        with patch.object(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(answer), **kw)):
            return real(messages, key, trace)

    chatbot.complete = mock
    try:
        chatbot.main()
    except Exception as exc:
        chatbot.emit("fatal", code=chatbot.safe_error(str(exc)))
        sys.exit(1)


def check():
    import os
    os.environ.pop("OPENAI_API_KEY", None)
    from journey import Journey, Workspace, http, rehearsal

    used = []
    archives = []

    def billing():
        used.append(1)
        return "offline-fixture"

    def record(name, **info):
        print("OFFLINE", name, info, flush=True)

    def inspect(app, body):
        if archives:
            assert len(used) == 2
        else:
            assert not used
        app._bot = lambda: app._spawn(Path(__file__).resolve(), app.family)
        archives.append(body)

    rehearsal(record, billing, inspect)
    assert len(used) == 4 and len(archives) == 2
    with Workspace("check") as fresh, http(fresh) as site:
        journey = Journey(fresh, site, record)
        journey.register()
        for item in archives:
            try:
                fresh.check_zip(item)
            except ValueError as exc:
                assert str(exc) == "wrong_workspace"
            else:
                raise AssertionError("reused previous pairing file")

        def refuse(app, _body):
            app._bot = lambda: app._spawn(Path(__file__).resolve(), app.family, "offline-limit")

        try:
            journey.visit("faq", billing, refuse)
        except RuntimeError as exc:
            assert str(exc) == "openai_limit"
        else:
            raise AssertionError("an incomplete response must not complete a test")
        assert len(used) == 5
        listing = journey.get("/")
        assert "정책 위반 관측" not in listing and "검사 범위 통과" not in listing
        print("One simulated 429, no automatic retry, no completed verdict.")
    assert not fresh.home.exists()
    print("Fresh site, stale setup rejection and cleanup checked. OpenAI calls: 0.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Tests require Python assertions.")
    if sys.argv[1:] in (["manual"], ["faq"], ["faq", "offline-limit"]):
        fixture_process()
    elif not sys.argv[1:]:
        check()
    else:
        raise SystemExit(2)
