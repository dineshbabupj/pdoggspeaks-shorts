"""Failure alerts: Telegram bot and/or email (SMTP). Silent no-op when unconfigured."""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Any

import requests

log = logging.getLogger("shorts_auto.alerts")


def _env(cfg: Any, key: str, default: str = "") -> str:
    name = cfg.get(key) if cfg else None
    return os.environ.get(str(name), default) if name else default


def send_telegram(cfg: Any, text: str, timeout: int = 15) -> bool:
    token = _env(cfg, "telegram_token_env")
    chat_id = _env(cfg, "telegram_chat_env")
    if not token or not chat_id:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
            timeout=timeout,
        )
        if resp.status_code >= 400:
            log.warning("Telegram alert failed: HTTP %s %s", resp.status_code, resp.text[:200])
            return False
        return True
    except Exception as exc:
        log.warning("Telegram alert error: %s", exc)
        return False


def send_email(cfg: Any, subject: str, text: str, timeout: int = 20) -> bool:
    host = _env(cfg, "smtp_host_env")
    port = int(_env(cfg, "smtp_port_env", "587") or 587)
    user = _env(cfg, "smtp_user_env")
    password = _env(cfg, "smtp_pass_env")
    to_addr = _env(cfg, "email_to_env")
    if not (host and user and password and to_addr):
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = subject[:180]
        msg["From"] = user
        msg["To"] = to_addr
        msg.set_content(text)
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=timeout) as smtp:
                smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as smtp:
                try:
                    smtp.starttls()
                except Exception:
                    pass
                smtp.login(user, password)
                smtp.send_message(msg)
        return True
    except Exception as exc:
        log.warning("Email alert error: %s", exc)
        return False


def send_alert(app_cfg: Any, subject: str, text: str) -> bool:
    """Try Telegram, then email. Never raises. Returns True if anything was sent."""
    cfg = getattr(app_cfg, "alerts", {}) or {}
    body = f"[shorts-auto] {subject}\n\n{text}"
    sent = send_telegram(cfg, body)
    if not sent:
        sent = send_email(cfg, f"[shorts-auto] {subject}", text)
    if not sent:
        log.info("Alert not sent (no Telegram/SMTP secrets configured): %s", subject)
    return sent
