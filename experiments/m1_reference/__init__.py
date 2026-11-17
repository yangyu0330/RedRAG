"""Synthetic reference RAG and independent observer; not the RedRAG product."""

import os

# The reference fixture must never send its synthetic prompts to a hosted tracer.
# These settings affect only this process, not the user's persistent environment.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
