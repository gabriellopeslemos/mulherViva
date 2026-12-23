"""Appointment lifecycle, exercised through `services/appointments.py` against an
in-memory SQLite. Side effects are recorded instead of started, and recording
one fails the test if the change was not committed yet."""

from datetime import date, datetime, time, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.database import Base
from app.models import (
    Appointment,
    AvailabilityRule,
    SchedulePeriod,
    Specialty,
    WaitlistEntry,
)
from app.routers import admin, public
from app.schemas import (
    AppointmentIn,
    AppointmentUpdate,
    BookingIn,
    RecoverBookingIn,
    RescheduleIn,
)
from app.services import appointments as lifecycle
from app.services import google_calendar, notifications, waitlist

DAY = date.today() + timedelta(days=5)
OTHER_DAY = DAY + timedelta(days=1)
TOMORROW = date.today() + timedelta(days=1)
REMINDED = datetime(2026, 1, 1, 8, 0)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    # same options as app.database.SessionLocal
    with Session(engine, autoflush=False, expire_on_commit=False) as session:
        session.add_all(
            [
                Specialty(id=1, name="Ginecologia", slug="gineco", slot_duration_min=60),
                Specialty(id=2, name="Inativa", slug="inativa", active=False),
                SchedulePeriod(id=1),
            ]
        )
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
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def effects(db, monkeypatch):
    """Ordered list of (effect, payload)."""
    calls = []
    uncommitted = []
    event.listen(db, "after_flush", lambda *_: uncommitted.append(True))
    event.listen(db, "after_commit", lambda *_: uncommitted.clear())

    def record(name, value=None):
        assert not (uncommitted or db.new or db.dirty or db.deleted), f"{name} before commit"
        calls.append((name, value))

    monkeypatch.setattr(google_calendar, "schedule_sync", lambda id_: record("sync", id_))
    monkeypatch.setattr(
        google_calendar, "schedule_event_delete", lambda id_: record("event_delete", id_)
    )
    for name in ("confirmed", "cancelled", "rescheduled"):
        monkeypatch.setattr(
            notifications, f"notify_booking_{name}", lambda appt, name=name: record(name, appt)
        )
    monkeypatch.setattr(
        notifications, "notify_internal_new_booking", lambda appt: record("staff", appt)
    )
    monkeypatch.setattr(
        waitlist, "notify_next", lambda _db, specialty_id, day: record("waitlist", day)
    )
    return calls


def names(effects):
    return [name for name, _ in effects]


def payload(effects, name):
    return next(value for effect, value in effects if effect == name)


def add_appointment(db, **overrides):
    fields = {
        "specialty_id": 1,
        "date": DAY,
        "start_time": time(9),
        "end_time": time(10),
        "client_name": "Ana",
        "client_contact": "61999990000",
        "client_email": "ana@example.com",
        "client_phone": "61999990000",
        "type": "online",
        "status": "confirmed",
        "token": f"token-{db.query(Appointment).count()}",
        **overrides,
    }
    appointment = Appointment(**fields)
    db.add(appointment)
    db.commit()
    return appointment


def booking(**overrides):
    return {
        "specialty_id": 1,
        "date": DAY,
        "start": time(9),
        "type": "online",
        "client_name": "Ana",
        "client_email": "ana@example.com",
        "client_phone": "61999990000",
        **overrides,
    }


def admin_fields(**overrides):
    return {
        "specialty_id": 1,
        "date": DAY,
        "start_time": time(15),
        "end_time": time(16),
        "client_name": "Ana",
        "client_contact": "",
        "client_email": "ana@example.com",
        "type": "online",
        "status": "confirmed",
        **overrides,
    }


# ---- book ----

