"""組み込み Skill の登録。

Skill モジュールは `SKILL_SPEC` と `run(payload, context) -> SkillResult` を公開する。
未導入のモジュールはスキップし、将来の Skill 追加時にこのファイルを変更しなくて済むようにする。
"""

from __future__ import annotations

import importlib
import logging

from core.registry import SkillRegistry
from core.skill import SkillSpec

logger = logging.getLogger(__name__)

BUILTIN_SKILL_MODULES = (
    "skills.university.summarize",
    "skills.university.note_generator",
    "skills.university.study",
    "skills.university.study_planner",
    "skills.university.anki_generator",
    "skills.university.study_analytics",
    "skills.university.exam_generator",
    "skills.university.planning",
    "skills.health.fitness",
    "skills.career.application_tracker",
    "skills.career.interview_manager",
    "skills.career.career_analytics",
    "skills.knowledge.knowledge_base",
    "skills.personal.daily",
    "skills.personal.notifications",
    "skills.personal.improvement",
)


def build_registry() -> SkillRegistry:
    registry = SkillRegistry()
    for module_name in BUILTIN_SKILL_MODULES:
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as e:
            if module_name == e.name or module_name.startswith(f"{e.name}."):
                continue
            logger.exception("Skill モジュールの読み込みに失敗しました: %s", module_name)
            raise

        spec = getattr(module, "SKILL_SPEC", None)
        run = getattr(module, "run", None)
        if not isinstance(spec, SkillSpec) or not callable(run):
            continue
        registry.register(spec, run)
    return registry
