import pytest

from core.registry import SkillRegistry
from core.skill import SkillContext, SkillResult, SkillSpec, skill
from core.skill_validation import validate_skill_payload


def test_skill_spec_validation():
    with pytest.raises(ValueError):
        SkillSpec(name="", version="1", description="x")
    with pytest.raises(ValueError):
        SkillSpec(name="has space", version="1", description="x")
    with pytest.raises(ValueError):
        SkillSpec(name="ok", version="", description="x")
    with pytest.raises(ValueError):
        SkillSpec(name="ok", version="1", description="x", risk_level="unknown")


def test_decorator_registers_and_runs():
    @skill("echo", "1.0.0", "echo payload", capabilities=("test",))
    def echo(payload: dict, context: SkillContext) -> SkillResult:
        return SkillResult(outputs={"value": payload["value"]})

    registry = SkillRegistry()
    spec = registry.register_function(echo)

    assert spec.name == "echo"
    assert registry.names() == ["echo"]
    assert "echo" in registry

    result = registry.run("echo", {"value": 42})

    assert result.status == "ok"
    assert result.outputs == {"value": 42}
    assert result.duration_ms >= 0
    assert result.trace_id
    assert result.errors == []


def test_duplicate_registration_fails():
    registry = SkillRegistry()
    spec = SkillSpec(name="dup", version="1", description="x")
    registry.register(spec, lambda payload, context: SkillResult())

    with pytest.raises(ValueError, match="重複"):
        registry.register(spec, lambda payload, context: SkillResult())


def test_exception_is_structured():
    @skill("boom", "1", "raise")
    def boom(payload: dict, context: SkillContext) -> SkillResult:
        raise RuntimeError("失敗しました")

    registry = SkillRegistry()
    registry.register_function(boom)

    result = registry.run("boom")

    assert result.status == "error"
    assert result.errors == ["RuntimeError: 失敗しました"]
    assert result.trace_id


def test_missing_skill_is_structured():
    registry = SkillRegistry()
    context = SkillContext(trace_id="trace-1")

    result = registry.run("missing", context=context)

    assert result.status == "error"
    assert "見つかりません" in result.errors[0]
    assert result.trace_id == "trace-1"


def test_non_dict_payload_is_rejected():
    @skill("noop", "1", "noop")
    def noop(payload: dict, context: SkillContext) -> SkillResult:
        return SkillResult()

    registry = SkillRegistry()
    registry.register_function(noop)

    result = registry.run("noop", payload=["not", "a", "dict"])  # type: ignore[arg-type]

    assert result.status == "error"
    assert "dict" in result.errors[0]


def test_skill_must_return_skill_result():
    @skill("bad", "1", "bad return")
    def bad(payload: dict, context: SkillContext):
        return "not a result"

    registry = SkillRegistry()
    registry.register_function(bad)

    result = registry.run("bad")

    assert result.status == "error"
    assert "SkillResult" in result.errors[0]


def test_specs_are_sorted():
    registry = SkillRegistry()
    registry.register(SkillSpec(name="b", version="1", description="b"), lambda p, c: SkillResult())
    registry.register(SkillSpec(name="a", version="1", description="a"), lambda p, c: SkillResult())

    assert [spec.name for spec in registry.specs()] == ["a", "b"]


def test_register_function_requires_decorator():
    registry = SkillRegistry()

    with pytest.raises(ValueError, match="デコレータ"):
        registry.register_function(lambda payload, context: SkillResult())


def test_builtin_registry_loads_without_skills():
    from skills.registry import build_registry

    registry = build_registry()

    assert isinstance(registry, SkillRegistry)


def test_payload_validation_checks_action_and_scalars():
    spec = SkillSpec(
        name="validate",
        version="1",
        description="validate",
        input_schema={"action": "log/status", "minutes": "int"},
    )

    assert validate_skill_payload(spec, {"action": "log", "minutes": 45}) == []
    assert "action" in validate_skill_payload(spec, {"action": "delete"})[0]
    assert "minutes" in validate_skill_payload(spec, {"action": "log", "minutes": -1})[0]
    assert "入れ子" in validate_skill_payload(spec, {"action": "log", "notes": {"x": 1}})[0]
    assert "文字" in validate_skill_payload(spec, {"action": "log", "notes": "x" * 2001})[0]
