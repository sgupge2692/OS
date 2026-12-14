import pytest

from core.study_plan import PlanError, build_plan, normalize_rest_weekdays, today_entry


def test_plan_normal_with_review():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=20,
        exam_on="2026-12-21",
        from_date="2026-12-14",
        daily_minutes=60,
    )

    assert plan.total_pages == 20
    assert plan.scheduled_pages == 20
    assert plan.shortfall_pages == 0
    assert plan.study_days == 6
    assert plan.review_days == 1
    study = [day for day in plan.days if day.kind == "study"]
    review = [day for day in plan.days if day.kind == "review"]
    assert [day.pages for day in study] == [4, 4, 3, 3, 3, 3]
    assert study[0].start_page == 1
    assert study[-1].end_page == 20
    assert review[0].date == "2026-12-17"
    assert review[0].review_of == ("2026-12-14", "2026-12-15", "2026-12-16")
    assert sum(day.pages for day in study) == 20


def test_plan_exam_is_too_close():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=100,
        exam_on="2026-12-16",
        from_date="2026-12-14",
        daily_minutes=60,
    )

    assert plan.review_days == 0
    assert plan.study_days == 2
    assert plan.scheduled_pages == 40
    assert plan.shortfall_pages == 60


def test_plan_respects_rest_weekdays():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=10,
        exam_on="2026-12-21",
        from_date="2026-12-18",
        daily_minutes=60,
        rest_weekdays="6,7",
    )

    assert plan.rest_weekdays == (6, 7)
    assert [day.date for day in plan.days] == ["2026-12-18"]
    assert plan.scheduled_pages == 10


def test_plan_uses_current_page_and_review_toggle():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=20,
        exam_on="2026-12-21",
        from_date="2026-12-14",
        current_page=10,
        include_review=False,
    )

    assert plan.remaining_pages == 10
    assert plan.review_days == 0
    assert plan.days[0].start_page == 11
    assert sum(day.pages for day in plan.days) == 10


def test_plan_reviews_every_fourth_available_day():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=100,
        exam_on="2026-12-20",
        from_date="2026-12-01",
        daily_minutes=600,
    )

    review_dates = [day.date for day in plan.days if day.kind == "review"]
    assert review_dates == [
        "2026-12-04",
        "2026-12-08",
        "2026-12-12",
        "2026-12-16",
    ]
    assert plan.review_days == 4
    assert plan.scheduled_pages == 100


def test_plan_without_available_days():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=50,
        exam_on="2026-12-14",
        from_date="2026-12-14",
    )

    assert plan.days == []
    assert plan.shortfall_pages == 50


def test_plan_completed_when_current_page_is_end():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=20,
        exam_on="2026-12-21",
        from_date="2026-12-14",
        current_page=20,
    )

    assert plan.remaining_pages == 0
    assert plan.days == []
    assert plan.shortfall_pages == 0


def test_rest_weekday_validation():
    with pytest.raises(PlanError, match="1-7"):
        normalize_rest_weekdays("8")
    with pytest.raises(PlanError, match="daily_minutes"):
        build_plan(
            course="os",
            start_page=1,
            end_page=10,
            exam_on="2026-12-20",
            from_date="2026-12-14",
            daily_minutes=0,
        )
    with pytest.raises(PlanError, match="difficulty"):
        build_plan(
            course="os",
            start_page=1,
            end_page=10,
            exam_on="2026-12-20",
            from_date="2026-12-14",
            difficulty="extreme",
        )


def test_today_entry():
    plan = build_plan(
        course="os",
        start_page=1,
        end_page=10,
        exam_on="2026-12-21",
        from_date="2026-12-14",
    )

    assert today_entry(plan, "2026-12-14").date == "2026-12-14"
    assert today_entry(plan, "2026-12-21") is None
