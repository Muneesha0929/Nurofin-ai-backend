"""Pure rules: worked time, and the department-code rule matching the app's."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from app.engine import timecalc
from app.services.cos_codes import dept_short_code
from tests.engine.conftest import ist

DAY = date(2026, 12, 9)
NOW = ist(2026, 12, 9, 18, 0)


def test_two_tasks_at_once_count_once():
    s = [(ist(2026, 12, 9, 9), ist(2026, 12, 9, 10)), (ist(2026, 12, 9, 9, 30), ist(2026, 12, 9, 10, 30))]
    assert timecalc.worked_minutes_on(DAY, s, NOW) == 90


def test_gaps_are_not_counted():
    s = [(ist(2026, 12, 9, 9), ist(2026, 12, 9, 10)), (ist(2026, 12, 9, 11), ist(2026, 12, 9, 11, 15))]
    assert timecalc.worked_minutes_on(DAY, s, NOW) == 75


def test_overnight_session_is_split_by_indian_day():
    s = [(ist(2026, 12, 8, 23), ist(2026, 12, 9, 1))]
    assert timecalc.worked_minutes_on(DAY, s, NOW) == 60
    assert timecalc.worked_minutes_on(DAY - timedelta(days=1), s, NOW) == 60


def test_open_session_counts_up_to_now_only():
    s = [(ist(2026, 12, 9, 17), None)]
    assert timecalc.worked_minutes_on(DAY, s, NOW) == 60
    assert timecalc.taken_minutes(s, NOW) == 60


def test_taken_is_a_plain_sum():
    s = [(ist(2026, 12, 9, 9), ist(2026, 12, 9, 10)), (ist(2026, 12, 9, 9), ist(2026, 12, 9, 10))]
    assert timecalc.taken_minutes(s, NOW) == 120


NAMES = ["Product", "Business Development", "business development team", "Marketing", "Compliance, Legal", "IT",
         "Operations", "Finance & Accounts", "Customer Success", "Human Resources (HR)", "Data and Analytics",
         "Ops", "Engineering", "Sales", "QA", "Executive Board", "the of and", "R&D", "Interns & Trainees",
         "Beltrack Demo", "Technology", "A", "Growth-Hacking Squad Alpha Beta"]


@pytest.mark.parametrize("explicit", [None, "  #prd ", "x-y_z"])
async def test_task_prefix_matches_the_app(db_engine, explicit):
    async with db_engine.connect() as conn:  # scratch departments, rolled back at the end
        for name in NAMES:
            did = (await conn.execute(sa.text(
                "INSERT INTO cos_department (name, short_code, created_at, updated_at, is_deleted) "
                "VALUES (:n, :c, now(), now(), false) RETURNING id"), {"n": name, "c": explicit})).scalar()
            sql_code = (await conn.execute(sa.text("SELECT cos_code_prefix(:d)"), {"d": did})).scalar()
            py_code = dept_short_code(SimpleNamespace(id=did, name=name, short_code=explicit))
            assert sql_code == py_code, name
        await conn.rollback()


def test_by_day_matches_one_day_at_a_time():
    s = [(ist(2026, 12, 7, 22), ist(2026, 12, 8, 2)), (ist(2026, 12, 8, 1), ist(2026, 12, 8, 3)),
         (ist(2026, 12, 9, 9), None), (ist(2026, 12, 9, 9, 30), ist(2026, 12, 9, 10))]
    days = [date(2026, 12, 6) + timedelta(days=i) for i in range(5)]
    fast = timecalc.worked_by_day(s, days, NOW)
    assert fast == {d: timecalc.worked_minutes_on(d, s, NOW) for d in days}
    assert fast[date(2026, 12, 8)] == 180 and fast[date(2026, 12, 9)] == 540