def test_book_is_confirmed_and_tells_patient_and_staff(db, effects):
    appt = lifecycle.book(db, **booking(reason="Rotina", is_first_visit=True))

    assert (appt.status, appt.source) == ("confirmed", "public")
    assert (appt.start_time, appt.end_time) == (time(9), time(10))
    assert appt.client_contact == "61999990000"
    assert appt.token
    assert names(effects) == ["sync", "confirmed", "staff"]
    assert payload(effects, "sync") == appt.id
    assert payload(effects, "staff") == {
        "client_name": "Ana",
        "client_email": "ana@example.com",
        "client_phone": "61999990000",
        "date": DAY,
        "start_time": time(9),
        "end_time": time(10),
        "type": "online",
        "specialty_name": "Ginecologia",
        "token": appt.token,
        "is_first_visit": True,
        "reason": "Rotina",
        "notes": None,
    }


@pytest.mark.parametrize(
    "overrides",
    [{"start": time(9, 30)}, {"type": "presencial_rj"}, {"start": time(10)}],
    ids=["not a slot", "other modality", "taken"],
)
def test_book_rejects_unavailable_slot(db, effects, overrides):
    add_appointment(db, start_time=time(10), end_time=time(11))
    with pytest.raises(lifecycle.SlotUnavailable):
        lifecycle.book(db, **booking(**overrides))
    assert effects == []
    assert db.query(Appointment).count() == 1


@pytest.mark.parametrize("specialty_id", [2, 99])
def test_book_rejects_inactive_or_unknown_specialty(db, effects, specialty_id):
    with pytest.raises(lifecycle.SpecialtyNotFound):
        lifecycle.book(db, **booking(specialty_id=specialty_id))
    assert effects == []


def test_book_limits_bookings_per_phone_per_day(db, effects):
    for offset in range(lifecycle.MAX_BOOKINGS_PER_CONTACT_PER_DAY):
        lifecycle.book(db, **booking(date=DAY + timedelta(days=offset)))
    effects.clear()
    with pytest.raises(lifecycle.BookingLimitReached):
        lifecycle.book(db, **booking(start=time(11)))
    assert effects == []


# ---- cancel_by_patient ----

def test_patient_cancel_tells_patient_and_waitlist(db, effects):
    appt = add_appointment(db)
    lifecycle.cancel_by_patient(db, appt)
    assert appt.status == "cancelled"
    assert names(effects) == ["sync", "cancelled", "waitlist"]
    assert payload(effects, "waitlist") == DAY


def test_patient_cancel_without_email_still_tells_waitlist(db, effects):
    lifecycle.cancel_by_patient(db, add_appointment(db, client_email=None))
    assert names(effects) == ["sync", "waitlist"]


@pytest.mark.parametrize(
    "overrides, error",
    [
        ({"status": "cancelled"}, lifecycle.AlreadyCancelled),
        ({"status": "completed"}, lifecycle.ModificationWindowClosed),
        ({"date": date.today()}, lifecycle.ModificationWindowClosed),
    ],
)
def test_patient_cancel_rejections_have_no_effects(db, effects, overrides, error):
    # 00:00 keeps "today" inside the window whatever time the tests run
    appt = add_appointment(db, start_time=time(0), end_time=time(1), **overrides)
    with pytest.raises(error):
        lifecycle.cancel_by_patient(db, appt)
    assert effects == []


# ---- reschedule_by_patient ----

def test_patient_reschedule_sends_rescheduled_email(db, effects):
    """Regression: it used to send the booking-confirmed e-mail."""
    appt = add_appointment(db)
    lifecycle.reschedule_by_patient(db, appt, OTHER_DAY, time(11))
    assert (appt.date, appt.start_time, appt.end_time) == (OTHER_DAY, time(11), time(12))
    assert names(effects) == ["sync", "rescheduled", "waitlist"]
    assert payload(effects, "rescheduled")["date"] == OTHER_DAY
    assert payload(effects, "waitlist") == DAY  # the date that was freed


def test_patient_reschedule_clears_reminder(db, effects):
    """Regression: an already reminded patient got no reminder for the new date."""
    appt = add_appointment(db, reminder_sent_at=REMINDED)
    lifecycle.reschedule_by_patient(db, appt, DAY, time(10))
    db.expire(appt)
    assert appt.reminder_sent_at is None


