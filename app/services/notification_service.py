import os
import logging

import requests

logger = logging.getLogger(__name__)


def send_whatsapp(phone: str, message: str):
    """Optional WhatsApp channel — disabled unless FONNTE_API_KEY is set.

    Email is the active notification channel for this deployment.
    """
    api_key = os.getenv("FONNTE_API_KEY")
    if not api_key or not phone:
        logger.debug("WhatsApp channel not configured, skipping")
        return False
    try:
        response = requests.post(
            "https://api.fonnte.com/send",
            json={"target": phone, "message": message},
            headers={"Authorization": api_key},
            timeout=10,
        )
        response.raise_for_status()
        return response.json().get("status") is True
    except Exception as e:
        logger.error(f"Fonnte send failed: {e}")
        return False


def send_email(to_email: str, subject: str, body_html: str, text: str | None = None,
               important: bool = False):
    """Send one HTML mail through **the one sender**. Returns True on success.

    This used to open its own `smtplib` connection with its own `From`/`Reply-To`, a
    second implementation of everything `app/services/smtp_settings.py` decides: the
    credential resolver, the alias names an app password may arrive under, the display
    name, and the reply address. Two clients is two answers to one question, and only
    one of them was getting the fixes. So it delegates, and `text` is the plain-text
    alternative that rides along in the same `multipart/alternative`.
    """
    from app.services import smtp_settings

    ok, error = smtp_settings.send(to_email, subject, body_html, html=True, text=text,
                                   important=important)
    if not ok:
        logger.warning("Email to %s not sent: %s", to_email, error or "not configured")
    return bool(ok)


def notify_new_registration(*, school_name: str, npsn: str, review_path: str):
    from app.services import email_bodies

    review_url = f"{email_bodies.BRAND_URL}{review_path}"
    inbox = os.getenv("REGISTRATION_NOTIFY_EMAIL", "scangrade9@gmail.com").strip()
    phone = os.getenv("REGISTRATION_NOTIFY_WHATSAPP", "").strip()
    try:
        if inbox:
            mail = email_bodies.registration_for_review(
                school_name=school_name, npsn=npsn, review_url=review_url,
            )
            send_email(inbox, mail["subject"], mail["html"], text=mail["text"], important=True)
    finally:
        if phone and not send_whatsapp(
            phone, f"ScanGrade: Pendaftaran sekolah baru\n{school_name}\nNPSN: {npsn}\nTinjau: {review_url}",
        ):
            logger.warning("WhatsApp registration alert was not accepted by the gateway")


def notify_approval(email: str, phone: str, school_name: str, code: str, expires_at_str: str,
                    name: str = "Bapak/Ibu Admin Sekolah"):
    """Send approval notification via email and WhatsApp.

    The body comes from `app/services/email_bodies.py` like every other user-facing
    mail: bilingual, escaped (a school name is typed into a registration form), and
    with a plain-text half so a client that refuses HTML still reads the code.
    """
    from app.services import email_bodies

    mail = email_bodies.activation_code(name=name, school_name=school_name, code=code,
                                        expires_at=expires_at_str)
    sent = send_email(email, mail["subject"], mail["html"], text=mail["text"],
                      important=True)
    if not sent:
        logger.warning("Activation code for %s could not be emailed; code=%s", email, code)

    wa_msg = (
        f"*Aktivasi Akun ScanGrade*\n\n"
        f"Sekolah *{school_name}* telah disetujui!\n\n"
        f"Kode Aktivasi Anda: *{code}*\n"
        f"Berlaku hingga: {expires_at_str}\n\n"
        f"Aktivasi sekarang: {os.getenv('APP_URL', 'http://localhost:5000')}/auth/activate"
    )
    if phone:
        send_whatsapp(phone, wa_msg)
