"""Skill payload の安全な構造検証。

Skill の input_schema は現状、項目名と説明を持つ軽量な辞書であるため、
ここでは action の許可値・基本的な型・長さ・入れ子構造を検証する。
業務上の必須項目や値の意味は各 Skill 側で引き続き検証する。
"""

from __future__ import annotations

import re
from numbers import Real

from core.skill import SkillSpec

MAX_STRING_LENGTH = 2000
MAX_KEY_LENGTH = 64
MAX_LIST_ITEMS = 100
INTEGER_FIELDS = {
    "minutes",
    "days",
    "reps",
    "estimated_minutes",
    "start_page",
    "end_page",
    "limit",
    "default_minutes",
    "available_minutes",
    "max_per_day",
    "max_total",
    "week",
    "set_index",
}
NUMBER_FIELDS = {
    "weight_kg",
    "rpe",
    "fatigue",
    "sleep_hours",
    "body_fat_pct",
    "volume_kg",
}
ACTION_PATTERN = re.compile(r"[a-z][a-z0-9_]*")


def allowed_actions(spec: SkillSpec) -> set[str]:
    raw = spec.input_schema.get("action")
    if not raw:
        return set()
    return set(ACTION_PATTERN.findall(raw))


def _validate_scalar(key: str, value) -> list[str]:
    errors: list[str] = []
    if isinstance(value, bool):
        if key in INTEGER_FIELDS or key in NUMBER_FIELDS:
            errors.append(f"{key} は数値で指定してください")
        return errors
    if key in INTEGER_FIELDS:
        if not isinstance(value, int):
            errors.append(f"{key} は整数で指定してください")
        elif value < 0:
            errors.append(f"{key} は 0 以上で指定してください")
        return errors
    if key in NUMBER_FIELDS:
        if not isinstance(value, Real):
            errors.append(f"{key} は数値で指定してください")
        elif value < 0:
            errors.append(f"{key} は 0 以上で指定してください")
        return errors
    if isinstance(value, str):
        if len(value) > MAX_STRING_LENGTH:
            errors.append(f"{key} は {MAX_STRING_LENGTH} 文字以内で指定してください")
        return errors
    if isinstance(value, list):
        if len(value) > MAX_LIST_ITEMS:
            errors.append(f"{key} は {MAX_LIST_ITEMS} 件以内で指定してください")
        for item in value:
            if isinstance(item, (dict, list, tuple, set)):
                errors.append(f"{key} に入れ子の構造は指定できません")
                break
            if isinstance(item, str) and len(item) > MAX_STRING_LENGTH:
                errors.append(f"{key} の要素が長すぎます")
                break
        return errors
    if isinstance(value, (dict, tuple, set)):
        errors.append(f"{key} に入れ子の構造は指定できません")
    return errors


def validate_skill_payload(spec: SkillSpec, payload: dict) -> list[str]:
    if not isinstance(payload, dict):
        return ["payload は dict で指定してください"]

    errors: list[str] = []
    actions = allowed_actions(spec)
    for key, value in payload.items():
        if not isinstance(key, str) or not key:
            errors.append("payload のキーは空でない文字列で指定してください")
            continue
        if len(key) > MAX_KEY_LENGTH:
            errors.append(f"payload のキーが長すぎます: {key[:MAX_KEY_LENGTH]}")
            continue
        if key == "action":
            if not isinstance(value, str):
                errors.append("action は文字列で指定してください")
            elif actions and value not in actions:
                errors.append(f"action が許可されていません: {value}")
            continue
        errors.extend(_validate_scalar(key, value))
    return errors
