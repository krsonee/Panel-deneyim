"""İşlem mailleri — hoş geldin, üyelik onayı, şifre sıfırlama, şifre değişti.

Kampanya kuyruğundan ayrıdır. Site X-Tx-Key ile tek adres çağırır.
Günlük toplu tavan bu mailleri kesmez. Hesap kotası ve bozuk adres kontrolü durur.
"""
from __future__ import annotations

import html
import secrets
from datetime import timedelta

from database import (
    execute,
    fetchall,
    fetchone,
    get_mail_setting,
    iso,
    upsert_mail_setting,
    utcnow,
)

TX_KEY_SETTING = "tx_api_key"
TX_CHANNEL = "tx"
TX_HOUR_LIMIT = 6
TX_DAY_LIMIT = 15
# OTP kendi tavanı. Toplu ısının 100→20.000 rampasına girmez.
TX_DAILY_CAP = 2000

TX_TYPES = (
    {
        "key": "welcome",
        "title": "Hoş geldin",
        "needs": "name, isteğe bağlı link",
        "subject": "Hoş geldin {{name}}",
        "html": """
<div style="font-family:Arial,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;">
  <div style="max-width:480px;margin:0 auto;background:#1e293b;border-radius:12px;padding:28px;">
    <h1 style="margin:0 0 12px;font-size:22px;">Hoş geldin {{name}}</h1>
    <p style="line-height:1.5;margin:0 0 16px;">Hesabın hazır. Giriş yapmak için aşağıdaki bağlantıyı kullan.</p>
    <p style="margin:0 0 8px;"><a href="{{link}}" style="color:#93c5fd;">{{link}}</a></p>
    <p style="color:#94a3b8;font-size:13px;margin:20px 0 0;">Bu maili sen istemediysen yok sayabilirsin.</p>
  </div>
</div>
""".strip(),
    },
    {
        "key": "verify",
        "title": "Üyelik onayı",
        "needs": "code veya link",
        "subject": "Üyelik onay kodun",
        "html": """
<div style="font-family:Arial,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;">
  <div style="max-width:480px;margin:0 auto;background:#1e293b;border-radius:12px;padding:28px;">
    <h1 style="margin:0 0 12px;font-size:22px;">Üyeliğini onayla</h1>
    <p style="line-height:1.5;margin:0 0 16px;">Merhaba {{name}}, hesabını açmak için kodu gir.</p>
    <p style="font-size:32px;letter-spacing:6px;font-weight:700;margin:0 0 16px;">{{code}}</p>
    <p style="margin:0;"><a href="{{link}}" style="color:#93c5fd;">{{link}}</a></p>
    <p style="color:#94a3b8;font-size:13px;margin:20px 0 0;">Kodu kimseyle paylaşma.</p>
  </div>
</div>
""".strip(),
    },
    {
        "key": "reset",
        "title": "Şifremi unuttum",
        "needs": "link veya code",
        "subject": "Şifre sıfırlama",
        "html": """
<div style="font-family:Arial,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;">
  <div style="max-width:480px;margin:0 auto;background:#1e293b;border-radius:12px;padding:28px;">
    <h1 style="margin:0 0 12px;font-size:22px;">Şifreni sıfırla</h1>
    <p style="line-height:1.5;margin:0 0 16px;">Merhaba {{name}}, yeni şifre için bağlantıya tıkla. Kod istendiyse aşağıdakini gir.</p>
    <p style="font-size:28px;letter-spacing:4px;font-weight:700;margin:0 0 16px;">{{code}}</p>
    <p style="margin:0;"><a href="{{link}}" style="color:#93c5fd;">{{link}}</a></p>
    <p style="color:#94a3b8;font-size:13px;margin:20px 0 0;">Bu isteği sen yapmadıysan şifren değişmez.</p>
  </div>
</div>
""".strip(),
    },
    {
        "key": "password_changed",
        "title": "Şifre değişti",
        "needs": "name",
        "subject": "Şifren değiştirildi",
        "html": """
<div style="font-family:Arial,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;">
  <div style="max-width:480px;margin:0 auto;background:#1e293b;border-radius:12px;padding:28px;">
    <h1 style="margin:0 0 12px;font-size:22px;">Şifren değişti</h1>
    <p style="line-height:1.5;margin:0;">Merhaba {{name}}, hesabının şifresi az önce güncellendi. Bunu sen yapmadıysan hemen yeni bir sıfırlama iste.</p>
  </div>
</div>
""".strip(),
    },
)


