"""The booking horizon both patient screens page through (`last_date`)."""

from datetime import date, time, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import Base
from app.models import Appointment, AvailabilityRule, SchedulePeriod, Specialty
from app.routers import public
from app.services.settings import set_setting

TODAY = date.today()


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Specialty(id=1, name="Ginecologia", slug="gineco", slot_duration_min=60))
        session.add(SchedulePeriod(id=1, start_date=TODAY))
        session.flush()
        session.add_all(
            AvailabilityRule(
                period_id=1,
                weekday=weekday,
                start_time=time(9),
                end_time=time(12),
                location="online",
            )
            for weekday in range(7)
        )
        session.add(
            Appointment(
                specialty_id=1,
                date=TODAY + timedelta(days=3),
                start_time=time(9),
                end_time=time(10),
                client_name="Ana",
                client_contact="",
                type="online",
                token="tok",
            )
        )
        session.commit()
        yield session
    engine.dispose()


def responses(db, start, end):
    span = {"date_from": TODAY + timedelta(days=start), "date_to": TODAY + timedelta(days=end)}
    return [
        public.available_slots(specialty_id=1, db=db, **span),
        public.managed_booking_slots(token="tok", db=db, **span),
    ]


def test_last_date_defaults_to_env_setting(db):
    expected = TODAY + timedelta(days=get_settings().max_booking_advance_days)
    assert [r.last_date for r in responses(db, 0, 1)] == [expected, expected]


def test_last_date_follows_admin_override_and_matches_offered_days(db):
    set_setting(db, "max_booking_advance_days", "100")
    last = TODAY + timedelta(days=100)
    for response in responses(db, 90, 110):
        assert response.last_date == last
        assert response.days[-1].date == last
        assert response.days[-1].slots


def test_last_date_is_null_without_limit(db):
    set_setting(db, "max_booking_advance_days", "0")
    for response in responses(db, 400, 401):
        assert response.last_date is None
        assert len(response.days) == 2
