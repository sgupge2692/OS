"""Skill の共通契約。

各 Skill は次のどちらかで登録できる:
    - `@skill(...)` を付けた `run(payload, context) -> SkillResult` 関数
    - `SkillSpec` と関数を `SkillRegistry.register()` に渡す

Skill は外部 LLM に依存しない限り、単体テスト可能にする。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.config import Settings

VALID_RISK_LEVELS = ("low", "medium", "high")
VALID_RESULT_STATUSES = ("ok", "skipped", "needs_review", "error")


@dataclass(frozen=True)
class SkillSpec:
    name: str
    version: str
    description: str
    capabilities: tuple[str, ...] = ()
    risk_level: str = "low"
    input_schema: dict[str, str] = field(default_factory=dict)
    output_schema: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name or any(ch.isspace() for ch in self.name):
            raise ValueError(f"Skill 名は空白なしで指定してください: {self.name!r}")
        if not self.version:
            raise ValueError("Skill の version は必須です")
        if self.risk_level not in VALID_RISK_LEVELS:
            raise ValueError(f"不正な risk_level です: {self.risk_level}")
        if not isinstance(self.capabilities, tuple):
            raise ValueError("capabilities は tuple で指定してください")

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "capabilities": list(self.capabilities),
            "risk_level": self.risk_level,
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
        }


@dataclass(frozen=True)
class SkillContext:
    settings: Settings | None = None
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass
class SkillResult:
    status: str = "ok"
    outputs: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    duration_ms: int = 0
    trace_id: str = ""

    def __post_init__(self) -> None:
        if self.status not in VALID_RESULT_STATUSES:
            raise ValueError(f"不正な status です: {self.status}")

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "outputs": self.outputs,
            "warnings": list(self.warnings),
            "errors": list(self.errors),
            "duration_ms": self.duration_ms,
            "trace_id": self.trace_id,
        }


SkillFn = Callable[[dict, SkillContext], SkillResult]


def skill(
    name: str,
    version: str,
    description: str,
    *,
    capabilities: tuple[str, ...] = (),
    risk_level: str = "low",
    input_schema: dict[str, str] | None = None,
    output_schema: dict[str, str] | None = None,
) -> Callable[[SkillFn], SkillFn]:
    """関数に SkillSpec を付与するデコレータ。"""

    def decorator(fn: SkillFn) -> SkillFn:
        fn.skill_spec = SkillSpec(  # type: ignore[attr-defined]
            name=name,
            version=version,
            description=description,
            capabilities=capabilities,
            risk_level=risk_level,
            input_schema=input_schema or {},
            output_schema=output_schema or {},
        )
        return fn

    return decorator

