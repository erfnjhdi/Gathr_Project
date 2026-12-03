"""Concrete email senders: SMTP (MailHog in development) and Mailgun over HTTP."""

import smtplib
from email.message import EmailMessage

import httpx

from app.core.config import Settings
from app.services.mail import EmailSender, Mail, SendError

BODY_SNIPPET = 200  # characters of a provider error kept in the error text


class SmtpSender:
    def __init__(self, host: str, port: int, sender: str, timeout: float) -> None:
        self.host, self.port, self.sender, self.timeout = host, port, sender, timeout

    def send(self, mail: Mail) -> None:
        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = mail.to
        msg["Subject"] = mail.subject
        msg["Message-ID"] = mail.message_id
        msg["X-Gathr-Idempotency-Key"] = mail.idempotency_key
        msg.set_content(mail.body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
                smtp.send_message(msg)
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            raise SendError(f"recipient refused {codes}", retryable=_transient(codes)) from exc
        except smtplib.SMTPResponseException as exc:
            raise SendError(f"smtp {exc.smtp_code}", retryable=_transient([exc.smtp_code])) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise SendError(f"smtp transport error: {type(exc).__name__}", retryable=True) from exc


def _transient(codes: list[int]) -> bool:
    """4xx replies are temporary, 5xx are permanent."""
    return all(400 <= code < 500 for code in codes)


class MailgunSender:
    def __init__(
        self,
        domain: str,
        api_key: str,
        sender: str,
        timeout: float,
        base_url: str = "https://api.mailgun.net",
        client: httpx.Client | None = None,
    ) -> None:
        self.url = f"{base_url.rstrip('/')}/v3/{domain}/messages"
        self.api_key = api_key
        self.sender = sender
        self.timeout = timeout
        self.client = client or httpx.Client()

    def send(self, mail: Mail) -> None:
        data = {
            "from": self.sender,
            "to": mail.to,
            "subject": mail.subject,
            "text": mail.body,
            "h:Message-Id": mail.message_id,
            "h:X-Gathr-Idempotency-Key": mail.idempotency_key,
        }
        try:
            response = self.client.post(
                self.url, data=data, auth=("api", self.api_key), timeout=self.timeout
            )
        except httpx.TimeoutException as exc:
            raise SendError("mailgun timed out", retryable=True) from exc
        except httpx.TransportError as exc:
            raise SendError(
                f"mailgun transport error: {type(exc).__name__}", retryable=True
            ) from exc
        status = response.status_code
        if status < 300:
            return
        snippet = response.text[:BODY_SNIPPET]
        retryable = status >= 500 or status in (408, 429)
        raise SendError(f"mailgun {status}: {snippet}", retryable=retryable)


def build_sender(settings: Settings) -> EmailSender:
    if settings.mail_backend == "mailgun":
        assert settings.mailgun_domain and settings.mailgun_api_key  # validated in Settings
        return MailgunSender(
            settings.mailgun_domain,
            settings.mailgun_api_key.get_secret_value(),
            settings.mail_from,
            settings.mail_timeout_seconds,
            settings.mailgun_base_url,
        )
    return SmtpSender(
        settings.smtp_host, settings.smtp_port, settings.mail_from, settings.mail_timeout_seconds
    )
