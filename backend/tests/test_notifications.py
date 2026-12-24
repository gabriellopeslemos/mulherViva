"""Every appointment e-mail, exercised through `notify_*` as the callers do:
a snapshot goes in, and what is asserted is the message handed to the transport."""

import base64
from datetime import date, time

import httpx
import pytest

import app.services.email as email_service
from app.config import Settings
from app.services import notifications

ADDRESS = "Rua das Flores, 123 - Centro"
OLD_BRAND = ("#74284a", "#5d4250", "#faf5f2", "#b9854c", "#2b1421", ">MV<")


def appt(**overrides):
    return {
        "client_name": "Maria Souza",
        "client_email": "maria@example.com",
        "client_phone": "(11) 99999-0000",
        "date": date(2026, 6, 11),
        "start_time": time(14),
        "end_time": time(15),
        "type": "presencial_rj",
        "specialty_name": "Ginecologia",
        "token": "tok123",
        "is_first_visit": False,
        "reason": None,
        "notes": None,
        **overrides,
    }


@pytest.fixture
def settings(monkeypatch):
    settings = Settings(
        _env_file=None,
        resend_api_key="re_test",
        notifications_enabled=True,
        smtp_host="smtp.test",
        staff_booking_emails_enabled=True,
        clinic_notification_emails="equipe@example.com",
        public_base_url="https://site.test",
        site_url="https://site.test",
        clinic_address=ADDRESS,
        clinic_map_image_url="",
        clinic_whatsapp="5511988887777",
        consultation_price="R$ 800",
    )
    monkeypatch.setattr(email_service, "get_settings", lambda: settings)
    monkeypatch.setattr(notifications, "get_settings", lambda: settings)
    return settings


