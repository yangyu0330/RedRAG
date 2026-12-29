"""A lightweight, dependency-flexible Retrieval-Augmented Generation (RAG) chatbot.

Works fully offline out of the box (TF-IDF retrieval + extractive answering),
and automatically upgrades to higher-quality components when optional
packages / API keys are available:

- Embeddings: TF-IDF (default, sklearn) -> sentence-transformers (if installed)
- Answering:  Extractive (default)      -> OpenAI / Anthropic (if API key set)
"""

from .chatbot import RagChatbot

__all__ = ["RagChatbot"]
__version__ = "0.1.0"
