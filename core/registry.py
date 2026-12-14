"""Skill Registry。

登録済み Skill の一覧・取得・実行を担当する。実行時の例外は SkillResult に変換し、
Agent 側に漏らさない。任意のシェルコマンド実行は行わない。
"""

from __future__ import annotations

import time
from collections.abc import Iterable

from core.skill import SkillContext, SkillFn, SkillResult, SkillSpec


class SkillRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, tuple[SkillSpec, SkillFn]] = {}

    def register(self, spec: SkillSpec, fn: SkillFn) -> None:
        if not callable(fn):
            raise ValueError(f"Skill 関数が callable ではありません: {spec.name}")
        if spec.name in self._entries:
            raise ValueError(f"Skill が重複登録されています: {spec.name}")
        self._entries[spec.name] = (spec, fn)

    def register_function(self, fn: SkillFn) -> SkillSpec:
        spec = getattr(fn, "skill_spec", None)
        if not isinstance(spec, SkillSpec):
            raise ValueError("@skill デコレータが付いていない関数です")
        self.register(spec, fn)
        return spec

    def register_all(self, functions: Iterable[SkillFn]) -> None:
        for fn in functions:
            self.register_function(fn)

    def get(self, name: str) -> tuple[SkillSpec, SkillFn] | None:
        return self._entries.get(name)

    def names(self) -> list[str]:
        return sorted(self._entries)

    def specs(self) -> list[SkillSpec]:
        return [spec for _, (spec, _) in sorted(self._entries.items())]

    def __contains__(self, name: str) -> bool:
        return name in self._entries

    def run(self, name: str, payload: dict | None = None, context: SkillContext | None = None) -> SkillResult:
        context = context or SkillContext()
        entry = self._entries.get(name)
        if entry is None:
            return SkillResult(
                status="error",
                errors=[f"Skill が見つかりません: {name}"],
                trace_id=context.trace_id,
            )
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            return SkillResult(
                status="error",
                errors=["payload は dict で指定してください"],
                trace_id=context.trace_id,
            )

        _, fn = entry
        start = time.perf_counter()
        try:
            result = fn(payload, context)
        except Exception as e:
            result = SkillResult(
                status="error",
                errors=[f"{type(e).__name__}: {e}"],
            )

        duration_ms = int((time.perf_counter() - start) * 1000)
        if not isinstance(result, SkillResult):
            return SkillResult(
                status="error",
                errors=[f"Skill は SkillResult を返してください: {name}"],
                duration_ms=duration_ms,
                trace_id=context.trace_id,
            )

        result.duration_ms = duration_ms
        if not result.trace_id:
            result.trace_id = context.trace_id
        return result
