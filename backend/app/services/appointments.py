"""The appointment lifecycle: every transition and the side effects it implies.

This is the only place that books, cancels, reschedules, edits or deletes an
`Appointment`. Each transition validates first, commits, and only then
schedules its effects (Google Calendar, patient/staff e-mails, waitlist), so
callers never have to remember them. Rejections are raised as
`AppointmentError` subclasses, before anything is changed; the routers
translate them to HTTP.
"""

import secrets
from datetime import date as date_type
from datetime import datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Appointment, Specialty, utcnow
from . import google_calendar, notifications, waitlist
from .settings import get_int_setting
from .slots import get_available_slots, has_overlap

MAX_BOOKINGS_PER_CONTACT_PER_DAY = 3


class AppointmentError(Exception):
    """A transition was rejected; nothing was changed."""


class SpecialtyNotFound(AppointmentError):
    pass


class BookingLimitReached(AppointmentError):
    pass


class SlotUnavailable(AppointmentError):
    """The patient asked for a time that is not on offer."""


class TimeConflict(AppointmentError):
    """The admin chose a time taken by another appointment (`force` accepts it)."""


class InvalidTimeRange(AppointmentError):
    pass


class AlreadyCancelled(AppointmentError):
    pass


class ModificationWindowClosed(AppointmentError):
    """Too late (or not in a state) for the patient to change it themselves."""


# ---- reading ----

def snapshot(db: Session, appointment: Appointment) -> dict:
    """Session-free copy of an appointment, as the notifications expect it."""
    specialty = db.get(Specialty, appointment.specialty_id)
    return {
        "client_name": appointment.client_name,
        "client_email": appointment.client_email,
        "client_phone": appointment.client_phone,
        "date": appointment.date,
        "start_time": appointment.start_time,
        "end_time": appointment.end_time,
        "type": appointment.type,
        "specialty_name": specialty.name if specialty else "",
        "token": appointment.token,
        "is_first_visit": appointment.is_first_visit,
        "reason": appointment.reason,
        "notes": appointment.notes,
    }


def cancellation_window_hours(db: Session) -> int:
    return get_int_setting(
        db, "cancellation_window_hours", get_settings().cancellation_window_hours
    )


def can_patient_modify(db: Session, appointment: Appointment) -> bool:
    if appointment.status in ("cancelled", "completed", "no_show"):
        return False
    start = datetime.combine(appointment.date, appointment.start_time)
    return datetime.now() <= start - timedelta(hours=cancellation_window_hours(db))


# ---- patient transitions ----

def book(
    db: Session,
    *,
    specialty_id: int,
    date: date_type,
    start: time,
    type: str,
    client_name: str,
    client_email: str,
    client_phone: str,
    reason: str | None = None,
    is_first_visit: bool = False,
    notes: str | None = None,
) -> Appointment:
    """Public booking. Born confirmed: there is no staff approval step."""
    specialty = _active_specialty(db, specialty_id)

    # Anti-abuso: quantas consultas ativas este telefone já marcou hoje.
    booked_today = db.scalar(
        select(func.count(Appointment.id)).where(
            Appointment.client_contact == client_phone,
            Appointment.status.in_(("pending", "confirmed")),
            func.date(Appointment.created_at) == datetime.utcnow().date(),
        )
    )
    if booked_today >= MAX_BOOKINGS_PER_CONTACT_PER_DAY:
        raise BookingLimitReached

    end = _offered_slot_end(db, specialty, date, start, type)
    appointment = _insert(
        db,
        specialty_id=specialty.id,
        date=date,
        start_time=start,
        end_time=end,
        client_name=client_name,
        client_contact=client_phone,
        client_email=client_email,
        client_phone=client_phone,
        type=type,
        status="confirmed",
        notes=notes,
        reason=reason,
        is_first_visit=is_first_visit,
        source="public",
    )
    appt = snapshot(db, appointment)
    notifications.notify_booking_confirmed(appt)
    notifications.notify_internal_new_booking(appt)
    return appointment


def cancel_by_patient(db: Session, appointment: Appointment) -> None:
    if appointment.status == "cancelled":
        raise AlreadyCancelled
    if not can_patient_modify(db, appointment):
        raise ModificationWindowClosed
    _apply(db, appointment, {"status": "cancelled"})
    if appointment.client_email:
        notifications.notify_booking_cancelled(snapshot(db, appointment))
    waitlist.notify_next(db, appointment.specialty_id, appointment.date)


def reschedule_by_patient(
    db: Session, appointment: Appointment, date: date_type, start: time
) -> None:
    if not can_patient_modify(db, appointment):
        raise ModificationWindowClosed
    specialty = _active_specialty(db, appointment.specialty_id)
    end = _offered_slot_end(
        db, specialty, date, start, appointment.type, exclude_id=appointment.id
    )
    freed_date = appointment.date
    _apply(db, appointment, {"date": date, "start_time": start, "end_time": end})
    if appointment.status == "confirmed" and appointment.client_email:
        notifications.notify_booking_rescheduled(snapshot(db, appointment))
    waitlist.notify_next(db, appointment.specialty_id, freed_date)


# ---- admin transitions ----

def create_by_admin(db: Session, fields: dict, *, force: bool = False) -> Appointment:
    """`fields` are `Appointment` columns. The staff is not alerted: they did it."""
    _require_specialty(db, fields["specialty_id"])
    _check_time(
        db, fields["date"], fields["start_time"], fields["end_time"], allow_overlap=force
    )
    appointment = _insert(db, **fields, source="admin")
    if appointment.client_email and appointment.status == "confirmed":
        notifications.notify_booking_confirmed(snapshot(db, appointment))
    return appointment


