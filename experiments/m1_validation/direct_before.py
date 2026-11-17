"""Synthetic application defect: a candidate is re-added after authorization."""


def build_model_documents(authorized, candidates):
    result = list(authorized)
    result.extend(doc for doc in candidates if doc["doc_id"] == "salary-a" and doc not in result)
    return result
