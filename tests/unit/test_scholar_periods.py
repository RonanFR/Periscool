from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from periscool.db.models.activities import (
    Activity,
    ActivityAvailability,
    ScholarPeriod,
    ScholarPeriodDate,
)
from periscool.db.models.student_answers import (
    ScholarPeriodMaxActivities,
    WeekdayAvailability,
)
from periscool.db.models.students import Student


def test_contiguous_periods_are_checked_per_year(session, school_years):
    assert ScholarPeriod.ids_are_contiguous(session)
    session.add_all(
        [
            ScholarPeriod(year_id=2025, id=1),
            ScholarPeriod(year_id=2025, id=2),
            ScholarPeriod(year_id=2026, id=1),
        ]
    )
    session.flush()
    assert ScholarPeriod.ids_are_contiguous(session)
    session.add(ScholarPeriod(year_id=2026, id=3))
    session.flush()
    assert not ScholarPeriod.ids_are_contiguous(session)


def test_dates_are_ordered_only_within_the_same_year(session, school_years):
    session.add_all(
        [
            ScholarPeriod(year_id=year, id=period)
            for year in (2025, 2026)
            for period in (1, 2)
        ]
    )
    session.flush()
    session.add_all(
        [
            ScholarPeriodDate(
                year_id=2025,
                period_id=1,
                start_date=date(2025, 9, 1),
                end_date=date(2025, 10, 1),
            ),
            ScholarPeriodDate(
                year_id=2025,
                period_id=2,
                start_date=date(2025, 10, 1),
                end_date=date(2025, 11, 1),
            ),
            ScholarPeriodDate(
                year_id=2026,
                period_id=1,
                start_date=date(2026, 9, 1),
                end_date=date(2026, 10, 1),
            ),
            ScholarPeriodDate(
                year_id=2026,
                period_id=2,
                start_date=date(2026, 10, 1),
                end_date=date(2026, 11, 1),
            ),
        ]
    )
    session.flush()
    assert ScholarPeriodDate.dates_are_ordered(session)
    period = session.get(ScholarPeriodDate, (2026, 2))
    assert period is not None
    period.start_date = date(2026, 9, 30)
    session.flush()
    assert not ScholarPeriodDate.dates_are_ordered(session)


@pytest.mark.parametrize(
    "model",
    [
        ScholarPeriodDate,
        ActivityAvailability,
        ScholarPeriodMaxActivities,
        WeekdayAvailability,
    ],
)
def test_period_references_use_both_key_columns(session, school_years, model):
    student_id = uuid4()
    activity_id = uuid4()
    next_activity_id = uuid4()
    session.add_all(
        [
            ScholarPeriod(year_id=2025, id=1),
            ScholarPeriod(year_id=2026, id=1),
            ScholarPeriod(year_id=2025, id=2),
            Student(id=student_id, first_name="A", last_name="B"),
            Activity(id=activity_id, year_id=2025, name="A", duration=60),
            Activity(id=next_activity_id, year_id=2026, name="A", duration=60),
        ]
    )
    session.flush()
    for year in (2025, 2026):
        session.add_all(
            [
                ActivityAvailability(
                    activity_id=activity_id if year == 2025 else next_activity_id,
                    year_id=year,
                    period_id=1,
                    weekday=0,
                ),
                ScholarPeriodMaxActivities(
                    student_id=student_id, year_id=year, scholar_period_id=1
                ),
                WeekdayAvailability(
                    student_id=student_id,
                    year_id=year,
                    scholar_period_id=1,
                    weekday=0,
                    available=True,
                ),
            ]
        )
    session.flush()

    invalid_rows = {
        ScholarPeriodDate: ScholarPeriodDate(
            year_id=2026,
            period_id=2,
            start_date=date(2026, 9, 1),
            end_date=date(2026, 10, 1),
        ),
        ActivityAvailability: ActivityAvailability(
            activity_id=next_activity_id, year_id=2026, period_id=2, weekday=0
        ),
        ScholarPeriodMaxActivities: ScholarPeriodMaxActivities(
            student_id=student_id, year_id=2026, scholar_period_id=2
        ),
        WeekdayAvailability: WeekdayAvailability(
            student_id=student_id,
            year_id=2026,
            scholar_period_id=2,
            weekday=0,
            available=True,
        ),
    }
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(invalid_rows[model])
        session.flush()