def test_patient_reschedule_of_pending_sends_no_email(db, effects):
    lifecycle.reschedule_by_patient(
        db, add_appointment(db, status="pending"), OTHER_DAY, time(9)
    )
    assert names(effects) == ["sync", "waitlist"]


def test_patient_reschedule_to_taken_slot_changes_nothing(db, effects):
    add_appointment(db, start_time=time(11), end_time=time(12))
    appt = add_appointment(db, reminder_sent_at=REMINDED)
    with pytest.raises(lifecycle.SlotUnavailable):
        lifecycle.reschedule_by_patient(db, appt, DAY, time(11))
    assert not db.dirty
    assert (appt.start_time, appt.reminder_sent_at) == (time(9), REMINDED)
    assert effects == []


def test_patient_reschedule_outside_window(db, effects):
    appt = add_appointment(db, date=date.today(), start_time=time(0), end_time=time(1))
    with pytest.raises(lifecycle.ModificationWindowClosed):
        lifecycle.reschedule_by_patient(db, appt, OTHER_DAY, time(9))
    assert effects == []


# ---- create_by_admin ----

def test_admin_create_tells_patient_but_not_staff(db, effects):
    appt = lifecycle.create_by_admin(db, admin_fields())
    assert appt.source == "admin" and appt.token
    assert names(effects) == ["sync", "confirmed"]


@pytest.mark.parametrize("overrides", [{"client_email": None}, {"status": "pending"}])
def test_admin_create_without_email_or_confirmation_is_silent(db, effects, overrides):
    lifecycle.create_by_admin(db, admin_fields(**overrides))
    assert names(effects) == ["sync"]


def test_admin_create_conflict_needs_force(db, effects):
    add_appointment(db, start_time=time(15), end_time=time(16))
    with pytest.raises(lifecycle.TimeConflict):
        lifecycle.create_by_admin(db, admin_fields())
    assert effects == []
    lifecycle.create_by_admin(db, admin_fields(), force=True)
    assert db.query(Appointment).count() == 2


def test_admin_create_rejects_bad_input(db, effects):
    with pytest.raises(lifecycle.InvalidTimeRange):
        lifecycle.create_by_admin(db, admin_fields(end_time=time(15)), force=True)
    with pytest.raises(lifecycle.SpecialtyNotFound):
        lifecycle.create_by_admin(db, admin_fields(specialty_id=99))
    assert effects == []


# ---- edit_by_admin ----

@pytest.mark.parametrize(
    "changes", [{"date": OTHER_DAY}, {"start_time": time(8)}, {"end_time": time(11)}]
)
def test_admin_move_clears_reminder_and_skips_waitlist(db, effects, changes):
    """Regression: `reminder_sent_at` survived the move."""
    appt = add_appointment(db, reminder_sent_at=REMINDED)
    lifecycle.edit_by_admin(db, appt, changes)
    db.expire(appt)
    assert appt.reminder_sent_at is None
    assert names(effects) == ["sync", "rescheduled"]


def test_admin_edit_without_move_keeps_reminder(db, effects):
    appt = add_appointment(db, reminder_sent_at=REMINDED)
    # the panel resends unchanged fields
    lifecycle.edit_by_admin(db, appt, {"notes": "ok", "date": DAY, "start_time": time(9)})
    db.expire(appt)
    assert (appt.notes, appt.reminder_sent_at) == ("ok", REMINDED)
    assert names(effects) == ["sync"]


def test_admin_cancel_and_move_tells_waitlist_the_freed_date(db, effects):
    """Regression: the waitlist was matched against the new date."""
    appt = add_appointment(db)
    lifecycle.edit_by_admin(db, appt, {"status": "cancelled", "date": OTHER_DAY})
    assert names(effects) == ["sync", "cancelled", "waitlist"]
    assert payload(effects, "waitlist") == DAY