def ensure_tx_schema(conn) -> None:
    execute(
        conn,
        """
        CREATE TABLE IF NOT EXISTS mail_tx_templates (
            type_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT '',
            html_body TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
        """,
    )
    now = iso(utcnow())
    for spec in TX_TYPES:
        row = fetchone(
            conn,
            "SELECT type_key FROM mail_tx_templates WHERE type_key = ?",
            (spec["key"],),
        )
        if row:
            continue
        execute(
            conn,
            """
            INSERT INTO mail_tx_templates (type_key, title, subject, html_body, active, updated_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (spec["key"], spec["title"], spec["subject"], spec["html"], now),
        )
    if not (get_mail_setting(conn, TX_KEY_SETTING, "") or "").strip():
        upsert_mail_setting(conn, TX_KEY_SETTING, secrets.token_urlsafe(24))


def rotate_tx_key(conn) -> str:
    ensure_tx_schema(conn)
    key = secrets.token_urlsafe(24)
    upsert_mail_setting(conn, TX_KEY_SETTING, key)
    return key


def tx_key(conn) -> str:
    ensure_tx_schema(conn)
    return (get_mail_setting(conn, TX_KEY_SETTING, "") or "").strip()


def list_templates(conn) -> list[dict]:
    ensure_tx_schema(conn)
    rows = fetchall(
        conn,
        "SELECT type_key, title, subject, html_body, active, updated_at FROM mail_tx_templates ORDER BY type_key",
    ) or []
    by = {r["type_key"]: dict(r) for r in rows}
    out = []
    for spec in TX_TYPES:
        row = by.get(spec["key"]) or {}
        out.append({
            "key": spec["key"],
            "title": row.get("title") or spec["title"],
            "needs": spec["needs"],
            "subject": row.get("subject") or spec["subject"],
            "html_body": row.get("html_body") or spec["html"],
            "active": int(row.get("active") if row.get("active") is not None else 1),
            "updated_at": row.get("updated_at") or "",
        })
    return out


def save_template(conn, type_key: str, subject: str, html_body: str, active: bool) -> None:
    ensure_tx_schema(conn)
    if type_key not in {s["key"] for s in TX_TYPES}:
        raise ValueError("Bilinmeyen mail türü.")
    title = next(s["title"] for s in TX_TYPES if s["key"] == type_key)
    execute(
        conn,
        """
        UPDATE mail_tx_templates
        SET title = ?, subject = ?, html_body = ?, active = ?, updated_at = ?
        WHERE type_key = ?
        """,
        (title, (subject or "")[:200], html_body or "", 1 if active else 0, iso(utcnow()), type_key),
    )


def recent_sends(conn, limit: int = 20) -> list[dict]:
    rows = fetchall(
        conn,
        """
        SELECT id, to_email, subject, status, error, created_at
        FROM mail_sends
        WHERE channel = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (TX_CHANNEL, int(limit)),
    ) or []
    return [dict(r) for r in rows]


def _esc(value: str, limit: int = 200) -> str:
    return html.escape((value or "").replace("\r", " ").replace("\n", " ")[:limit], quote=True)


def _safe_link(url: str) -> str:
    raw = (url or "").strip()
    if raw.startswith("https://") or raw.startswith("http://"):
        return html.escape(raw[:500], quote=True)
    return ""


def _fill(text: str, fields: dict) -> str:
    out = text or ""
    for key, value in fields.items():
        out = out.replace("{{" + key + "}}", value)
        out = out.replace("{{ " + key + " }}", value)
    return out


