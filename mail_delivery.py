"""Mail gönderim katmanı — stub simülasyon veya gerçek SMTP (Alibaba DirectMail)."""
from __future__ import annotations

import ssl
import smtplib
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from database import (
    execute,
    fetchone,
    get_mail_setting,
    insert_returning_id,
    iso,
    row_get,
    safe_rollback,
    utcnow,
)


def normalize_from_local(local: str, default: str = "info") -> str:
    """Sadece local part — info@vipileti.com yazılırsa info olur (çift @ önlemi)."""
    loc = (local or "").strip().lower() or default
    if "@" in loc:
        loc = loc.split("@", 1)[0].strip()
    return loc or default


def normalize_mail_domain(domain: str) -> str:
    """Sadece host — info@vipileti.com yazılırsa vipileti.com olur."""
    d = (domain or "").strip().lower()
    if "@" in d:
        d = d.split("@")[-1].strip()
    return d.strip(".")


def _domain_from(conn, domain_id):
    if not domain_id:
        return "noreply@localhost", "Mail"
    row = fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (domain_id,))
    if not row:
        return "noreply@localhost", "Mail"
    row = dict(row)
    local = normalize_from_local(row.get("from_local") or "noreply", default="noreply")
    domain = normalize_mail_domain(row.get("domain") or "localhost") or "localhost"
    name = (row.get("from_name") or domain or "Mail").strip() or "Mail"
    return f"{local}@{domain}", name


def _resolve_domain_smtp_password(row) -> str:
    """Şifreli alan (smtp_password_enc) öncelikli; düz metin sadece eski
    kayıtlar için geriye-uyumluluk fallback'i (yeni kayıtlar artık düz metin
    yazmıyor — bkz. mailing_app.platform_patch_domain)."""
    if not row:
        return ""
    d = dict(row)
    enc = (d.get("smtp_password_enc") or "").strip()
    if enc:
        if enc.startswith("enc:v1:"):
            try:
                from mail_tenant import decrypt_secret

                dec = (decrypt_secret(enc) or "").strip()
                if dec:
                    return dec
            except Exception:
                pass
        else:
            return enc
    plain = (d.get("smtp_password") or "").strip()
    if plain and not plain.startswith("enc:v1:"):
        return plain
    return ""


def _domain_smtp_profile(conn, domain_id):
    """Domaine bağlı aktif SMTP profili (host/port/user/şifre) — yoksa None."""
    if not domain_id:
        return None
    try:
        drow = fetchone(conn, "SELECT smtp_config_id FROM mail_domains WHERE id = ?", (domain_id,))
        cid = row_get(drow, "smtp_config_id") if drow else None
        if not cid:
            return None
        crow = fetchone(conn, "SELECT * FROM mail_smtp_configs WHERE id = ? AND active = 1", (cid,))
    except Exception:
        safe_rollback(conn)
        return None
    if not crow:
        return None
    c = dict(crow)
    password = ""
    enc = (c.get("password_enc") or "").strip()
    if enc:
        try:
            from mail_tenant import decrypt_secret

            password = (decrypt_secret(enc) or "").strip()
        except Exception:
            password = ""
    host = (c.get("host") or "").strip()
    username = (c.get("username") or "").strip().lower()
    if not host or not username or not password:
        return None
    return {
        "host": host,
        "port": int(c.get("port") or 465),
        "username": username,
        "password": password,
        "provider": (c.get("provider") or "generic").strip().lower(),
    }


def _smtp_send(
    *,
    host,
    port,
    user,
    password,
    from_email,
    from_name,
    to_email,
    subject,
    html_body,
    text_body,
    extra_headers=None,
):
    msg = EmailMessage()
    msg["Subject"] = subject or "(konu yok)"
    msg["From"] = formataddr((from_name, from_email))
    msg["To"] = to_email
    msg["Date"] = formatdate(localtime=False, usegmt=True)
    msg["Message-ID"] = make_msgid(domain=from_email.split("@")[-1] if "@" in from_email else "localhost")
    for hk, hv in (extra_headers or {}).items():
        if hv:
            msg[hk] = hv
    text = (text_body or "").strip()
    html = (html_body or "").strip()
    if text:
        msg.set_content(text)
    else:
        msg.set_content("Bu e-postayı HTML destekleyen bir istemcide görüntüleyin.")
    if html:
        msg.add_alternative(html, subtype="html")

    port = int(port or 465)
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30, context=context) as smtp:
            if user:
                smtp.login(user, password or "")
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.ehlo()
            try:
                smtp.starttls(context=context)
                smtp.ehlo()
            except smtplib.SMTPException:
                pass
            if user:
                smtp.login(user, password or "")
            smtp.send_message(msg)
    return (msg["Message-ID"] or "").strip("<>")