def test_admin_cancel_and_move_emails_the_appointment_as_it_was(db, effects):
    """Regression: the e-mail showed a date and a specialty the patient never had."""
    db.add(Specialty(id=3, name="Nutrição", slug="nutricao"))
    appt = add_appointment(db)
    before = lifecycle.snapshot(db, appt)
    changes = {
        "status": "cancelled",
        "date": OTHER_DAY,
        "start_time": time(15),
        "end_time": time(16),
        "type": "presencial_rj",
        "specialty_id": 3,
    }
    lifecycle.edit_by_admin(db, appt, changes)
    assert payload(effects, "cancelled") == before
    assert (appt.date, appt.specialty_id) == (OTHER_DAY, 3)  # the edit itself is kept


def test_admin_cancel_goes_to_the_corrected_contact(db, effects):
    appt = add_appointment(db)
    lifecycle.edit_by_admin(
        db, appt, {"status": "cancelled", "date": OTHER_DAY, "client_email": "nova@example.com"}
    )
    cancelled = payload(effects, "cancelled")
    assert (cancelled["client_email"], cancelled["date"]) == ("nova@example.com", DAY)


def test_admin_confirm_and_move_emails_the_new_time(db, effects):
    appt = add_appointment(db, status="pending")
    lifecycle.edit_by_admin(db, appt, {"status": "confirmed", "date": OTHER_DAY})
    assert payload(effects, "confirmed")["date"] == OTHER_DAY


def test_admin_editing_a_cancelled_appointment_does_not_renotify(db, effects):
    appt = add_appointment(db, status="cancelled")
    lifecycle.edit_by_admin(db, appt, {"status": "cancelled", "date": OTHER_DAY})
    assert names(effects) == ["sync"]


@pytest.mark.parametrize(
    "before, after, expected",
    [
        ("pending", "confirmed", ["sync", "confirmed"]),
        ("confirmed", "completed", ["sync"]),
        ("confirmed", "no_show", ["sync"]),
    ],
)
def test_admin_status_change(db, effects, before, after, expected):
    appt = add_appointment(db, status=before)
    # moving at the same time never adds a second e-mail
    lifecycle.edit_by_admin(db, appt, {"status": after, "date": OTHER_DAY})
    assert names(effects) == expected


@pytest.mark.parametrize("email, notify", [("ana@example.com", False), (None, True)])
def test_admin_edit_without_email(db, effects, email, notify):
    appt = add_appointment(db, client_email=email)
    lifecycle.edit_by_admin(db, appt, {"date": OTHER_DAY}, notify_email=notify)
    lifecycle.edit_by_admin(db, appt, {"status": "cancelled"}, notify_email=notify)
    assert names(effects) == ["sync", "sync", "waitlist"]


def test_admin_edit_conflict_changes_nothing_until_forced(db, effects):
    add_appointment(db, date=OTHER_DAY)
    appt = add_appointment(db)
    with pytest.raises(lifecycle.TimeConflict):
        lifecycle.edit_by_admin(db, appt, {"date": OTHER_DAY})
    assert appt.date == DAY and not db.dirty and effects == []
    lifecycle.edit_by_admin(db, appt, {"date": OTHER_DAY}, force=True)
    assert appt.date == OTHER_DAY


def test_admin_conflict_only_matters_when_time_or_status_is_edited(db, effects):
    add_appointment(db)
    appt = add_appointment(db)  # already overlapping (forced earlier)
    lifecycle.edit_by_admin(db, appt, {"notes": "ok"})
    lifecycle.edit_by_admin(db, appt, {"status": "cancelled"})
    with pytest.raises(lifecycle.TimeConflict):
        lifecycle.edit_by_admin(db, appt, {"status": "confirmed"})


def test_admin_edit_rejects_bad_input(db, effects):
    appt = add_appointment(db)
    with pytest.raises(lifecycle.InvalidTimeRange):
        lifecycle.edit_by_admin(db, appt, {"end_time": time(8)})
    with pytest.raises(lifecycle.SpecialtyNotFound):
        lifecycle.edit_by_admin(db, appt, {"specialty_id": 99})
    assert effects == []


# ---- delete ----