@pytest.fixture
def outbox(settings, monkeypatch):
    """Payloads posted to Resend and messages given to SMTP; threads run inline."""

    class InlineThread:
        def __init__(self, target, args=(), daemon=None):
            assert daemon is True
            self.run = lambda: target(*args)

        def start(self):
            self.run()

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            pass

        def login(self, *args):
            pass

        def send_message(self, message):
            sent.append(message)

    def fake_post(url, headers=None, json=None, timeout=None):
        sent.append(json)
        return httpx.Response(200, request=httpx.Request("POST", url))

    sent = []
    monkeypatch.setattr(notifications.threading, "Thread", InlineThread)
    monkeypatch.setattr(notifications.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(httpx, "post", fake_post)
    return sent


HTML_EMAILS = {
    "confirmed": notifications.notify_booking_confirmed,
    "rescheduled": notifications.notify_booking_rescheduled,
    "reminder": notifications.notify_reminder,
    "links": lambda a: notifications.notify_booking_links(a["client_email"], a["client_name"], [a]),
    "staff": notifications.notify_internal_new_booking,
}


@pytest.fixture(params=HTML_EMAILS)
def html_email(request):
    return HTML_EMAILS[request.param]


# ---- what every HTML e-mail shares ----

def test_html_emails_share_the_current_brand(outbox, html_email):
    """Regression: only the confirmation had the new palette and frame."""
    html_email(appt())
    [message] = outbox
    assert [color for color in OLD_BRAND if color in message["html"]] == []
    assert 'src="cid:logo-mark"' in message["html"]
    assert "logo-mark" in [a.get("content_id") for a in message["attachments"]]


def test_html_emails_name_the_modality_and_time(outbox, html_email):
    html_email(appt())
    [message] = outbox
    assert "Presencial — Rio de Janeiro" in message["html"]
    assert "uinta-feira, 11 de junho" in message["html"]
    assert "14:00" in message["html"] and "15:00" in message["html"]
    assert "Ginecologia" in message["html"]


def test_html_emails_escape_user_input(outbox, html_email):
    evil = '<script>alert("x")</script>'
    html_email(
        appt(
            client_name=evil,
            specialty_name=evil,
            type=evil,
            client_phone=evil,
            reason=evil,
            notes=evil,
            token='"><script>',
        )
    )
    [message] = outbox
    assert "<script" not in message["html"]
    assert "&lt;script&gt;" in message["html"]


def test_html_emails_swallow_transport_errors(outbox, html_email, monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "post", boom)
    assert not html_email(appt())
    assert outbox == []


@pytest.mark.parametrize("name", ["confirmed", "rescheduled", "links", "staff"])
def test_nothing_is_built_or_sent_in_the_callers_thread(settings, monkeypatch, name):
    class IdleThread:
        def __init__(self, target, args=(), daemon=None):
            assert daemon is True

        def start(self):
            started.append(name)

    def boom(*args, **kwargs):
        raise AssertionError("ran in the request's thread")

    started = []
    monkeypatch.setattr(notifications.threading, "Thread", IdleThread)
    monkeypatch.setattr(notifications, "build_ics", boom)
    monkeypatch.setattr(httpx, "post", boom)
    HTML_EMAILS[name](appt())
    assert started == [name]


def test_html_emails_only_embed_images_they_show(outbox, html_email):
    html_email(appt())
    [message] = outbox
    for attachment in message["attachments"]:
        if "content_id" in attachment:
            assert f'src="cid:{attachment["content_id"]}"' in message["html"]
            assert attachment["content"]


# ---- confirmation and reschedule: same practical information ----

@pytest.fixture(params=["confirmed", "rescheduled"])
def full_email(request):
    return HTML_EMAILS[request.param]


def test_full_email_has_everything_the_patient_needs(outbox, full_email):
    """Regression: a patient who rescheduled got no map, price, Pix or WhatsApp."""
    full_email(appt())
    [message] = outbox
    body = message["html"]
    assert 'src="cid:clinic-map"' in body and "google.com/maps/search" in body
    assert "Rua das Flores" in body and "123 - Centro" in body
    assert "R$ 800" in body
    assert "Chave Pix" in body and email_service.PAYMENT_PIX_KEY in body
    assert "https://wa.me/5511988887777" in body
    assert "https://site.test/?manage=tok123" in body
    assert "https://calendar.google.com/calendar/render" in body
    ics = base64.b64decode(message["attachments"][0]["content"]).decode()
    assert message["attachments"][0]["filename"] == "consulta.ics"
    assert "DTSTART:20260611T140000" in ics


def test_full_email_online_has_no_address_or_map(outbox, full_email):
    full_email(appt(type="online"))
    [message] = outbox
    assert "Online" in message["html"]
    assert "Rua das Flores" not in message["html"]
    assert "google.com/maps" not in message["html"]
    assert [a.get("content_id") for a in message["attachments"]] == [None, "logo-mark"]


def test_full_email_omits_blocks_without_configuration(outbox, settings, full_email):
    settings.clinic_address = " "
    settings.consultation_price = ""
    settings.clinic_whatsapp = ""
    full_email(appt(token=None))
    [message] = outbox
    body = message["html"]
    assert "google.com/maps" not in body and "clinic-map" not in body
    assert ">Valor" not in body
    assert "wa.me" not in body
    assert "manage=" not in body


def test_full_email_uses_the_configured_map_image(outbox, settings, full_email):
    settings.clinic_map_image_url = "https://site.test/mapa.png"
    full_email(appt())
    [message] = outbox
    assert 'src="https://site.test/mapa.png"' in message["html"]
    assert "clinic-map" not in [a.get("content_id") for a in message["attachments"]]


def test_reschedule_says_so(outbox):
    notifications.notify_booking_rescheduled(appt())
    [message] = outbox
    assert "Consulta remarcada" in message["html"]
    assert "Consulta confirmada" not in message["html"]


# ---- subjects and recipients ----

@pytest.mark.parametrize(
    "name, to, subject",
    [
        ("confirmed", "maria@example.com",
         "Consulta confirmada — quinta-feira, 11 de junho de 2026 às 14:00"),
        ("rescheduled", "maria@example.com",
         "Consulta remarcada — quinta-feira, 11 de junho de 2026 às 14:00"),
        ("reminder", "maria@example.com",
         "Lembrete: sua consulta é amanhã, quinta-feira, 11 de junho de 2026"),
        ("links", "maria@example.com", "Seu link para reagendar ou cancelar"),
        ("staff", "equipe@example.com",
         "Novo agendamento — Maria Souza em quinta-feira, 11 de junho de 2026"),
    ],
)
def test_html_email_subjects(outbox, name, to, subject):
    HTML_EMAILS[name](appt())
    [message] = outbox
    assert (message["to"], message["subject"]) == ([to], subject)


def test_no_email_address_sends_nothing(outbox):
    for name in ("confirmed", "rescheduled", "reminder", "links"):
        assert not HTML_EMAILS[name](appt(client_email=None))
    notifications.notify_booking_cancelled(appt(client_email=None))
    assert outbox == []


def test_reminder_reports_whether_it_was_sent(outbox, settings):
    assert notifications.notify_reminder(appt()) is True
    settings.resend_api_key = ""
    assert notifications.notify_reminder(appt()) is False
    assert len(outbox) == 1


# ---- plain text over SMTP ----

@pytest.mark.parametrize(
    "modality, label",
    [
        ("presencial_rj", "Presencial — Rio de Janeiro"),
        ("presencial_bsb", "Presencial — Brasília"),
        ("presencial", "Presencial"),
        ("online", "Online (videoconferência)"),
    ],
)
def test_modality_label_is_the_same_everywhere(outbox, modality, label):
    """Regression: the cancellation said just "Presencial"."""
    notifications.notify_booking_cancelled(appt(type=modality))
    assert f"Modalidade: {label}\n" in outbox[0].get_content()
    for send in HTML_EMAILS.values():
        send(appt(type=modality))
        assert f"{label}<" in outbox[-1]["html"]


def test_cancellation_text(outbox):
    notifications.notify_booking_cancelled(appt())
    [message] = outbox
    assert (message["To"], message["Subject"]) == (
        "maria@example.com",
        "Sua consulta foi cancelada",
    )
    assert "Especialidade: Ginecologia" in message.get_content()
    assert "Data: quinta-feira, 11 de junho de 2026" in message.get_content()
    assert "Horário: 14:00 – 15:00" in message.get_content()


def test_waitlist_text(outbox):
    notifications.notify_waitlist_slot(
        {"client_name": "Ana", "client_email": "ana@example.com", "specialty_name": "Nutrição"}
    )
    [message] = outbox
    assert message["Subject"] == "Abriu um horário para sua consulta"
    assert "Abriu um horário para Nutrição" in message.get_content()
    assert "https://site.test/#agendamento" in message.get_content()