def _pick_domain_id(conn) -> int | None:
    """Sadece purpose=tx. Toplu domaine asla düşmez."""
    row = fetchone(
        conn,
        """
        SELECT id FROM mail_domains
        WHERE smtp_config_id IS NOT NULL
          AND LOWER(COALESCE(purpose, 'bulk')) = 'tx'
          AND LOWER(COALESCE(status, '')) = 'active'
          AND LOWER(COALESCE(warm_status, '')) NOT IN ('paused', 'burned')
        ORDER BY id ASC
        LIMIT 1
        """,
    )
    if not row:
        return None
    return int(row["id"])


def _too_many(conn, email: str) -> str | None:
    now = utcnow()
    hour_ago = iso(now - timedelta(hours=1))
    day_ago = iso(now - timedelta(days=1))
    def _count(since):
        row = fetchone(
            conn,
            """
            SELECT COUNT(*) AS n FROM mail_sends
            WHERE channel = ? AND LOWER(to_email) = ? AND created_at >= ?
            """,
            (TX_CHANNEL, email, since),
        )
        if not row:
            return 0
        data = dict(row)
        return int(data.get("n") or 0)

    if _count(hour_ago) >= TX_HOUR_LIMIT:
        return "Bu adrese saatte en fazla 6 işlem maili gider."
    if _count(day_ago) >= TX_DAY_LIMIT:
        return "Bu adrese günde en fazla 15 işlem maili gider."
    return None


def send_transactional(
    conn,
    *,
    type_key: str,
    to_email: str,
    name: str = "",
    code: str = "",
    link: str = "",
) -> dict:
    """Tek işlem maili. Dönüş: {ok, status, error, send_id}."""
    from mail_delivery import deliver_mail

    ensure_tx_schema(conn)
    spec = next((s for s in TX_TYPES if s["key"] == type_key), None)
    if not spec:
        return {"ok": False, "error": "Tür welcome, verify, reset veya password_changed olmalı."}
    row = fetchone(
        conn,
        "SELECT subject, html_body, active FROM mail_tx_templates WHERE type_key = ?",
        (type_key,),
    )
    if not row or not int(row["active"] or 0):
        return {"ok": False, "error": "Bu işlem maili kapalı."}
    to_email = (to_email or "").strip().lower()
    if not to_email or "@" not in to_email:
        return {"ok": False, "error": "Geçerli bir alıcı yaz."}
    safe_link = _safe_link(link)
    safe_code = _esc(code, 32)
    if type_key == "verify" and not safe_code and not safe_link:
        return {"ok": False, "error": "Onay için code veya link gerekli."}
    if type_key == "reset" and not safe_code and not safe_link:
        return {"ok": False, "error": "Sıfırlama için link veya code gerekli."}
    limited = _too_many(conn, to_email)
    if limited:
        return {"ok": False, "error": limited}
    domain_id = _pick_domain_id(conn)
    if not domain_id:
        return {"ok": False, "error": "OTP domaini yok. Domain eklerken türü OTP seç. Toplu domain kullanılmaz."}
    fields = {
        "name": _esc(name or "Üye", 80) or "Üye",
        "email": _esc(to_email, 180),
        "code": safe_code,
        "link": safe_link,
    }
    subject = _fill(row["subject"] or spec["subject"], fields).replace("\n", " ")[:180]
    html_body = _fill(row["html_body"] or spec["html"], fields)
    send_id, status, err = deliver_mail(
        conn,
        channel=TX_CHANNEL,
        to_email=to_email,
        subject=subject,
        contact={"name": name or "", "email": to_email},
        domain_id=domain_id,
        html_body=html_body,
        text_body="",
        inject_tracking=None,
    )
    ok = status in ("sent", "simulated", "queued")
    return {
        "ok": ok,
        "status": status,
        "error": err or "",
        "send_id": send_id,
        "type": type_key,
    }
