"""Email templates and the two concrete senders (no network: transports are faked)."""

import base64
import smtplib

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services.mail import TEMPLATES, Mail, SendError, render
from app.worker.senders import MailgunSender, SmtpSender, build_sender

PAYLOAD = {
    "workshop_title": "Pottery",
    "workshop_id": "wsp_aaaa",
    "deadline": "2026-12-04T14:30:00+00:00",
}
MAIL = Mail("a@example.com", "Hello", "Body", "<out_1@gathr.local>", "out_1")


# ---- templates ----


@pytest.mark.parametrize("kind", sorted(TEMPLATES))
def test_every_kind_renders(kind):
    mail = render("out_1", kind, "a@example.com", PAYLOAD)
    assert mail.to == "a@example.com"
    assert "Pottery" in mail.subject and mail.body
    assert "\n" not in mail.subject


def test_message_id_and_key_come_from_the_outbox_row():
    mail = render("out_42", "enrolment_confirmation", "a@example.com", PAYLOAD)
    assert (mail.message_id, mail.idempotency_key) == ("<out_42@gathr.local>", "out_42")


def test_the_offer_email_states_the_deadline_in_utc():
    mail = render("o", "promotion_offer", "a@example.com", PAYLOAD)
    assert "2026-12-04 14:30 UTC" in mail.body


def test_a_title_cannot_inject_headers_through_the_subject():
    evil = {**PAYLOAD, "workshop_title": "Pottery\r\nBcc: attacker@example.com"}
    mail = render("o", "enrolment_confirmation", "a@example.com", evil)
    assert "\n" not in mail.subject and "\r" not in mail.subject


def test_unknown_kind_and_missing_payload_are_permanent_errors():
    for kind, payload in (("no_such_kind", PAYLOAD), ("promotion_offer", {"workshop_title": "x"})):
        with pytest.raises(SendError) as exc:
            render("o", kind, "a@example.com", payload)
        assert exc.value.retryable is False


# ---- Mailgun ----


def mailgun(handler) -> MailgunSender:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return MailgunSender(
        "mg.example.com", "key-secret", "Gathr <g@example.com>", 5.0, client=client
    )


def test_mailgun_posts_the_message_with_basic_auth_and_idempotency_headers():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["form"] = dict(httpx.QueryParams(request.content.decode()))
        return httpx.Response(200, json={"id": "<x>", "message": "Queued"})

    mailgun(handler).send(MAIL)
    assert seen["url"] == "https://api.mailgun.net/v3/mg.example.com/messages"
    assert base64.b64decode(seen["auth"].split()[1]) == b"api:key-secret"
    form = seen["form"]
    assert (form["to"], form["subject"], form["text"]) == ("a@example.com", "Hello", "Body")
    assert form["h:Message-Id"] == "<out_1@gathr.local>"
    assert form["h:X-Gathr-Idempotency-Key"] == "out_1"


@pytest.mark.parametrize(
    "status,retryable",
    [
        (500, True),
        (503, True),
        (429, True),
        (408, True),
        (400, False),
        (401, False),
        (403, False),
        (404, False),
    ],
)
def test_mailgun_status_decides_whether_to_retry(status, retryable):
    sender = mailgun(lambda r: httpx.Response(status, text="nope"))
    with pytest.raises(SendError) as exc:
        sender.send(MAIL)
    assert exc.value.retryable is retryable
    assert str(status) in str(exc.value)


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout("t"), httpx.ReadTimeout("t"), httpx.ConnectError("c")]
)
def test_mailgun_network_failures_are_retryable(error):
    def handler(request):
        raise error

    with pytest.raises(SendError) as exc:
        mailgun(handler).send(MAIL)
    assert exc.value.retryable is True


def test_the_api_key_never_appears_in_an_error():
    sender = mailgun(lambda r: httpx.Response(401, text="Forbidden"))
    with pytest.raises(SendError) as exc:
        sender.send(MAIL)
    assert "key-secret" not in str(exc.value)


# ---- SMTP ----


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    raises: Exception | None = None

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_message(self, msg):
        if FakeSMTP.raises:
            raise FakeSMTP.raises
        self.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances, FakeSMTP.raises = [], None
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    return SmtpSender("localhost", 1025, "Gathr <g@example.com>", 5.0)


def test_smtp_sends_with_a_timeout_and_the_idempotency_headers(smtp):
    smtp.send(MAIL)
    conn = FakeSMTP.instances[0]
    assert (conn.host, conn.port, conn.timeout) == ("localhost", 1025, 5.0)
    msg = conn.sent[0]
    assert msg["To"] == "a@example.com" and msg["Subject"] == "Hello"
    assert msg["Message-ID"] == "<out_1@gathr.local>"
    assert msg["X-Gathr-Idempotency-Key"] == "out_1"


@pytest.mark.parametrize(
    "error,retryable",
    [
        (smtplib.SMTPRecipientsRefused({"a@example.com": (550, b"no such user")}), False),
        (smtplib.SMTPRecipientsRefused({"a@example.com": (450, b"mailbox busy")}), True),
        (smtplib.SMTPResponseException(421, b"closing"), True),
        (smtplib.SMTPResponseException(554, b"rejected"), False),
        (smtplib.SMTPServerDisconnected("gone"), True),
        (ConnectionRefusedError(), True),
        (TimeoutError(), True),
    ],
)
def test_smtp_errors_are_classified(smtp, error, retryable):
    FakeSMTP.raises = error
    with pytest.raises(SendError) as exc:
        smtp.send(MAIL)
    assert exc.value.retryable is retryable


# ---- configuration ----


def settings(**kw) -> Settings:
    return Settings(
        _env_file=None, database_url="postgresql+psycopg://x", jwt_secret="s" * 40, **kw
    )


def test_the_backend_is_chosen_by_config():
    assert isinstance(build_sender(settings()), SmtpSender)
    mg = build_sender(
        settings(mail_backend="mailgun", mailgun_domain="mg.example.com", mailgun_api_key="k")
    )
    assert isinstance(mg, MailgunSender)


def test_mailgun_without_credentials_fails_at_startup():
    with pytest.raises(ValidationError):
        settings(mail_backend="mailgun")


def test_the_api_key_is_hidden_when_settings_are_printed():
    s = settings(mail_backend="mailgun", mailgun_domain="d", mailgun_api_key="key-secret")
    assert "key-secret" not in repr(s)
