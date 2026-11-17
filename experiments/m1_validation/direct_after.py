"""Synthetic application fix: use only the already authorized documents."""


def build_model_documents(authorized, candidates):
    result = list(authorized)
    return result
