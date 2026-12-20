"""Validate that SDK search uses the same text candidates as the earlier study."""

from dataclasses import replace
import importlib.util
import json

from redrag.sdk.answer_review import Excerpt, FAQIndex

from .prose_study import CASES, ROOT, inputs


def run():
    cases = json.loads(CASES.read_text("utf8"))
    spec = importlib.util.spec_from_file_location("faq_corpus", ROOT / "plain_text_study.py")
    corpus = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(corpus)
    sources = corpus.corpus(cases)
    prepared = list(inputs())
    passages = (Excerpt(("doc"+str(i), "v1", "part"), "collection", text)
                for i, (_, text) in enumerate(sources, 1))
    base = replace(prepared[0][1].run, subject="reader", conditions="same-snapshot")
    comparisons = 0
    limited = 0
    with FAQIndex(run=base, passages=passages, expected_count=len(sources)) as book:
        for _, answer, original, _ in prepared:
            replay = replace(answer, run=replace(base, request=answer.run.request), stages=None)
            actual = book.search(replay)
            if [x.text for x in original.passages] != [x.text for x in actual.passages]:
                raise ValueError("candidate_sequence_mismatch")
            if actual != book.search(replace(replay, final="다른 답변입니다.")):
                raise ValueError("answer_conditioned_search")
            comparisons += len(actual.passages)
            limited += int(actual.more)
    return dict(documents=len(sources), questions=len(prepared), compared_passages=comparisons,
                more_than_five_hits=limited)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
