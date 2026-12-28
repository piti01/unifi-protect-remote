"""E-mail alerts: which problems exist, and telling people once instead of every minute."""

from __future__ import annotations

import asyncio
import base64
import logging
import smtplib
import ssl
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .backup import Worker
from .config import Config, Smtp
from .i18n import msg, translate
from .store import Store

log = logging.getLogger(__name__)

REMIND = 86400  # repeat an unresolved alert once a day
GRACE = 900  # after a start, give the backlog time before complaining about missing videos

TITLES = {
    "offline": "Connection to UniFi Protect lost",
    "no_video": "No new recordings",
    "failed": "Recordings could not be fetched",
    "low_space": "Storage space is running low",
    "storage": "Recordings cannot be stored",
}
EXPLANATIONS = {
    "no_video": "Either nothing happened in front of the cameras, or recording or the backup is broken.",
    "failed": "The console did not deliver them, even after several attempts. The status can start another one.",
    "low_space": "Recordings are still being backed up. The backup stops when the storage is full.",
}
HIDDEN_BY = {"no_video": "offline", "low_space": "storage"}  # one cause, one mail


def send_mail(smtp: Smtp, to: list[str], subject: str, body: str) -> None:
    """Blocking; raises OSError or smtplib.SMTPException."""
    msg = EmailMessage()
    msg["From"] = smtp.sender or smtp.username
    msg["To"] = ", ".join(to)
    msg["Subject"] = " ".join(subject.split())
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=msg["From"].rsplit("@", 1)[-1].strip("> ") or None)
    msg.set_content(body)
    tls = ssl.create_default_context()
    if smtp.security == "tls":
        server: smtplib.SMTP = smtplib.SMTP_SSL(smtp.host, smtp.port, timeout=30, context=tls)
    else:
        server = smtplib.SMTP(smtp.host, smtp.port, timeout=30)
    with server:
        if smtp.security == "starttls":
            server.starttls(context=tls)
        if smtp.username:
            _login(server, smtp)
        server.send_message(msg)


def _login(server: smtplib.SMTP, smtp: Smtp) -> None:
    if (smtp.username + smtp.password).isascii():
        server.login(smtp.username, smtp.password)
        return
    # smtplib refuses other characters, although RFC 4616 wants them as UTF-8.
    server.ehlo_or_helo_if_needed()
    secret = base64.b64encode(f"\0{smtp.username}\0{smtp.password}".encode()).decode()
    code, answer = server.docmd("AUTH", " ".join(("PLAIN", secret)))
    if code != 235:
        raise smtplib.SMTPAuthenticationError(code, answer)


def problems(worker: Worker, store: Store, started: float, storage: str, free: float = 100) -> dict[str, str]:
    """Current problems of one console as kind -> explanation. `free` is the free storage space in percent."""
    inst, now, found = worker.inst, time.time(), {}
    if storage or worker.storage_error:
        found["storage"] = storage or worker.storage_error
    elif limit := inst.alerts.low_space_percent:
        # New recordings and the clean-up move the free space around the limit. Without a margin, each time is a mail.
        margin = 1 if store.get(worker.key("alert:low_space")) else 0
        if free <= limit + margin:
            found["low_space"] = msg(
                "Free storage space: {free}%. The alert is set to {limit}%.", free=f"{free:.0f}", limit=f"{limit:g}"
            )

    contact = float(store.get(worker.key("contact"), "0"))
    # Time during which this program was not running does not count as an outage of the console.
    if inst.alerts.offline_minutes and now - max(contact, started) > inst.alerts.offline_minutes * 60:
        last = _when(contact) if contact else "never"
        if worker.error:
            found["offline"] = msg("Last contact: {when}. {reason}", when=last, reason=worker.error)
        else:
            found["offline"] = msg("Last contact: {when}.", when=last)

    count, names = store.failing(inst.id)
    if count:  # other cameras may still deliver, so nothing else would tell
        found["failed"] = msg("Number of recordings: {n}. Cameras: {names}.", n=count, names=names)

    since = store.newest(inst.id, deleted=True) or float(store.get(worker.key("since"), "0"))
    if not since:
        store.set(worker.key("since"), now)
    elif (
        inst.alerts.no_video_hours
        and "offline" not in found
        and now - started > GRACE
        and now - since > inst.alerts.no_video_hours * 3600
    ):
        found["no_video"] = msg("The newest recording ends at {when}.", when=_when(since))
    return found


async def notify(worker: Worker, store: Store, cfg: Config, found: dict[str, str]) -> None:
    """Mail new, still unresolved and resolved problems. A mail that fails is tried again next time."""
    inst, smtp, now = worker.inst, cfg.smtp, time.time()
    if not (smtp.host and inst.alerts.to):
        return
    for kind, title in TITLES.items():
        key = worker.key(f"alert:{kind}")
        if kind not in inst.alerts.send:
            store.unset(key)
            continue
        if HIDDEN_BY.get(kind) in found:
            continue  # we cannot tell whether it is resolved
        sent = float(store.get(key, "0"))
        if kind in found and now - sent > REMIND:
            subject, lines = title, [title, "", found[kind], ""]
            lines += [EXPLANATIONS.get(kind, "Recordings of this console are currently NOT being backed up.")]
        elif kind not in found and sent:
            subject = msg("Resolved: {reason}", reason=title)
            lines = [subject]
        else:
            continue
        lines += [
            "",
            msg("Console: {name} ({host})", name=inst.name, host=inst.host),
            msg("Time: {when}", when=_when(now)),
            "",
        ]
        subject = f"[{inst.name}] {translate(subject, cfg.language)}"
        body = "\n".join(translate(line, cfg.language) if line else "" for line in lines)
        try:
            await asyncio.to_thread(send_mail, smtp, inst.alerts.to, subject, body)
        except (OSError, ValueError, smtplib.SMTPException) as err:  # ValueError: a name or address it cannot send
            log.error("[%s] cannot send e-mail: %s", inst.id, err)
            store.set("mail_error", err)
            return
        store.unset("mail_error")
        log.info("[%s] mailed: %s", inst.id, subject)
        if kind in found:
            store.set(key, now)
        else:
            store.unset(key)


def _when(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).astimezone().strftime("%Y-%m-%d %H:%M %Z")