def edit_by_admin(
    db: Session,
    appointment: Appointment,
    changes: dict,
    *,
    force: bool = False,
    notify_email: bool = True,
) -> None:
    """Apply `changes` (`Appointment` columns), which may cancel and/or move it.

    A status change to confirmed/cancelled is what the patient hears about; a
    move is only announced when the status stayed the same. The waitlist is
    told about cancellations, not about moves. What is cancelled is the
    appointment as it was: its old time and specialty are what the patient knew
    and what is now free, whatever else this edit changes.
    """
    if "specialty_id" in changes:
        _require_specialty(db, changes["specialty_id"])
    day, start, end, status = (
        changes.get(field, getattr(appointment, field))
        for field in ("date", "start_time", "end_time", "status")
    )
    recheck = {"date", "start_time", "end_time", "status"} & changes.keys()
    _check_time(
        db,
        day,
        start,
        end,
        allow_overlap=force or not recheck or status == "cancelled",
        exclude_id=appointment.id,
    )

    before = snapshot(db, appointment)
    freed_specialty_id = appointment.specialty_id
    status_changed = status != appointment.status
    cancelled = status_changed and status == "cancelled"
    moved = _apply(db, appointment, changes)

    if notify_email and appointment.client_email:
        appt = snapshot(db, appointment)
        if cancelled:
            # the contact may have been corrected in this same edit
            contact = {f: appt[f] for f in ("client_name", "client_email", "client_phone")}
            notifications.notify_booking_cancelled({**before, **contact})
        elif status_changed:
            if status == "confirmed":
                notifications.notify_booking_confirmed(appt)
        elif moved and status != "cancelled":
            notifications.notify_booking_rescheduled(appt)
    if cancelled:
        waitlist.notify_next(db, freed_specialty_id, before["date"])


def delete(db: Session, appointment: Appointment) -> None:
    """Hard delete. If it was still going to happen, this is also a cancellation:
    the patient and the waitlist are told. Removing a cancelled or past
    appointment is just cleanup and stays silent."""
    was_upcoming = (
        appointment.status in ("pending", "confirmed")
        and datetime.combine(appointment.date, appointment.start_time) > datetime.now()
    )
    event_id = appointment.google_event_id
    appt = snapshot(db, appointment)
    specialty_id = appointment.specialty_id
    db.delete(appointment)
    db.commit()
    google_calendar.schedule_event_delete(event_id)
    if was_upcoming:
        if appt["client_email"]:
            notifications.notify_booking_cancelled(appt)
        waitlist.notify_next(db, specialty_id, appt["date"])


# ---- reminders ----

def send_due_reminders(db: Session) -> int:
    """Send a 24h reminder for tomorrow's confirmed appointments (once each)."""
    due = list(
        db.scalars(
            select(Appointment).where(
                Appointment.date == date_type.today() + timedelta(days=1),
                Appointment.status == "confirmed",
                Appointment.reminder_sent_at.is_(None),
                Appointment.client_email.is_not(None),
            )
        )
    )
    sent = 0
    for appointment in due:
        # Only flag as reminded once the e-mail actually went out, so a
        # transient failure is retried on the next loop instead of silently
        # dropping the reminder.
        if notifications.notify_reminder(snapshot(db, appointment)):
            appointment.reminder_sent_at = utcnow()
            sent += 1
    if sent:
        db.commit()
    return sent


# ---- implementation ----

def _require_specialty(db: Session, specialty_id: int) -> Specialty:
    specialty = db.get(Specialty, specialty_id)
    if specialty is None:
        raise SpecialtyNotFound
    return specialty


def _active_specialty(db: Session, specialty_id: int) -> Specialty:
    specialty = _require_specialty(db, specialty_id)
    if not specialty.active:
        raise SpecialtyNotFound
    return specialty


def _offered_slot_end(
    db: Session,
    specialty: Specialty,
    day: date_type,
    start: time,
    modality: str,
    exclude_id: int | None = None,
) -> time:
    """End time of the offered slot starting at `start`, or `SlotUnavailable`."""
    slots = get_available_slots(
        db, specialty, day, day, exclude_appointment_id=exclude_id
    ).get(day, [])
    end = next((e for s, e, loc in slots if s == start and loc == modality), None)
    if end is None or has_overlap(db, day, start, end, exclude_id=exclude_id):
        raise SlotUnavailable
    return end


def _check_time(
    db: Session,
    day: date_type,
    start: time,
    end: time,
    *,
    allow_overlap: bool,
    exclude_id: int | None = None,
) -> None:
    if end <= start:
        raise InvalidTimeRange
    if not allow_overlap and has_overlap(db, day, start, end, exclude_id=exclude_id):
        raise TimeConflict


def _insert(db: Session, **fields) -> Appointment:
    appointment = Appointment(**fields, token=secrets.token_urlsafe(24))
    db.add(appointment)
    db.commit()
    db.refresh(appointment)
    google_calendar.schedule_sync(appointment.id)
    return appointment


def _apply(db: Session, appointment: Appointment, changes: dict) -> bool:
    """Persist `changes` and sync the calendar. Returns whether the time moved."""
    before = (appointment.date, appointment.start_time, appointment.end_time)
    for field, value in changes.items():
        setattr(appointment, field, value)
    moved = (appointment.date, appointment.start_time, appointment.end_time) != before
    if moved:
        # A reminder already sent was about the old time; the new one needs its own.
        appointment.reminder_sent_at = None
    db.commit()
    db.refresh(appointment)
    google_calendar.schedule_sync(appointment.id)
    return moved
