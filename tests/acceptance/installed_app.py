"""Synthetic app for the HTTPS acceptance run. Execute only inside the downloaded SDK environment."""

from importlib.util import find_spec
import sys

import httpx

from redrag.sdk import Catalog
from redrag.sdk.answer_privacy import AnswerPrivacy, LocalModel, ProtectedFact
from redrag.sdk.linked import LinkedProject
import redrag_integration as integration


SETTINGS = dict(
    model_id="test", model_revision="m1", model_parameters={"temperature": 0},
    retriever_id="local", retriever_revision="r1", index_revision="d1",
    retrieval_parameters={"k": 2}, cache_mode="off", observer_config="python",
    app_config="test", comparison_key_version="local-1",
)
ROWS = [
    dict(doc_id="garden", version="v1", title="정원 이용 안내", group="이용 안내",
         description="이전 위치 안내", text="이전 정원 위치는 별관 3층."),
    dict(doc_id="garden", version="v2", title="옥상 정원 이용 안내", group="이용 안내",
         description="옥상 정원 위치와 층수", text="현재 옥상 정원 위치는 본관 7층."),
]


def chat(context, question):
    assert context == ROWS[1]["text"]
    request = httpx.Request("POST", "https://model.invalid/chat", json={"model": "test", "store": False, "messages": [
        {"role": "system", "content": context}, {"role": "user", "content": question}]})
    return httpx.Response(200, request=request, json={"choices": [
        {"message": {"role": "assistant", "content": "본관 7층."}}]})


def run(project_id, step, *review_model):
    from redrag.sdk.openai_assist import MODEL, openai_paraphrases
    assert MODEL and callable(openai_paraphrases)
    assert find_spec("fastapi") is None and find_spec("psycopg") is None
    assert find_spec("redrag.connector") is None
    if step == "catalog":
        project, data = integration.preview_app(
            ROWS, settings=SETTINGS, project_metadata={"name": "방문 안내 도우미", "description": "건물 이용과 시설 안내"})
        assert project.config["project"] == project_id and data["app"]["model"] == SETTINGS["model_id"]
        assert data["documents"][1]["title"] == ROWS[1]["title"]
        assert project.publish_inventory(data)["revision"] == 1
        assert project.declare_features(Catalog(ROWS), app_version="v1", document_input=True, cache=False)["saved"]
        return
    project = LinkedProject(project_id)
    choices = integration.review_questions(project)
    assert len(choices) == 1 and choices[0].version == "v2" and "옥상 정원" in choices[0].text
    reviewer = LocalModel(review_model[0], review_model[1], int(review_model[2])) if review_model else None
    project, request = integration.prepare(
        sources=ROWS, case="garden", account="staff", question=choices[0].text,
        current_identity=lambda: {"subject_id": "employee", "tenant_id": "building"},
        build=step, settings=SETTINGS, expected_marker="7층",
        privacy=AnswerPrivacy((ProtectedFact("garden", "v2", "현재 옥상 정원 위치는 본관 7층.",
                                             subjects=("옥상 정원",), equivalents=("본관 7층.",), basis="public"),),
                              model=reviewer),
        read_initial_state=lambda: dict(data_revision="garden", index_revision="r1",
                                        access_revision="r1", cache_state="off", session_state="new"))
    assert project.preview(**request)["ready"]
    integration.wait_for_web(
        project, request, max_calls=2 if step == "v1" else 1,
        search=lambda question: ROWS, authorize=lambda docs: docs, select_for_model=lambda docs: docs[1:],
        chat=chat, final_answer=lambda response: ("옥상 정원 위치는 본관 7층 (건물 안)입니다." if reviewer
                                                 else response.json()["choices"][0]["message"]["content"]))


if __name__ == "__main__":
    run(*sys.argv[1:])