def _smtp_login_once(host, port, user, password) -> None:
    port = int(port or 465)
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20, context=context) as smtp:
            smtp.login(user, password or "")
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.ehlo()
            try:
                smtp.starttls(context=context)
                smtp.ehlo()
            except smtplib.SMTPException:
                pass
            smtp.login(user, password or "")


# DirectMail bölge hostları; Ayarlar'daki host her zaman önce denenir.
# Sender adresleri bölgeye özel: başka bölgede tanımsız adres 535 [@ud010301] alır.
_ALI_SMTP_HOSTS = (
    "smtpdm-ap-southeast-1.aliyuncs.com",
    "smtpdm-ap-southeast-1.aliyun.com",
    "smtpdm.aliyun.com",
    "smtpdm-eu-central-1.aliyuncs.com",
    "smtpdm-us-east-1.aliyuncs.com",
)

_ALI_UD_HINTS = {
    "ud010301": "bu bölgede sender tanımlı değil",
    "ud010201": "sender var, SMTP şifresi yanlış",
}


def is_account_unavailable_error(err) -> bool:
    """Alibaba 551 Main account unavailable [@ud010102]."""
    if isinstance(err, smtplib.SMTPResponseException):
        if err.smtp_code == 551:
            return True
        err = err.smtp_error
    if isinstance(err, bytes):
        err = err.decode("utf-8", errors="replace")
    return "main account unavailable" in str(err or "").lower()


def smtp_error_brief(exc) -> str:
    if isinstance(exc, smtplib.SMTPResponseException):
        text = exc.smtp_error
        if isinstance(text, bytes):
            text = text.decode("utf-8", errors="replace")
        brief = f"{exc.smtp_code} {text}".strip()
    else:
        brief = f"{type(exc).__name__}: {exc}".strip()
    for code, meaning in _ALI_UD_HINTS.items():
        if code in brief:
            brief += f" ({meaning})"
            break
    return brief[:160]


def format_host_errors(attempts) -> str:
    return " | ".join(f"{a['host']}: {a['error']}" for a in attempts)


_ACCOUNT_HINT_CACHE = {"at": 0.0, "hint": ""}
_ACCOUNT_HINT_TTL = 300


def account_unavailable_hint(conn) -> str:
    # Kampanyada her alıcı 551 alır; DescAccountSummary'yi alıcı başına çağırma.
    now = time.monotonic()
    if _ACCOUNT_HINT_CACHE["hint"] and now - _ACCOUNT_HINT_CACHE["at"] < _ACCOUNT_HINT_TTL:
        return _ACCOUNT_HINT_CACHE["hint"]
    hint = (
        "551 Main account unavailable: Alibaba sender'ı tanıyor ama o bölgede gönderime "
        "kapalı görüyor. DirectMail konsolu (551 veren host'un bölgesi) → Sender Addresses'ta "
        "adres durumu/SMTP şifresi, Email Domains'te domain durumu, Overview'da Account Status."
    )
    try:
        from mail_alibaba_report import account_status

        st = account_status(conn)
        if st.get("ok"):
            hint += (
                f" API ({st.get('region')}): UserStatus={st.get('user_status')} "
                f"[{st.get('user_status_label')}], seviye={st.get('quota_level')}."
            )
    except Exception as exc:
        print(f"⚠️  alibaba account_status: {exc}")
    _ACCOUNT_HINT_CACHE.update(at=now, hint=hint)
    return hint


