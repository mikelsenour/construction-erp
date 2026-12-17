from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone
from django.utils.module_loading import import_string

from .models import MessageTemplate, Notification, OutboundMessage


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _render(text, **values):
    return text.format_map(_Safe(values))


def queue_message(user, channel, subject, body, dedupe_key=""):
    recipient = user.email if channel == "email" else user.phone
    if not recipient:
        return None
    if dedupe_key and OutboundMessage.objects.filter(
        channel=channel, recipient=recipient, dedupe_key=dedupe_key
    ).exists():
        return None
    return OutboundMessage.objects.create(
        user=user, channel=channel, recipient=recipient,
        subject=subject[:200], body=body, dedupe_key=dedupe_key,
    )


def notify(user, title, message="", link="", category="general", dedupe_key="", external=None):
    """Create an in-app notification and, for chosen categories, queue email and SMS."""
    if user is None or not user.is_active:
        return None
    if dedupe_key and Notification.objects.filter(user=user, dedupe_key=dedupe_key).exists():
        return None
    note = Notification.objects.create(
        user=user, category=category, title=title[:200], message=message,
        link=link, dedupe_key=dedupe_key,
    )
    if external is None:
        external = category in settings.ALERT_EXTERNAL_CATEGORIES
    if external:
        full_link = settings.SITE_BASE_URL + link if link.startswith("/") else link
        template = (
            MessageTemplate.objects.filter(code=category, active=True).first()
            or MessageTemplate.objects.filter(code="default", active=True).first()
        )
        values = dict(
            title=title, message=message, link=full_link,
            user=user.get_full_name() or user.username,
        )
        subject = _render(template.subject, **values) if template else f"[ERP] {title}"
        body = _render(template.body, **values) if template else f"{message}\n{full_link}"
        if user.notify_by_email:
            queue_message(user, "email", subject, body, dedupe_key)
        if user.notify_by_sms:
            queue_message(user, "sms", subject, f"{title}. {message}"[:300], dedupe_key)
    return note


def deliver(message):
    if message.channel == "email":
        send_mail(
            message.subject, message.body, settings.DEFAULT_FROM_EMAIL,
            [message.recipient], fail_silently=False,
        )
        return "sent", ""
    backend = getattr(settings, "SMS_BACKEND", "console")
    if backend == "console":
        return "logged", "No SMS provider is set up, so nothing was sent."
    import_string(backend)(message.recipient, message.body)
    return "sent", ""


def send_queued(limit=200):
    sent = failed = 0
    waiting = OutboundMessage.objects.filter(
        status__in=("queued", "failed"), attempts__lt=5
    ).order_by("created_at")[:limit]
    for message in list(waiting):
        message.attempts += 1
        try:
            status, note = deliver(message)
        except Exception as exc:  # no internet, bad settings, and so on
            message.status = "failed"
            message.error = str(exc)[:250]
            failed += 1
        else:
            message.status = status
            message.error = note
            message.sent_at = timezone.now() if status == "sent" else None
            sent += status == "sent"
        message.save()
    return sent, failed