@pytest.mark.parametrize("status", ["pending", "confirmed"])
def test_delete_upcoming_tells_patient_and_waitlist(db, effects, status):
    appt = add_appointment(db, google_event_id="evt", status=status)
    expected = lifecycle.snapshot(db, appt)
    lifecycle.delete(db, appt)
    assert db.query(Appointment).count() == 0
    assert effects == [("event_delete", "evt"), ("cancelled", expected), ("waitlist", DAY)]


def test_delete_without_email_still_tells_waitlist(db, effects):
    lifecycle.delete(db, add_appointment(db, client_email=None))
    assert names(effects) == ["event_delete", "waitlist"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "cancelled"},
        {"status": "completed"},
        {"status": "no_show"},
        {"date": date.today() - timedelta(days=1)},
    ],
    ids=["cancelled", "completed", "no_show", "past"],
)
def test_delete_of_what_would_not_happen_is_silent(db, effects, overrides):
    lifecycle.delete(db, add_appointment(db, **overrides))
    assert db.query(Appointment).count() == 0
    assert names(effects) == ["event_delete"]


# ---- waitlist, for real ----

def test_cancel_and_move_reaches_who_waits_for_the_freed_date(db, monkeypatch):
    told = []
    monkeypatch.setattr(google_calendar, "schedule_sync", lambda id_: None)
    monkeypatch.setattr(notifications, "notify_booking_cancelled", lambda appt: None)
    monkeypatch.setattr(
        notifications, "notify_waitlist_slot", lambda entry: told.append(entry["client_name"])
    )
    for name, day in (("Nova", OTHER_DAY), ("Liberada", DAY)):
        db.add(
            WaitlistEntry(
                specialty_id=1, client_name=name, client_email="w@x.com", preferred_date=day
            )
        )
    appt = add_appointment(db)
    lifecycle.edit_by_admin(db, appt, {"status": "cancelled", "date": OTHER_DAY})
    assert told == ["Liberada"]


def test_cancel_and_change_specialty_reaches_who_waits_for_the_freed_one(db, monkeypatch):
    """Regression: the waitlist of the new specialty was told instead."""
    told = []
    monkeypatch.setattr(google_calendar, "schedule_sync", lambda id_: None)
    monkeypatch.setattr(notifications, "notify_booking_cancelled", lambda appt: None)
    monkeypatch.setattr(notifications, "notify_waitlist_slot", told.append)
    db.add(Specialty(id=3, name="Nutrição", slug="nutricao"))
    for id_ in (3, 1):
        db.add(
            WaitlistEntry(specialty_id=id_, client_name=f"Espera {id_}", client_email="w@x.com")
        )
    appt = add_appointment(db)
    lifecycle.edit_by_admin(db, appt, {"status": "cancelled", "specialty_id": 3})
    assert [(e["client_name"], e["specialty_name"]) for e in told] == [("Espera 1", "Ginecologia")]


# ---- reminders ----

def test_reminders_go_once_and_retry_failures(db, monkeypatch):
    delivered, sent = [False], []

    def notify(appt):
        sent.append(appt)
        return delivered[0]

    monkeypatch.setattr(notifications, "notify_reminder", notify)
    appt = add_appointment(db, date=TOMORROW)
    add_appointment(db, date=DAY)
    add_appointment(db, date=TOMORROW, status="cancelled")
    add_appointment(db, date=TOMORROW, client_email=None)

    assert lifecycle.send_due_reminders(db) == 0
    assert appt.reminder_sent_at is None
    delivered[0] = True
    assert lifecycle.send_due_reminders(db) == 1
    assert lifecycle.send_due_reminders(db) == 0
    assert sent == [lifecycle.snapshot(db, appt)] * 2


def test_moved_appointment_is_reminded_again(db, effects, monkeypatch):
    dates = []
    monkeypatch.setattr(
        notifications, "notify_reminder", lambda appt: dates.append(appt["date"]) or True
    )
    appt = add_appointment(db, date=DAY, reminder_sent_at=REMINDED)
    lifecycle.edit_by_admin(db, appt, {"date": TOMORROW})
    assert lifecycle.send_due_reminders(db) == 1
    assert dates == [TOMORROW]