def smtp_login_test(conn, *, domain_id=None, override_password=None, override_user=None,
                    override_host=None, override_port=None, probe_hosts=True) -> dict:
    """Ayarlar SMTP login. Birden fazla user/host dener — 535 teşhisi için."""
    cfg_host = (override_host or get_mail_setting(conn, "smtp_host", "") or "").strip()
    port = int((override_port or get_mail_setting(conn, "smtp_port", "465") or "465").strip() or 465)
    settings_user = (override_user or get_mail_setting(conn, "smtp_user", "") or "").strip()
    password = (override_password if override_password is not None
                else (get_mail_setting(conn, "smtp_password", "") or "")).strip()
    from_email, _from_name = _domain_from(conn, domain_id)
    domain_name = from_email.split("@")[-1] if "@" in (from_email or "") else ""

    users = []
    for u in (settings_user, from_email,
              f"info@{domain_name}" if domain_name else "",
              f"noreply@{domain_name}" if domain_name else ""):
        u = (u or "").strip().lower()
        if u and "@" in u and u not in users:
            users.append(u)

    if not password and domain_id:
        drow = fetchone(conn, "SELECT smtp_password, smtp_password_enc FROM mail_domains WHERE id = ?", (domain_id,))
        password = _resolve_domain_smtp_password(drow)

    if not password:
        return {
            "ok": False,
            "error": "SMTP şifre boş — Ayarlar’a DirectMail SMTP şifresini kaydet",
            "users_tried": users,
            "password_len": 0,
        }

    hosts = []
    for h in ((cfg_host,) + (_ALI_SMTP_HOSTS if probe_hosts else ())):
        h = (h or "").strip()
        if h and h not in hosts:
            hosts.append(h)
    if not hosts:
        return {"ok": False, "error": "SMTP host boş", "password_len": len(password)}

    attempts = []
    for host in hosts:
        for user in users:
            try:
                _smtp_login_once(host, port, user, password)
                return {
                    "ok": True,
                    "message": f"SMTP login OK · user={user} @ {host}:{port}",
                    "user": user,
                    "host": host,
                    "port": port,
                    "from_email": from_email,
                    "password_len": len(password),
                    "hint": (
                        f"Çalışan kombinasyon: User={user}, Host={host}. "
                        "Ayarlar’a bunları kaydet; Platform from_local bu user ile aynı olsun."
                    ),
                }
            except Exception as exc:
                attempts.append({
                    "user": user,
                    "host": host,
                    "error": smtp_error_brief(exc),
                    "account_unavailable": is_account_unavailable_error(exc),
                })

    if any(a["account_unavailable"] for a in attempts):
        return {
            "ok": False,
            "error": account_unavailable_hint(conn),
            "password_len": len(password),
            "from_email": from_email,
            "settings_user": settings_user,
            "attempts": attempts[:20],
            "account_unavailable": True,
        }

    return {
        "ok": False,
        "error": "Tüm user/host kombinasyonları 535/fail — şifre veya bölge yanlış",
        "password_len": len(password),
        "from_email": from_email,
        "settings_user": settings_user,
        "attempts": attempts[:12],
        "hint": (
            "1) Alibaba Sender Addresses’te şifreyi hangi adrese set ettin? "
            "Panel User aynısı olmalı (info@ vs noreply@). "
            "2) DirectMail bölgesi SG ise host: smtpdm-ap-southeast-1.aliyuncs.com "
            "3) Şifre setinden sonra ~10 dk bekle."
        ),
    }


