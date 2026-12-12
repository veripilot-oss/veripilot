"""Keep LLM tests offline: clear env and point the cache at a temp dir."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_llm(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for var in ("VERIPILOT_LLM_API_KEY", "VERIPILOT_LLM_BASE_URL",
                "VERIPILOT_LLM_MODEL", "VERIPILOT_LLM_NO_CACHE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("VERIPILOT_LLM_CACHE_DIR", str(tmp_path / "cache"))