# ---- HTTP translation: status codes and texts the frontend relies on ----

def http_error(call, *args):
    with pytest.raises(HTTPException) as error:
        call(*args)
    return error.value.status_code, error.value.detail


def test_public_routes_translate_errors(db, effects):
    def book(**overrides):
        return http_error(public.create_booking, BookingIn(**booking(**overrides)), db)

    assert book(specialty_id=2) == (404, "Especialidade nao encontrada")
    assert book(start=time(20)) == (409, "Horario indisponivel")
    for hour in (9, 10, 11):
        add_appointment(db, start_time=time(hour), end_time=time(hour + 1))
    assert book() == (429, "Limite de agendamentos atingido para este contato")

    add_appointment(db, status="cancelled", token="cancelada")
    add_appointment(db, status="completed", token="feita")
    move = RescheduleIn(date=OTHER_DAY, start=time(9))
    suffix = "h antes da consulta. Entre em contato conosco."
    window = lifecycle.cancellation_window_hours(db)
    assert http_error(public.cancel_managed_booking, "cancelada", db) == (
        409,
        "Consulta ja cancelada",
    )
    assert http_error(public.cancel_managed_booking, "feita", db) == (
        422,
        f"Cancelamento permitido ate {window}{suffix}",
    )
    assert http_error(public.reschedule_managed_booking, "feita", move, db) == (
        422,
        f"Reagendamento permitido ate {window}{suffix}",
    )
    assert http_error(public.cancel_managed_booking, "nada", db) == (
        404,
        "Agendamento nao encontrado",
    )


def test_admin_routes_translate_errors(db, effects):
    appt = add_appointment(db, start_time=time(15), end_time=time(16))

    def create(**overrides):
        body = AppointmentIn(**admin_fields(**overrides))
        return http_error(admin.create_appointment, body, db)

    assert create(specialty_id=99) == (404, "Especialidade nao encontrado(a)")
    assert create(end_time=time(14)) == (422, "Horario final deve ser apos o inicial")
    assert create() == (409, "Conflito com outra consulta neste horario")
    assert http_error(
        admin.update_appointment, appt.id, AppointmentUpdate(end_time=time(14)), db
    ) == (422, "Horario final deve ser apos o inicial")
    assert http_error(admin.delete_appointment, 99, db) == (404, "Consulta nao encontrado(a)")


def test_routes_pass_everything_through(db, effects):
    created = admin.create_appointment(
        AppointmentIn(**admin_fields(start_time=time(9), end_time=time(10))), db
    )
    admin.create_appointment(
        AppointmentIn(**admin_fields(start_time=time(9), end_time=time(10), force=True)), db
    )
    effects.clear()
    admin.update_appointment(
        created.id, AppointmentUpdate(status="confirmed", force=True, notify_email=False), db
    )
    assert names(effects) == ["sync"]

    moved = public.reschedule_managed_booking(
        created.token, RescheduleIn(date=OTHER_DAY, start=time(10)), db
    )
    assert (moved.date, moved.start_time, moved.can_modify) == (OTHER_DAY, time(10), True)
    cancelled = public.cancel_managed_booking(created.token, db)
    assert (cancelled.status, cancelled.can_modify) == ("cancelled", False)
    assert cancelled.specialty_name == "Ginecologia"


def test_recover_uses_the_snapshot_and_never_reveals_who_is_a_patient(db, monkeypatch):
    links = []
    monkeypatch.setattr(public, "_recover_attempts", {})
    monkeypatch.setattr(notifications, "notify_booking_links", lambda *args: links.append(args))
    appt = add_appointment(db)
    known = public.recover_booking_links(RecoverBookingIn(email="ANA@example.com"), db)
    unknown = public.recover_booking_links(RecoverBookingIn(email="x@example.com"), db)
    assert known == unknown
    assert links == [("ana@example.com", "Ana", [lifecycle.snapshot(db, appt)])]