def deliver_mail(
    conn,
    *,
    channel,
    to_email,
    subject,
    contact=None,
    campaign_id=None,
    contact_id=None,
    template_id=None,
    domain_id=None,
    to_phone="",
    html_body="",
    text_body="",
    inject_tracking=None,
):
    """Tek mail gönder / simüle et. Dönüş: (send_id, status, error_message)"""
    from mail_ops import inject_ops_footer, is_suppressed, list_unsubscribe_headers

    now = iso(utcnow())
    mode = (get_mail_setting(conn, "provider_mode", "stub") or "stub").strip().lower()
    to_email = (to_email or "").strip().lower()
    if not to_email:
        return None, "failed", "Alıcı e-posta yok"

    # Bozuk adres SMTP'ye çıkmasın. Belirsiz DNS gönderimi kesmez.
    try:
        from mail_scrub import campaign_address_verdict
        verdict = campaign_address_verdict(conn, to_email)
    except Exception as verdict_exc:
        print(f"⚠️  pre-send check: {verdict_exc}")
        verdict = {"ok": True}
    if verdict and not verdict.get("ok"):
        reason = "Temizlik: " + (verdict.get("reason") or "adres uygun değil")
        send_id = insert_returning_id(
            conn,
            """
            INSERT INTO mail_sends (
                channel, campaign_id, contact_id, template_id, domain_id,
                to_email, to_phone, subject, status, provider_msg_id, error,
                opened_at, clicked_at, sent_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel, campaign_id, contact_id, template_id, domain_id,
                (verdict.get("email") or to_email)[:180], to_phone or "", subject or "",
                "failed", "", reason, None, None, None, now,
            ),
        )
        if contact_id and verdict.get("status"):
            try:
                execute(
                    conn,
                    """
                    UPDATE mail_contacts
                    SET verify_status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (verdict.get("status"), now, int(contact_id)),
                )
            except Exception:
                pass
        try:
            conn.commit()
        except Exception:
            safe_rollback(conn)
        return send_id, "failed", reason

    is_tx = (channel or "") == "tx"
    # İşlem maili (şifre / onay) pazarlama engeline takılmaz.
    if not is_tx and is_suppressed(conn, to_email):
        send_id = insert_returning_id(
            conn,
            """
            INSERT INTO mail_sends (
                channel, campaign_id, contact_id, template_id, domain_id,
                to_email, to_phone, subject, status, provider_msg_id, error,
                opened_at, clicked_at, sent_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel, campaign_id, contact_id, template_id, domain_id,
                to_email, to_phone or "", subject or "", "skipped", "",
                    "Suppression / unsubscribed", None, None, None, now,
                ),
            )
        try:
            conn.commit()
        except Exception:
            safe_rollback(conn)
        return send_id, "skipped", "Suppression / unsubscribed"

    # Domain pause / daily_cap
    try:
        from mail_domain_health import domain_is_send_blocked
        blocked, block_reason = domain_is_send_blocked(conn, domain_id)
        if blocked:
            send_id = insert_returning_id(
                conn,
                """
                INSERT INTO mail_sends (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone, subject, status, provider_msg_id, error,
                    opened_at, clicked_at, sent_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone or "", subject or "", "skipped", "",
                    block_reason[:200], None, None, None, now,
                ),
            )
            try:
                conn.commit()
            except Exception:
                safe_rollback(conn)
            return send_id, "skipped", block_reason
    except Exception as exc:
        print(f"⚠️  domain block check: {exc}")

    # Alibaba hesap bazlı günlük kota
    try:
        from mail_account_quota import account_quota_blocks_send
        q_blocked, q_reason = account_quota_blocks_send(conn)
        if q_blocked:
            send_id = insert_returning_id(
                conn,
                """
                INSERT INTO mail_sends (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone, subject, status, provider_msg_id, error,
                    opened_at, clicked_at, sent_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone or "", subject or "", "skipped", "",
                    (q_reason or "Alibaba kota")[:200], None, None, None, now,
                ),
            )
            try:
                conn.commit()
            except Exception:
                safe_rollback(conn)
            return send_id, "skipped", q_reason
    except Exception as exc:
        print(f"⚠️  account quota check: {exc}")

    # Prepaid mail kredisi (global + tenant)
    credit_tenant_id = None
    try:
        if isinstance(contact, dict) and contact.get("tenant_id"):
            credit_tenant_id = int(contact["tenant_id"])
        elif campaign_id:
            crow = fetchone(conn, "SELECT tenant_id FROM mail_campaigns WHERE id = ?", (campaign_id,))
            if crow and row_get(crow, "tenant_id"):
                credit_tenant_id = int(row_get(crow, "tenant_id"))
        from mail_credit import credit_blocks_send
        c_blocked, c_reason = credit_blocks_send(conn, tenant_id=credit_tenant_id)
        if is_tx:
            c_blocked = False
        if c_blocked:
            send_id = insert_returning_id(
                conn,
                """
                INSERT INTO mail_sends (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone, subject, status, provider_msg_id, error,
                    opened_at, clicked_at, sent_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone or "", subject or "", "skipped", "",
                    (c_reason or "Mail kredisi")[:200], None, None, None, now,
                ),
            )
            try:
                conn.commit()
            except Exception:
                safe_rollback(conn)
            return send_id, "skipped", c_reason
    except Exception as exc:
        print(f"⚠️  mail credit check: {exc}")

    send_id = insert_returning_id(
        conn,
        """
        INSERT INTO mail_sends (
            channel, campaign_id, contact_id, template_id, domain_id,
            to_email, to_phone, subject, status, provider_msg_id, error,
            opened_at, clicked_at, sent_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            channel,
            campaign_id,
            contact_id,
            template_id,
            domain_id,
            to_email,
            to_phone or "",
            subject or "",
            "queued",
            "",
            "",
            None,
            None,
            None,
            now,
        ),
    )

    tracked_html = html_body or ""
    tracked_text = text_body or ""
    if inject_tracking:
        try:
            if tracked_html:
                tracked_html = inject_tracking(
                    conn, tracked_html, send_id=send_id, contact_id=contact_id,
                    campaign_id=campaign_id, as_html=True,
                ) or tracked_html
            if tracked_text:
                tracked_text = inject_tracking(
                    conn, tracked_text, send_id=send_id, contact_id=contact_id,
                    campaign_id=campaign_id, as_html=False,
                ) or tracked_text
        except Exception as exc:
            print(f"⚠️  inject_tracking: {exc}")
            # Click insert SAVEPOINT kullanır; yine de txn öldüyse send'i kurtar
            try:
                fetchone(conn, "SELECT 1")
            except Exception:
                safe_rollback(conn)
                send_id = insert_returning_id(
                    conn,
                    """
                    INSERT INTO mail_sends (
                        channel, campaign_id, contact_id, template_id, domain_id,
                        to_email, to_phone, subject, status, provider_msg_id, error,
                        opened_at, clicked_at, sent_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        channel, campaign_id, contact_id, template_id, domain_id,
                        to_email, to_phone or "", subject or "", "queued", "",
                        "", None, None, None, now,
                    ),
                )

    unsub_http = ""
    try:
        if is_tx:
            pass
        elif tracked_html:
            tracked_html, unsub_http = inject_ops_footer(
                conn, tracked_html, send_id=send_id, contact_id=contact_id,
                email=to_email, as_html=True,
            )
        elif tracked_text:
            tracked_text, unsub_http = inject_ops_footer(
                conn, tracked_text, send_id=send_id, contact_id=contact_id,
                email=to_email, as_html=False,
            )
        else:
            tracked_html, unsub_http = inject_ops_footer(
                conn, "<p></p>", send_id=send_id, contact_id=contact_id,
                email=to_email, as_html=True,
            )
    except Exception as exc:
        print(f"⚠️  mail ops footer: {exc}")
        try:
            fetchone(conn, "SELECT 1")
        except Exception:
            safe_rollback(conn)

    if mode != "smtp":
        msg_id = f"stub-{send_id}-{now[-8:]}"
        execute(
            conn,
            """
            UPDATE mail_sends
            SET status = 'simulated', provider_msg_id = ?, sent_at = ?, error = ''
            WHERE id = ?
            """,
            (msg_id, now, send_id),
        )
        try:
            from mail_ops import tag_send_outcome
            tag_send_outcome(conn, contact_id, "simulated", now)
        except Exception:
            pass
        try:
            from mail_credit import consume_credit
            consume_credit(conn, tenant_id=credit_tenant_id, n=1)
        except Exception as cexc:
            print(f"⚠️  credit consume: {cexc}")
        try:
            conn.commit()
        except Exception:
            safe_rollback(conn)
        return send_id, "simulated", ""

    profile = _domain_smtp_profile(conn, domain_id)
    host = (get_mail_setting(conn, "smtp_host", "") or "").strip()
    port = (get_mail_setting(conn, "smtp_port", "465") or "465").strip()
    settings_user = (get_mail_setting(conn, "smtp_user", "") or "").strip()
    settings_password = (get_mail_setting(conn, "smtp_password", "") or "").strip()
    if profile:
        host = profile["host"]
        port = str(profile["port"])
    if not host:
        execute(
            conn,
            "UPDATE mail_sends SET status = 'failed', error = ? WHERE id = ?",
            ("SMTP host tanımlı değil (Ayarlar → Gönderim sağlayıcı).", send_id),
        )
        try:
            from mail_ops import tag_send_outcome
            tag_send_outcome(conn, contact_id, "failed", now)
        except Exception:
            pass
        try:
            conn.commit()
        except Exception:
            safe_rollback(conn)
        return send_id, "failed", "SMTP host tanımlı değil"

    from_email, from_name = _domain_from(conn, domain_id)
    domain_smtp_pw = ""
    if domain_id:
        try:
            drow = fetchone(
                conn,
                "SELECT smtp_password, smtp_password_enc FROM mail_domains WHERE id = ?",
                (domain_id,),
            )
        except Exception:
            safe_rollback(conn)
            drow = fetchone(conn, "SELECT smtp_password FROM mail_domains WHERE id = ?", (domain_id,))
        domain_smtp_pw = _resolve_domain_smtp_password(drow)

    # Alibaba: AUTH user == MAIL FROM.
    # 1) Domain kendi SMTP şifresi → o domainin from'u (çoklu domain)
    # 2) Ayarlar şifresi sadece AYNI adres/domain için (From'u başka domain'e ezme!)
    settings_user = (settings_user or "").strip().lower()
    from_email_l = (from_email or "").strip().lower()
    from_dom = from_email_l.split("@")[-1] if "@" in from_email_l else ""
    settings_dom = settings_user.split("@")[-1] if "@" in settings_user else ""

    if profile:
        user = profile["username"]
        password = profile["password"]
        # Alibaba ve çoğu sağlayıcı AUTH user == MAIL FROM ister
        from_email = user if "@" in user else from_email_l
        from_email_l = from_email.lower()
        auth_source = "profile"
    elif domain_smtp_pw:
        user = from_email_l
        password = domain_smtp_pw
        from_email = from_email_l
        auth_source = "domain"
    elif settings_password and settings_user and settings_user == from_email_l:
        user = settings_user
        password = settings_password
        from_email = settings_user
        auth_source = "settings"
    elif settings_password and settings_dom and settings_dom == from_dom:
        # Aynı domain, farklı local (info vs noreply) — From kampanya domaininden kalsın
        user = from_email_l
        password = settings_password
        auth_source = "settings-same-domain"
    elif settings_password and settings_user:
        # Eskiden From'u vipozelileti'ye kilitliyorduk — diğer domainler kayboluyordu.
        err = (
            f"Bu kampanya {from_email_l} göndermeli ama Ayarlar SMTP "
            f"sadece {settings_user} için. Alibaba’da {from_email_l} için "
            f"SMTP şifresi set et → Platform → bu domain Düzenle → şifreyi kaydet."
        )
        execute(conn, "UPDATE mail_sends SET status = 'failed', error = ? WHERE id = ?", (err, send_id))
        try:
            from mail_ops import tag_send_outcome
            tag_send_outcome(conn, contact_id, "failed", now)
        except Exception:
            pass
        try:
            conn.commit()
        except Exception:
            safe_rollback(conn)
        return send_id, "failed", err
    else:
        user = from_email_l or settings_user
        password = ""
        auth_source = "none"

    if not password:
        err = (
            f"SMTP şifresi yok ({from_email_l}). Platform → domain Düzenle → "
            "DirectMail SMTP şifresini kaydet (her domain ayrı)."
        )
        execute(conn, "UPDATE mail_sends SET status = 'failed', error = ? WHERE id = ?", (err, send_id))
        try:
            from mail_ops import tag_send_outcome
            tag_send_outcome(conn, contact_id, "failed", now)
        except Exception:
            pass
        try:
            conn.commit()
        except Exception:
            safe_rollback(conn)
        return send_id, "failed", err

    extra = list_unsubscribe_headers(unsub_http) if unsub_http else None

    # SMTP 15s+ sürebilir — idle_in_transaction_session_timeout txn'i öldürmesin
    try:
        conn.commit()
    except Exception:
        safe_rollback(conn)

    # Yanlış bölge host’u 535 verebiliyor — sırayla dene
    host_list = []
    # Alibaba dışı profilde şifreyi Alibaba hostlarına deneme
    fallback_hosts = () if (profile and profile["provider"] != "alibaba") else _ALI_SMTP_HOSTS
    for h in (host,) + fallback_hosts:
        h = (h or "").strip()
        if h and h not in host_list:
            host_list.append(h)

    attempts = []
    for try_host in host_list:
        try:
            msg_id = _smtp_send(
                host=try_host,
                port=port,
                user=user,
                password=password,
                from_email=from_email,
                from_name=from_name,
                to_email=to_email,
                subject=subject,
                html_body=tracked_html,
                text_body=tracked_text,
                extra_headers=extra,
            )
            if try_host != host:
                try:
                    from database import upsert_mail_setting
                    upsert_mail_setting(conn, "smtp_host", try_host)
                except Exception:
                    pass
            execute(
                conn,
                """
                UPDATE mail_sends
                SET status = 'sent', provider_msg_id = ?, sent_at = ?, error = ''
                WHERE id = ?
                """,
                (msg_id or "", now, send_id),
            )
            try:
                from mail_ops import tag_send_outcome
                tag_send_outcome(conn, contact_id, "sent", now)
            except Exception:
                pass
            try:
                from mail_credit import consume_credit
                consume_credit(conn, tenant_id=credit_tenant_id, n=1)
            except Exception as cexc:
                print(f"⚠️  credit consume: {cexc}")
            # SMTP fiilen gönderildi (harici, geri alınamaz). Commit düşerse
            # kayıt queued kalır; retry ile yazmayı dene, yine olmazsa worker
            # recipient-sent heal düzeltecek (çift SMTP yok).
            persisted = False
            for attempt in range(3):
                try:
                    conn.commit()
                    persisted = True
                    break
                except Exception as persist_exc:
                    print(
                        f"⚠️  SMTP sent persist retry {attempt + 1}/3 "
                        f"send_id={send_id}: {persist_exc}"
                    )
                    safe_rollback(conn)
                    try:
                        execute(
                            conn,
                            """
                            UPDATE mail_sends
                            SET status = 'sent', provider_msg_id = ?, sent_at = ?, error = ''
                            WHERE id = ?
                            """,
                            (msg_id or "", now, send_id),
                        )
                        try:
                            from mail_ops import tag_send_outcome
                            tag_send_outcome(conn, contact_id, "sent", now)
                        except Exception:
                            pass
                        try:
                            from mail_credit import consume_credit
                            consume_credit(conn, tenant_id=credit_tenant_id, n=1)
                        except Exception:
                            pass
                    except Exception as rewrite_exc:
                        print(f"⚠️  SMTP sent rewrite send_id={send_id}: {rewrite_exc}")
            if not persisted:
                print(
                    f"⚠️  SMTP sent ama mail_sends queued kalabilir send_id={send_id}"
                )
            return send_id, "sent", ""
        except Exception as exc:
            # Yanlış bölge host'u 535, başka bölgedeki aynı adres 551 verebilir;
            # her hatada sonraki host'a geç, hepsini raporla.
            attempts.append({
                "host": try_host,
                "error": smtp_error_brief(exc) or "SMTP gönderim hatası",
                "account_unavailable": is_account_unavailable_error(exc),
            })
            continue

    err = format_host_errors(attempts)
    if any(a["account_unavailable"] for a in attempts):
        err = f"{err} — {account_unavailable_hint(conn)}"
    err = f"{err} [auth={auth_source}; user={user}; hosts_tried={len(attempts)}]"
    execute(
        conn,
        """
        UPDATE mail_sends
        SET status = 'failed', error = ?, provider_msg_id = ''
        WHERE id = ?
        """,
        (err, send_id),
    )
    try:
        from mail_ops import tag_send_outcome
        tag_send_outcome(conn, contact_id, "failed", now)
    except Exception:
        pass
    try:
        conn.commit()
    except Exception:
        safe_rollback(conn)
    return send_id, "failed", err
