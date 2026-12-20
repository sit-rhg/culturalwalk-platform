"""规划模块 LLM 适配层向后兼容转发。

公共实现已抽取至 `app.adapters.llm`，本文件仅保留原样 re-export，
确保既有 `planner` 及相关测试代码零修改即可继续工作。
"""

from __future__ import annotations

from app.adapters.llm import (
    ERROR_PREVIEW_CHARS,
    FIXED_PLAN_JSON,
    LLM_TIMEOUT_SECONDS,
    FakeLLM,
    LLMClient,
    LLMResult,
    OpenAICompatibleLLM,
    _chat_completions_url,
    _elapsed_ms,
    build_llm,
)

__all__ = [
    "ERROR_PREVIEW_CHARS",
    "FIXED_PLAN_JSON",
    "LLM_TIMEOUT_SECONDS",
    "FakeLLM",
    "LLMClient",
    "LLMResult",
    "OpenAICompatibleLLM",
    "_chat_completions_url",
    "_elapsed_ms",
    "build_llm",
]
