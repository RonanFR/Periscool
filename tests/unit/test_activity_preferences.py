from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from periscool.db.models.activities import Activity
from periscool.db.models.student_answers import ActivityPreference
from periscool.db.models.students import Student


def test_rankings_are_independent_per_student_and_year(session, school_years):
    student_id = uuid4()
    activity_ids = [uuid4() for _ in range(6)]
    session.add(Student(id=student_id, first_name="A", last_name="B"))
    session.add_all(
        [
            Activity(
                id=activity_id,
                year_id=2025 if index < 3 else 2026,
                name=f"Activity {index}",
                duration=60,
            )
            for index, activity_id in enumerate(activity_ids)
        ]
    )
    session.flush()
    session.add_all(
        [
            ActivityPreference(
                student_id=student_id, year_id=2025, activity_id=activity_ids[0], rank=1
            ),
            ActivityPreference(
                student_id=student_id, year_id=2025, activity_id=activity_ids[1], rank=2
            ),
            ActivityPreference(
                student_id=student_id, year_id=2026, activity_id=activity_ids[4], rank=1
            ),
            ActivityPreference(
                student_id=student_id, year_id=2026, activity_id=activity_ids[3], rank=2
            ),
        ]
    )
    session.flush()
    assert ActivityPreference.ranks_are_contiguous(session)

    session.add(
        ActivityPreference(
            student_id=student_id, year_id=2026, activity_id=activity_ids[5], rank=4
        )
    )
    session.flush()
    assert not ActivityPreference.ranks_are_contiguous(session)


@pytest.mark.parametrize("violation", ["rank", "activity", "year"])
def test_preference_constraints_are_year_scoped(session, school_years, violation):
    student_id = uuid4()
    activity_ids = [uuid4(), uuid4()]
    session.add(Student(id=student_id, first_name="A", last_name="B"))
    session.add_all(
        [
            Activity(
                id=activity_id, year_id=2025, name=f"Activity {index}", duration=60
            )
            for index, activity_id in enumerate(activity_ids)
        ]
    )
    session.flush()
    session.add(
        ActivityPreference(
            student_id=student_id, year_id=2025, activity_id=activity_ids[0], rank=1
        )
    )
    session.flush()

    invalid = {
        "rank": (2025, activity_ids[1], 1),
        "activity": (2025, activity_ids[0], 2),
        "year": (2027, activity_ids[1], 1),
    }
    year_id, activity_id, rank = invalid[violation]
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(
            ActivityPreference(
                student_id=student_id,
                year_id=year_id,
                activity_id=activity_id,
                rank=rank,
            )
        )
        session.flush()
