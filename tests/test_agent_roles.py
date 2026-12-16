from __future__ import annotations

import pytest

from core.agent_roles import (
    OPINION_FIELDS,
    ROLE_KEYS,
    ROLES,
    SAFETY_INVARIANTS,
    RoleError,
    get_role,
    role_catalog,
    validate_opinion,
    validate_registry,
)
from skills.registry import build_registry


def opinion(role_key: str = "software_engineer") -> dict:
    return {
        "role": role_key,
        "opinion": "実装可能",
        "concerns": ["回帰リスク"],
        "alternatives": ["小さな PR に分割"],
        "rationale": "既存テストで検証できる",
        "confidence": 0.8,
        "risk": "low",
        "requires_user_approval": False,
    }


def test_eight_roles_are_registered():
    assert set(ROLES) == set(ROLE_KEYS)
    assert len(ROLES) == 8


def test_catalog_contains_required_fields():
    catalog = role_catalog()
    assert len(catalog) == 8
    for role in catalog:
        assert role["name"]
        assert role["responsibilities"]
        assert role["criteria"]
        assert role["skills"] is not None
        assert role["permissions"]
        assert role["output_schema"] == list(OPINION_FIELDS)
        assert role["review_focus"]
        assert role["can_override_safety"] is False


def test_registry_skills_exist():
    validate_registry(skill_names=set(build_registry().names()))


def test_registry_rejects_unknown_skill():
    with pytest.raises(RoleError):
        validate_registry(skill_names={"daily.summary"})


def test_no_role_can_override_safety():
    assert all(role.can_override_safety is False for role in ROLES.values())
    assert SAFETY_INVARIANTS


def test_get_role_rejects_unknown():
    with pytest.raises(RoleError):
        get_role("unknown")


def test_validate_opinion_accepts_valid_payload():
    for role_key in ROLE_KEYS:
        assert validate_opinion(role_key, opinion(role_key))["role"] == role_key


def test_validate_opinion_rejects_missing_field():
    payload = opinion()
    payload.pop("rationale")
    with pytest.raises(RoleError):
        validate_opinion("software_engineer", payload)


def test_validate_opinion_rejects_wrong_type():
    payload = opinion()
    payload["concerns"] = "not-a-list"
    with pytest.raises(RoleError):
        validate_opinion("software_engineer", payload)


def test_validate_opinion_rejects_confidence_out_of_range():
    payload = opinion()
    payload["confidence"] = 1.5
    with pytest.raises(RoleError):
        validate_opinion("software_engineer", payload)


def test_validate_opinion_rejects_unknown_risk():
    payload = opinion()
    payload["risk"] = "critical"
    with pytest.raises(RoleError):
        validate_opinion("software_engineer", payload)


def test_validate_opinion_rejects_role_mismatch():
    with pytest.raises(RoleError):
        validate_opinion("qa_engineer", opinion("software_engineer"))


def test_validate_opinion_rejects_unknown_field():
    payload = opinion()
    payload["extra"] = "x"
    with pytest.raises(RoleError):
        validate_opinion("software_engineer", payload)
