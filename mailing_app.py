"""Mikromail — standalone mailing product (multi-tenant, domain pool).

Run: gunicorn mailing_app:app
Env: DATABASE_URL, SECRET_KEY, MAILING_SECRET_KEY, PUBLIC_BASE_URL,
     MAILING_SUPERADMIN_USER / MAILING_SUPERADMIN_PASSWORD
"""
from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import timedelta
from functools import wraps

from flask import Flask, g, jsonify, redirect, render_template, request, session
from werkzeug.security import check_password_hash

import totp
from database import (
    execute,
    fetchall,
    fetchone,
    get_db,
    init_mailing_schema,
    iso,
    migrate_smartico,
    scalar,
    utcnow,
)
from mail_tenant import (
    allocate_domain,
    create_tenant,
    create_tenant_user,
    current_tenant_id,
    deallocate_domain,
    decrypt_secret,
    delete_tenant_user,
    encrypt_secret,
    ensure_tenant_schema,
    get_data_visible_from,
    init_mail_tenant_layer,
    list_allocated_domains,
    list_tenant_users,
    normalize_slug,
    purge_tenant_member,
    require_mail_login,
    require_superadmin,
    ROOF_ADMIN_ROLES,
    role_label,
    reset_tenant_user_totp,
    set_data_visible_from,
    set_tenant_member_active,
    set_tenant_member_password,
    set_tenant_user_password,
    tenant_active,
    update_tenant_user,
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.environ.get("MAILING_SECRET_KEY") or "dev-mikromail"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_ENV") == "production" or bool(
    os.environ.get("RENDER")
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=31)
app.config["SESSION_COOKIE_NAME"] = "mikromail_session"


def _login_rate_ok(username: str) -> bool:
    # Simple in-memory throttle per process
    from time import time

    bucket = getattr(app, "_mail_login_hits", None)
    if bucket is None:
        app._mail_login_hits = {}
        bucket = app._mail_login_hits
    key = (request.remote_addr or "?") + "|" + (username or "")
    now = time()
    hits = [t for t in bucket.get(key, []) if now - t < 300]
    if len(hits) >= 20:
        bucket[key] = hits
        return False
    hits.append(now)
    bucket[key] = hits
    return True


def _platform_actor() -> str:
    """Superadmin platform aksiyonlarını mail_audit_log'a yazan çağrılarda
    'kim yaptı' — session'daki görünen ad/username."""
    return (
        session.get("mail_display_name")
        or session.get("mail_username")
        or request.headers.get("X-Admin-User")
        or "superadmin"
    )


def _platform_audit(action: str, detail: str = "") -> None:
    """Tenant/domain/kredi/kota gibi hassas superadmin aksiyonları için audit
    log — önceden bu aksiyonların hiçbiri mail_audit_log'a yazılmıyordu, 'kim
    ne yaptı' izlenemiyordu."""
    try:
        from mail_ops import audit
        with closing(get_db()) as _c:
            audit(_c, _platform_actor(), action, detail)
            _c.commit()
    except Exception as exc:
        print(f"⚠️  platform audit log: {exc}")


@app.get("/health")
def health():
    return jsonify({"ok": True, "service": "mikromail"})


@app.get("/")
def root():
    if session.get("mail_logged_in"):
        return redirect("/app")
    return redirect("/login")


@app.get("/login")
def login_page():
    if session.get("mail_logged_in"):
        return redirect("/app")
    return render_template("mailing_login.html")


def _grant_tenant_session(user) -> None:
    """Şifre değişikliği + 2FA adımlarının HEPSİ tamamlandıktan sonra tam
    oturumu açar. Bundan önce sadece 'pending' (kısıtlı) session vardır —
    require_mail_login bunu 'giriş yapılmamış' sayar, hiçbir /api/mailing/*
    rotasına erişim vermez."""
    try:
        perms = json.loads(user["permissions"] or "[]")
    except Exception:
        perms = ["module.mailing"]
    tenant_id = int(user["tenant_id"])
    session.clear()
    session.permanent = True
    session["mail_logged_in"] = True
    session["mail_is_superadmin"] = False
    session["mail_username"] = user["username"]
    session["mail_display_name"] = user["display_name"] or user["username"]
    session["mail_tenant_id"] = tenant_id
    session["mail_user_id"] = int(user["id"])
    session["mail_permissions"] = perms
    session["mail_role"] = user["role"]


def _tenant_login_step_payload(conn, user, tenant_id: int, account_label: str) -> dict:
    """Şifre doğrulandıktan (veya önceki adım tamamlandıktan) SONRA kalan
    adımı belirler: zorunlu şifre değişikliği → zorunlu 2FA kurulumu/kodu.
    Tam oturum SADECE api_totp_verify içinde açılır — bu fonksiyon hiçbir
    zaman doğrudan giriş vermez, hep bir 'step' döner. Pending session'ı
    burada (yeniden) yazar ki sayfa yenilense de akış kaybolmasın."""
    session["mail_pending_user_id"] = int(user["id"])
    session["mail_pending_tenant_id"] = int(tenant_id)
    if bool(int(user["must_change_password"] or 0)):
        return {"ok": False, "step": "change_password"}
    if not bool(int(user["totp_enabled"] or 0)):
        secret = (user["totp_secret"] or "").strip()
        if not secret:
            secret = totp.generate_secret()
            execute(conn, "UPDATE mail_tenant_users SET totp_secret = ? WHERE id = ?", (secret, user["id"]))
            conn.commit()
        uri = totp.build_otpauth_uri(secret, account_label)
        return {
            "ok": False, "step": "totp_setup",
            "secret": secret, "otpauth_uri": uri, "qr_svg": totp.qr_svg_data_uri(uri),
        }
    return {"ok": False, "step": "totp_code"}


@app.post("/api/mail-auth/login")
def api_login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    if not username or not password:
        return jsonify({"error": "Kullanıcı ve şifre gerekli."}), 400
    if not _login_rate_ok(username):
        return jsonify({"error": "Çok fazla deneme. 5 dk bekleyin."}), 429
    with closing(get_db()) as conn:
        ensure_tenant_schema(conn)
        sa = fetchone(
            conn,
            "SELECT * FROM mail_superadmins WHERE LOWER(username) = ? AND active = 1",
            (username,),
        )
        if sa and check_password_hash(sa["password_hash"], password):
            # Süper adminin KENDİ hesabı — zorunlu şifre değişikliği / 2FA
            # kuralı SADECE firma kullanıcıları içindir, bu akışı etkilemez.
            session.clear()
            session.permanent = True
            session["mail_logged_in"] = True
            session["mail_is_superadmin"] = True
            session["mail_username"] = username
            session["mail_display_name"] = sa["display_name"] or username
            session["mail_tenant_id"] = None
            session["mail_permissions"] = ["*"]
            return jsonify({"ok": True, "role": "superadmin", "redirect": "/app"})

        # Tenant user: username may be "slug/user" or plain (search all)
        tenant_id = None
        uname = username
        if "/" in username:
            slug, uname = username.split("/", 1)
            t = fetchone(conn, "SELECT id, status FROM mail_tenants WHERE slug = ?", (normalize_slug(slug),))
            if not t:
                return jsonify({"error": "Firma / kullanıcı bulunamadı."}), 401
            if (t["status"] or "") != "active":
                return jsonify({"error": "Firma askıda."}), 403
            tenant_id = int(t["id"])
            user = fetchone(
                conn,
                "SELECT * FROM mail_tenant_users WHERE tenant_id = ? AND LOWER(username) = ? AND active = 1",
                (tenant_id, uname.strip().lower()),
            )
        else:
            users = fetchall(
                conn,
                "SELECT * FROM mail_tenant_users WHERE LOWER(username) = ? AND active = 1",
                (uname,),
            ) or []
            if len(users) > 1:
                return jsonify({"error": "Birden fazla firma eşleşti. slug/kullanici ile giriş yapın."}), 400
            user = users[0] if users else None
            if user:
                tenant_id = int(user["tenant_id"])

        if not user or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Hatalı giriş."}), 401
        if not tenant_active(conn, tenant_id):
            return jsonify({"error": "Firma askıda."}), 403

        t_row = fetchone(conn, "SELECT slug FROM mail_tenants WHERE id = ?", (tenant_id,))
        label = f"{t_row['slug']}/{user['username']}" if t_row else user["username"]
        session.clear()
        session.permanent = True
        payload = _tenant_login_step_payload(conn, user, tenant_id, label)
    return jsonify(payload)


@app.post("/api/mail-auth/change-password")
def api_change_password():
    """İlk-giriş zorunlu şifre değişikliği — sadece api_login'in bıraktığı
    'pending' session ile çağrılabilir, tam oturum vermez, sıradaki adımı
    (2FA kurulumu/kodu) döner."""
    uid = session.get("mail_pending_user_id")
    tid = session.get("mail_pending_tenant_id")
    if not uid or not tid:
        return jsonify({"error": "Oturum süresi doldu, tekrar giriş yapın."}), 401
    data = request.get_json(silent=True) or {}
    new_password = data.get("new_password") or ""
    confirm_password = data.get("confirm_password") or ""
    if not new_password or not confirm_password:
        return jsonify({"error": "Yeni şifre ve tekrarı gerekli."}), 400
    if new_password != confirm_password:
        return jsonify({"error": "Şifreler eşleşmiyor."}), 400
    with closing(get_db()) as conn:
        try:
            set_tenant_user_password(conn, tid, uid, new_password, force_change=False)
            conn.commit()
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        user = fetchone(
            conn, "SELECT * FROM mail_tenant_users WHERE id = ? AND tenant_id = ? AND active = 1", (uid, tid)
        )
        if not user:
            session.clear()
            return jsonify({"error": "Kullanıcı bulunamadı."}), 404
        t_row = fetchone(conn, "SELECT slug FROM mail_tenants WHERE id = ?", (tid,))
        label = f"{t_row['slug']}/{user['username']}" if t_row else user["username"]
        payload = _tenant_login_step_payload(conn, user, tid, label)
    return jsonify(payload)


@app.post("/api/mail-auth/totp-verify")
def api_totp_verify():
    """2FA kurulum kodu VEYA her-giriş kodu — ikisi de aynı uç: kod doğruysa
    (kurulumdaysa) totp_enabled=1 yapar ve tam oturumu burada açar."""
    uid = session.get("mail_pending_user_id")
    tid = session.get("mail_pending_tenant_id")
    if not uid or not tid:
        return jsonify({"error": "Oturum süresi doldu, tekrar giriş yapın."}), 401
    if not _login_rate_ok(f"totp:{uid}"):
        return jsonify({"error": "Çok fazla deneme. 5 dk bekleyin."}), 429
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip()
    with closing(get_db()) as conn:
        user = fetchone(
            conn, "SELECT * FROM mail_tenant_users WHERE id = ? AND tenant_id = ? AND active = 1", (uid, tid)
        )
        if not user:
            session.clear()
            return jsonify({"error": "Kullanıcı bulunamadı."}), 404
        if bool(int(user["must_change_password"] or 0)):
            return jsonify({"error": "Önce şifre değiştirilmeli.", "step": "change_password"}), 400
        secret = (user["totp_secret"] or "").strip()
        if not secret or not totp.verify_code(secret, code):
            return jsonify({"error": "Kod hatalı veya süresi geçmiş, tekrar dene."}), 401
        if not int(user["totp_enabled"] or 0):
            execute(conn, "UPDATE mail_tenant_users SET totp_enabled = 1 WHERE id = ?", (user["id"],))
        conn.commit()
        _grant_tenant_session(user)
    return jsonify({"ok": True, "role": "tenant", "tenant_id": tid, "redirect": "/app"})


@app.get("/api/mail-auth/pending-status")
def api_pending_status():
    """Sayfa yenilenirse (parola/2FA adımı ortasında) akışı kaybetmemek için
    — hâlâ hangi adımda olunduğunu (ve gerekiyorsa QR'ı) tekrar döner."""
    uid = session.get("mail_pending_user_id")
    tid = session.get("mail_pending_tenant_id")
    if not uid or not tid:
        return jsonify({"pending": False})
    with closing(get_db()) as conn:
        user = fetchone(
            conn, "SELECT * FROM mail_tenant_users WHERE id = ? AND tenant_id = ? AND active = 1", (uid, tid)
        )
        if not user:
            session.clear()
            return jsonify({"pending": False})
        t_row = fetchone(conn, "SELECT slug FROM mail_tenants WHERE id = ?", (tid,))
        label = f"{t_row['slug']}/{user['username']}" if t_row else user["username"]
        payload = _tenant_login_step_payload(conn, user, tid, label)
    payload["pending"] = True
    return jsonify(payload)


@app.post("/api/mail-auth/logout")
def api_logout():
    session.clear()
    return jsonify({"ok": True})


@app.get("/api/mail-auth/me")
@require_mail_login
def api_me():
    tid = current_tenant_id()
    tenant = None
    if tid:
        with closing(get_db()) as conn:
            row = fetchone(conn, "SELECT id, slug, name, status, plan FROM mail_tenants WHERE id = ?", (tid,))
            if row:
                tenant = dict(row)
    return jsonify({
        "username": session.get("mail_username"),
        "display_name": session.get("mail_display_name"),
        "is_superadmin": bool(session.get("mail_is_superadmin")),
        "tenant_id": tid,
        "tenant": tenant,
        "permissions": session.get("mail_permissions") or [],
        "role": "superadmin" if session.get("mail_is_superadmin") else (session.get("mail_role") or ""),
        "role_label": "Süper admin" if session.get("mail_is_superadmin") else role_label(session.get("mail_role")),
        "sees_roof": bool(session.get("mail_is_superadmin")) or (session.get("mail_role") or "") in (
            "owner", "team_admin", "admin", "operator",
        ),
    })


@app.post("/api/mail-auth/select-tenant")
@require_superadmin
def select_tenant():
    data = request.get_json(silent=True) or {}
    tid = data.get("tenant_id")
    if tid in (None, "", 0, "0"):
        session["mail_tenant_id"] = None
        return jsonify({"ok": True, "tenant_id": None})
    with closing(get_db()) as conn:
        row = fetchone(conn, "SELECT id FROM mail_tenants WHERE id = ?", (int(tid),))
        if not row:
            return jsonify({"error": "Tenant yok."}), 404
    session["mail_tenant_id"] = int(tid)
    return jsonify({"ok": True, "tenant_id": int(tid)})


# ── Superadmin platform API ──────────────────────────────────

@app.get("/api/platform/tenants")
@require_superadmin
def platform_list_tenants():
    with closing(get_db()) as conn:
        rows = fetchall(conn, "SELECT * FROM mail_tenants ORDER BY id ASC") or []
        out = []
        for r in rows:
            d = dict(r)
            d["user_count"] = int(scalar(
                conn, "SELECT COUNT(*) FROM mail_tenant_users WHERE tenant_id = ?", (d["id"],)
            ) or 0)
            d["domain_count"] = int(scalar(
                conn, "SELECT COUNT(*) FROM mail_domain_allocations WHERE tenant_id = ?", (d["id"],)
            ) or 0)
            out.append(d)
    return jsonify({"tenants": out})


@app.post("/api/platform/tenants")
@require_superadmin
def platform_create_tenant():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    slug = normalize_slug(data.get("slug") or name)
    owner_user = (data.get("owner_username") or "admin").strip().lower()
    owner_pass = data.get("owner_password") or ""
    # create_panel_login=false → sadece operatör yönetimi (firma paneli yok)
    create_login = data.get("create_panel_login")
    if create_login is None:
        create_login = bool(owner_pass)
    create_login = bool(create_login)
    if not name or not slug:
        return jsonify({"error": "name/slug gerekli."}), 400
    if create_login and (not owner_pass or len(owner_pass) < 8):
        return jsonify({"error": "Panel girişi için owner şifresi en az 8 karakter."}), 400
    try:
        with closing(get_db()) as conn:
            tid = create_tenant(
                conn,
                slug=slug,
                name=name,
                plan=(data.get("plan") or "starter").strip(),
                max_contacts=int(data.get("max_contacts") or 500000),
                max_sends_day=int(data.get("max_sends_day") or 50000),
                max_domains=int(data.get("max_domains") or 50),
                notes=(data.get("notes") or "").strip(),
            )
            login_hint = None
            if create_login:
                create_tenant_user(conn, tid, owner_user, owner_pass, role="owner", display_name=name)
                login_hint = f"{slug}/{owner_user}"
            if "credit_allocated" in data:
                from mail_credit import set_tenant_credit_allocated
                set_tenant_credit_allocated(conn, tid, int(data.get("credit_allocated") or 0))
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Oluşturulamadı: {exc}"}), 400
    _platform_audit("tenant_create", f"id={tid} slug={slug} name={name}")
    return jsonify({
        "ok": True,
        "tenant_id": tid,
        "login_hint": login_hint,
        "operator_only": not create_login,
    }), 201


@app.get("/api/platform/tenants/<int:tenant_id>/activity")
@require_superadmin
def platform_tenant_activity(tenant_id):
    """Firma paneli / operatör işleri — son kampanya ve gönderim özeti."""
    with closing(get_db()) as conn:
        t = fetchone(conn, "SELECT * FROM mail_tenants WHERE id = ?", (tenant_id,))
        if not t:
            return jsonify({"error": "Yok."}), 404
        camps = fetchall(
            conn,
            """
            SELECT id, name, status, sent_count, failed_count, total_count,
                   created_at, updated_at, scheduled_at
            FROM mail_campaigns
            WHERE tenant_id = ?
            ORDER BY id DESC LIMIT 30
            """,
            (tenant_id,),
        ) or []
        templates = int(scalar(
            conn, "SELECT COUNT(*) FROM mail_templates WHERE tenant_id = ?", (tenant_id,)
        ) or 0)
        contacts = int(scalar(
            conn, "SELECT COUNT(*) FROM mail_contacts WHERE tenant_id = ?", (tenant_id,)
        ) or 0)
        sends_ok = int(scalar(
            conn,
            "SELECT COUNT(*) FROM mail_sends WHERE tenant_id = ? AND status IN ('sent','simulated')",
            (tenant_id,),
        ) or 0)
        sends_fail = int(scalar(
            conn,
            "SELECT COUNT(*) FROM mail_sends WHERE tenant_id = ? AND status = 'failed'",
            (tenant_id,),
        ) or 0)
        users = fetchall(
            conn,
            "SELECT id, username, role, display_name FROM mail_tenant_users WHERE tenant_id = ? ORDER BY id",
            (tenant_id,),
        ) or []
    return jsonify({
        "tenant": dict(t),
        "summary": {
            "templates": templates,
            "contacts": contacts,
            "sends_ok": sends_ok,
            "sends_fail": sends_fail,
            "campaigns": len(camps),
            "panel_users": len(users),
        },
        "campaigns": [dict(c) for c in camps],
        "users": [dict(u) for u in users],
    })


@app.patch("/api/platform/tenants/<int:tenant_id>")
@require_superadmin
def platform_patch_tenant(tenant_id):
    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        row = fetchone(conn, "SELECT * FROM mail_tenants WHERE id = ?", (tenant_id,))
        if not row:
            return jsonify({"error": "Yok."}), 404
        now = iso(utcnow())
        execute(
            conn,
            """
            UPDATE mail_tenants SET
                name = ?, status = ?, plan = ?,
                max_contacts = ?, max_sends_day = ?, max_domains = ?,
                notes = ?, data_visible_from = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                (data.get("name") if "name" in data else row["name"]),
                (data.get("status") if "status" in data else row["status"]),
                (data.get("plan") if "plan" in data else row["plan"]),
                int(data["max_contacts"]) if "max_contacts" in data else row["max_contacts"],
                int(data["max_sends_day"]) if "max_sends_day" in data else row["max_sends_day"],
                int(data["max_domains"]) if "max_domains" in data else row["max_domains"],
                (data.get("notes") if "notes" in data else row["notes"]),
                ((data.get("data_visible_from") or None) if "data_visible_from" in data else row["data_visible_from"]),
                now,
                tenant_id,
            ),
        )
        if "credit_allocated" in data:
            from mail_credit import set_tenant_credit_allocated
            try:
                set_tenant_credit_allocated(conn, tenant_id, int(data.get("credit_allocated") or 0))
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
        conn.commit()
        row = fetchone(conn, "SELECT * FROM mail_tenants WHERE id = ?", (tenant_id,))
    _platform_audit("tenant_patch", f"id={tenant_id} fields={sorted(data.keys())}")
    return jsonify({"tenant": dict(row)})


@app.delete("/api/platform/tenants/<int:tenant_id>")
@require_superadmin
def platform_delete_tenant(tenant_id):
    """Soft-delete: status=deleted. Makro/slug koruması yok — süper admin bilerek siler."""
    with closing(get_db()) as conn:
        row = fetchone(conn, "SELECT * FROM mail_tenants WHERE id = ?", (tenant_id,))
        if not row:
            return jsonify({"error": "Yok."}), 404
        slug = (row["slug"] or "").strip().lower()
        if slug in ("makro", "mikromail", "system"):
            return jsonify({"error": "Sistem tenant’ı silinemez."}), 400
        now = iso(utcnow())
        execute(
            conn,
            "UPDATE mail_tenants SET status = ?, updated_at = ? WHERE id = ?",
            ("deleted", now, tenant_id),
        )
        conn.commit()
    _platform_audit("tenant_delete", f"id={tenant_id} slug={slug}")
    return jsonify({"ok": True, "tenant_id": tenant_id, "status": "deleted"})


def _tenant_user_public(row) -> dict:
    import json

    d = dict(row)
    try:
        d["permissions"] = json.loads(d.get("permissions") or "[]")
    except Exception:
        d["permissions"] = []
    d.pop("password_hash", None)
    return d


@app.get("/api/platform/tenants/<int:tenant_id>/users")
@require_superadmin
def platform_list_tenant_users(tenant_id):
    with closing(get_db()) as conn:
        t = fetchone(conn, "SELECT id FROM mail_tenants WHERE id = ?", (tenant_id,))
        if not t:
            return jsonify({"error": "Firma bulunamadı."}), 404
        rows = list_tenant_users(conn, tenant_id) or []
    return jsonify({"users": [_tenant_user_public(r) for r in rows]})


@app.post("/api/platform/tenants/<int:tenant_id>/users")
@require_superadmin
def platform_create_tenant_user(tenant_id):
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    display_name = (data.get("display_name") or "").strip()
    perms = data.get("permissions")
    if not username or not password:
        return jsonify({"error": "Kullanıcı adı ve şifre gerekli."}), 400
    if len(password) < 8:
        return jsonify({"error": "Şifre en az 8 karakter olmalı."}), 400
    try:
        with closing(get_db()) as conn:
            t = fetchone(conn, "SELECT id FROM mail_tenants WHERE id = ?", (tenant_id,))
            if not t:
                return jsonify({"error": "Firma bulunamadı."}), 404
            dupe = fetchone(
                conn,
                "SELECT id FROM mail_tenant_users WHERE tenant_id = ? AND LOWER(username) = ?",
                (tenant_id, username),
            )
            if dupe:
                return jsonify({"error": "Bu kullanıcı adı bu firmada zaten kayıtlı."}), 409
            uid = create_tenant_user(
                conn, tenant_id, username, password,
                role=(data.get("role") or "operator"),
                display_name=display_name,
                permissions=(list(perms) if isinstance(perms, list) else None),
            )
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Oluşturulamadı: {exc}"}), 400
    _platform_audit("tenant_user_create", f"tenant_id={tenant_id} user_id={uid} username={username}")
    return jsonify({"ok": True, "user_id": uid}), 201


@app.patch("/api/platform/tenants/<int:tenant_id>/users/<int:user_id>")
@require_superadmin
def platform_patch_tenant_user(tenant_id, user_id):
    data = request.get_json(silent=True) or {}
    perms = data.get("permissions")
    try:
        with closing(get_db()) as conn:
            update_tenant_user(
                conn, tenant_id, user_id,
                username=(data.get("username") if "username" in data else None),
                display_name=(data.get("display_name") if "display_name" in data else None),
                active=(bool(data.get("active")) if "active" in data else None),
                permissions=(list(perms) if isinstance(perms, list) else None),
                role=(data.get("role") if "role" in data else None),
            )
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Güncellenemedi: {exc}"}), 400
    _platform_audit("tenant_user_patch", f"tenant_id={tenant_id} user_id={user_id} fields={sorted(data.keys())}")
    return jsonify({"ok": True})


@app.post("/api/platform/tenants/<int:tenant_id>/users/<int:user_id>/reset-password")
@require_superadmin
def platform_reset_tenant_user_password(tenant_id, user_id):
    data = request.get_json(silent=True) or {}
    new_password = data.get("password") or ""
    try:
        with closing(get_db()) as conn:
            set_tenant_user_password(conn, tenant_id, user_id, new_password)
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Sıfırlanamadı: {exc}"}), 400
    _platform_audit("tenant_user_reset_password", f"tenant_id={tenant_id} user_id={user_id}")
    return jsonify({"ok": True})


@app.post("/api/platform/tenants/<int:tenant_id>/users/<int:user_id>/reset-totp")
@require_superadmin
def platform_reset_tenant_user_totp(tenant_id, user_id):
    try:
        with closing(get_db()) as conn:
            reset_tenant_user_totp(conn, tenant_id, user_id)
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Sıfırlanamadı: {exc}"}), 400
    _platform_audit("tenant_user_reset_totp", f"tenant_id={tenant_id} user_id={user_id}")
    return jsonify({"ok": True})


@app.delete("/api/platform/tenants/<int:tenant_id>/users/<int:user_id>")
@require_superadmin
def platform_delete_tenant_user(tenant_id, user_id):
    try:
        with closing(get_db()) as conn:
            delete_tenant_user(conn, tenant_id, user_id)
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Silinemedi: {exc}"}), 400
    _platform_audit("tenant_user_delete", f"tenant_id={tenant_id} user_id={user_id}")
    return jsonify({"ok": True})


def _team_member_public(row) -> dict:
    d = dict(row)
    return {
        "id": d.get("id"),
        "tenant_id": d.get("tenant_id"),
        "username": d.get("username") or "",
        "display_name": d.get("display_name") or "",
        "role": d.get("role") or "",
        "role_label": role_label(d.get("role")),
        "active": bool(d.get("active")),
    }


def _roof_manager_tenant():
    """Ekip ekranı: çatı yöneticisi kendi firması, süper admin seçili firma."""
    if not session.get("mail_logged_in"):
        return None, (jsonify({"error": "Oturum gerekli."}), 401)
    is_sa = bool(session.get("mail_is_superadmin"))
    role = (session.get("mail_role") or "").strip().lower()
    if not is_sa and role not in ROOF_ADMIN_ROLES:
        return None, (jsonify({"error": "Üye hesabını yönetmek için ekip yöneticisi gerekir."}), 403)
    tid = current_tenant_id()
    if not tid:
        return None, (jsonify({"error": "Üstten firma seç, sonra üye işlemi yap."}), 400)
    if not is_sa:
        with closing(get_db()) as conn:
            if not tenant_active(conn, int(tid)):
                return None, (jsonify({"error": "Firma askıda."}), 403)
    return int(tid), None


@app.get("/api/mailing/team/members")
@require_mail_login
def team_list_members():
    tid, err = _roof_manager_tenant()
    if err:
        return err
    with closing(get_db()) as conn:
        rows = list_tenant_users(conn, tid) or []
    members = [_team_member_public(r) for r in rows if (dict(r).get("role") or "") == "member"]
    return jsonify({"users": members, "tenant_id": tid})


@app.post("/api/mailing/team/members")
@require_mail_login
def team_create_member():
    """Çatı panelinden üye alt hesabı. Rol her zaman Üye; ekip yöneticisi buradan açılmaz."""
    tid, err = _roof_manager_tenant()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    asked = (data.get("role") or "member").strip().lower()
    if asked not in ("", "member", "uye", "üye"):
        return jsonify({"error": "Bu ekrandan yalnız üye hesabı açılır."}), 400
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    display_name = (data.get("display_name") or "").strip()
    if not username or not password:
        return jsonify({"error": "Kullanıcı adı ve şifre gerekli."}), 400
    if len(password) < 8:
        return jsonify({"error": "Şifre en az 8 karakter olmalı."}), 400
    try:
        with closing(get_db()) as conn:
            t = fetchone(conn, "SELECT id FROM mail_tenants WHERE id = ?", (tid,))
            if not t:
                return jsonify({"error": "Firma bulunamadı."}), 404
            dupe = fetchone(
                conn,
                "SELECT id FROM mail_tenant_users WHERE tenant_id = ? AND LOWER(username) = ?",
                (tid, username),
            )
            if dupe:
                return jsonify({"error": "Bu kullanıcı adı bu firmada zaten kayıtlı."}), 409
            uid = create_tenant_user(
                conn, tid, username, password,
                role="member",
                display_name=display_name,
            )
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Oluşturulamadı: {exc}"}), 400
    return jsonify({"ok": True, "user_id": uid, "username": username, "role": "member"}), 201


def _team_member_call(user_id: int, action):
    """Çatı yöneticisi veya süper admin, seçili çatının üyesine işlem yapar."""
    tid, err = _roof_manager_tenant()
    if err:
        return err
    try:
        with closing(get_db()) as conn:
            payload = action(conn, tid)
            conn.commit()
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    except ValueError as exc:
        msg = str(exc)
        return jsonify({"error": msg}), (404 if "bulunamadı" in msg else 400)
    except Exception as exc:
        return jsonify({"error": f"İşlem yapılamadı: {exc}"}), 400
    return jsonify(payload)


@app.post("/api/mailing/team/members/<int:user_id>/password")
@require_mail_login
def team_set_member_password(user_id):
    """Üyenin şifresini yeniler. Üye bir sonraki girişte kendi şifresini seçer."""
    data = request.get_json(silent=True) or {}
    new_password = data.get("password") or ""

    def act(conn, tid):
        set_tenant_member_password(conn, tid, user_id, new_password, force_change=True)
        return {"ok": True}

    return _team_member_call(user_id, act)


@app.post("/api/mailing/team/members/<int:user_id>/close")
@require_mail_login
def team_close_member(user_id):
    """Girişi kapatır. Hesap satırı ve gönderim geçmişi durur."""

    def act(conn, tid):
        set_tenant_member_active(conn, tid, user_id, False)
        return {"ok": True, "active": False}

    return _team_member_call(user_id, act)


@app.post("/api/mailing/team/members/<int:user_id>/open")
@require_mail_login
def team_open_member(user_id):
    """Kapatılmış üye girişini yeniden açar."""

    def act(conn, tid):
        set_tenant_member_active(conn, tid, user_id, True)
        return {"ok": True, "active": True}

    return _team_member_call(user_id, act)


@app.delete("/api/mailing/team/members/<int:user_id>")
@require_mail_login
def team_delete_member(user_id):
    """Üye hesabını siler. Gönderim, kampanya ve şablon satırları kalır."""

    def act(conn, tid):
        purge_tenant_member(conn, tid, user_id)
        return {"ok": True}

    return _team_member_call(user_id, act)


@app.get("/api/platform/domains")
@require_superadmin
def platform_list_domains():
    from mail_tenant import enrich_domain_public, heal_ready_domains

    with closing(get_db()) as conn:
        # Heal her listede değil — ~50 domain’de gereksiz UPDATE yükü olmasın
        if (request.args.get("heal") or "").strip() in ("1", "true", "yes"):
            try:
                heal_ready_domains(conn)
                conn.commit()
            except Exception:
                pass
        rows = fetchall(conn, "SELECT * FROM mail_domains ORDER BY id ASC") or []
        alloc_rows = fetchall(
            conn,
            """
            SELECT a.domain_id, a.tenant_id, a.exclusive, t.slug, t.name
            FROM mail_domain_allocations a
            JOIN mail_tenants t ON t.id = a.tenant_id
            ORDER BY a.domain_id ASC, t.slug ASC
            """,
        ) or []
        by_domain = {}
        for a in alloc_rows:
            did = int(a["domain_id"])
            by_domain.setdefault(did, []).append(dict(a))
        out = []
        for r in rows:
            d = enrich_domain_public(r)
            d["allocations"] = by_domain.get(int(d["id"]), [])
            out.append(d)
    return jsonify({"domains": out, "count": len(out)})


@app.get("/api/platform/mail-credit")
@require_superadmin
def platform_mail_credit_get():
    from mail_credit import credit_snapshot, list_tenant_credits

    with closing(get_db()) as conn:
        snap = credit_snapshot(conn)
        tenants = list_tenant_credits(conn)
    return jsonify({"credit": snap, "tenants": tenants})


@app.patch("/api/platform/mail-credit")
@require_superadmin
def platform_mail_credit_patch():
    from mail_credit import (
        credit_snapshot,
        list_tenant_credits,
        set_credit_total,
        set_credit_used,
        set_tenant_credit_allocated,
        top_up_credits,
    )

    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        try:
            if "top_up" in data and data.get("top_up") is not None:
                top_up_credits(conn, int(data.get("top_up") or 0))
            if "total" in data and data.get("total") is not None:
                set_credit_total(conn, int(data.get("total")))
            if "used" in data and data.get("used") is not None:
                set_credit_used(conn, int(data.get("used")))
            if "tenant_id" in data and "credit_allocated" in data:
                set_tenant_credit_allocated(
                    conn, int(data["tenant_id"]), int(data.get("credit_allocated") or 0)
                )
            conn.commit()
            snap = credit_snapshot(conn)
            tenants = list_tenant_credits(conn)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
    _platform_audit("mail_credit_patch", f"fields={sorted(data.keys())}")
    return jsonify({"ok": True, "credit": snap, "tenants": tenants})


def _create_domain_row(conn, data: dict):
    """Domain kaydı oluşturur. Tek domain formu ve toplu ekleme aynı yolu kullanır
    (mantık kopyalanmasın, ileride biri güncellenip diğeri unutulmasın).

    Döner: (domain_id, error). error None ise başarılı.
    """
    from mail_delivery import normalize_from_local, normalize_mail_domain

    domain = normalize_mail_domain(data.get("domain") or "")
    from_local = normalize_from_local(data.get("from_local") or "info")
    if not domain or "." not in domain:
        return None, "Geçerli domain gerekli (örn. vipileti.com — info@ yazma)."
    now = iso(utcnow())
    if fetchone(conn, "SELECT id FROM mail_domains WHERE domain = ?", (domain,)):
        return None, "Domain zaten var."
    smtp_pw = (data.get("smtp_password") or "").strip()
    enc = encrypt_secret(smtp_pw) if smtp_pw else ""
    from database import insert_returning_id

    has_smtp = bool(smtp_pw)
    init_status = (data.get("status") or ("active" if has_smtp else "pending")).strip()
    init_dns = (data.get("dns_status") or ("ready" if has_smtp else "unconfigured")).strip()
    cohort = (data.get("warmup_cohort") or "new").strip().lower()
    if cohort not in ("legacy", "new"):
        cohort = "new"
    # Bilinen eski domain adları otomatik legacy
    if domain in (
        "vipozelileti.com",
        "vippozelileti.com",
        "vipppozelileti.com",
        "vipileti.com",
        "pronetmail.com",
    ):
        cohort = "legacy"
    try:
        daily_cap = int(data.get("daily_cap") or 500)
    except (TypeError, ValueError):
        daily_cap = 500
    try:
        hourly_cap = int(data.get("hourly_cap") or 50)
    except (TypeError, ValueError):
        hourly_cap = 50
    did = insert_returning_id(
        conn,
        """
        INSERT INTO mail_domains
        (domain, status, from_name, from_local, dns_status, notes, created_at,
         warm_status, warm_day, daily_cap, hourly_cap, health_score, smtp_password_enc, platform_owned)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 100, ?, 1)
        """,
        (
            domain,
            init_status,
            (data.get("from_name") or "VIP").strip(),
            from_local,
            init_dns,
            (data.get("notes") or "").strip(),
            now,
            (data.get("warm_status") or "cold").strip(),
            daily_cap,
            hourly_cap,
            enc,
        ),
    )
    try:
        execute(conn, "UPDATE mail_domains SET warmup_cohort = ? WHERE id = ?", (cohort, did))
    except Exception:
        pass
    # Also store legacy smtp_password encrypted if column exists
    try:
        execute(conn, "UPDATE mail_domains SET smtp_password = ? WHERE id = ?", (enc, did))
    except Exception:
        pass
    return did, None


@app.post("/api/platform/domains")
@require_superadmin
def platform_create_domain():
    from mail_tenant import enrich_domain_public

    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        did, err = _create_domain_row(conn, data)
        if err:
            conn.rollback()
            return jsonify({"error": err}), 400
        conn.commit()
        cohort = (data.get("warmup_cohort") or "new").strip().lower()
        row = fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (did,))
        domain_out = enrich_domain_public(row) if row else None
    _platform_audit("domain_create", f"id={did} domain={data.get('domain')}")
    return jsonify(
        {
            "ok": True,
            "domain_id": did,
            "warmup_cohort": cohort,
            "domain": domain_out,
        }
    ), 201


@app.post("/api/platform/domains/bulk")
@require_superadmin
def platform_create_domains_bulk():
    """50 domain gibi büyük partiler için — form'u tek tek 50 kere doldurmak yerine
    satır satır yapıştırılan liste ile hepsini bir kerede oluşturur.

    Beklenen gövde: {"text": "...", "defaults": {"warmup_cohort": "new", "daily_cap": 50, ...}}
    Her satır: domain[,smtp_password[,from_local[,from_name]]]
    Ayraç virgül, noktalı virgül veya TAB olabilir — Excel/Google Sheets'ten
    sütun sütun kopyala-yapıştır TAB ile ayrılmış gelir; önceden sadece virgül
    destekleniyordu, bu yüzden sheet'ten yapıştırınca her satır tek (hatalı)
    "domain" olarak parse ediliyor, kullanıcı elle virgülle tek tek yazmak
    zorunda kalıyordu (bulk ekleme tek tek eklemekten farksız hale geliyordu).
    Bir satırın başarısız olması diğerlerini durdurmaz — her satır için ayrı
    sonuç (ok/error) döner, kullanıcı tam olarak hangi satırın neden
    başarısız olduğunu görebilsin (kısmi başarı listeye gömülü kalmasın).
    """
    data = request.get_json(silent=True) or {}
    raw_text = data.get("text") or ""
    defaults = data.get("defaults") or {}
    lines = [ln.strip() for ln in str(raw_text).splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("#")]
    if not lines:
        return jsonify({"error": "Liste boş."}), 400
    if len(lines) > 500:
        return jsonify({"error": "Tek seferde en fazla 500 satır."}), 400

    def _split_line(ln: str) -> list:
        for sep in ("\t", ";", ","):
            if sep in ln:
                return [p.strip() for p in ln.split(sep)]
        return [ln.strip()]

    results = []
    created = 0
    with closing(get_db()) as conn:
        for idx, line in enumerate(lines, start=1):
            parts = _split_line(line)
            domain_val = parts[0] if len(parts) > 0 else ""
            entry = {
                "domain": domain_val,
                "smtp_password": parts[1] if len(parts) > 1 and parts[1] else "",
                "from_local": parts[2] if len(parts) > 2 and parts[2] else (defaults.get("from_local") or "info"),
                "from_name": parts[3] if len(parts) > 3 and parts[3] else (defaults.get("from_name") or "VIP"),
                "warm_status": defaults.get("warm_status") or "cold",
                "warmup_cohort": defaults.get("warmup_cohort") or "new",
                "daily_cap": defaults.get("daily_cap") or 50,
                "hourly_cap": defaults.get("hourly_cap") or 10,
            }
            try:
                did, err = _create_domain_row(conn, entry)
                if err:
                    conn.rollback()
                    results.append({"line": idx, "input": line, "ok": False, "domain": domain_val, "error": err})
                    continue
                conn.commit()
                created += 1
                results.append({"line": idx, "input": line, "ok": True, "domain": domain_val, "domain_id": did})
            except Exception as exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                results.append({"line": idx, "input": line, "ok": False, "domain": domain_val, "error": str(exc)[:200]})
    _platform_audit("domain_bulk_create", f"total={len(lines)} created={created}")
    return jsonify({"ok": True, "total": len(lines), "created": created, "results": results})


def _platform_domain_public(row):
    from mail_tenant import enrich_domain_public

    return enrich_domain_public(row)


@app.patch("/api/platform/domains/<int:domain_id>")
@require_superadmin
def platform_patch_domain(domain_id):
    """Panel kaydı — DNS/NS/Cloudflare gerekmez; sadece DB günceller."""
    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        row = fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (domain_id,))
        if not row:
            return jsonify({"error": "Domain bulunamadı."}), 404
        row = dict(row)

        from mail_delivery import normalize_from_local, normalize_mail_domain

        from_name = (data["from_name"] if "from_name" in data else row.get("from_name") or "")
        from_name = (str(from_name) if from_name is not None else "").strip() or "VIP"
        from_local = normalize_from_local(
            data["from_local"] if "from_local" in data else row.get("from_local") or "info"
        )
        if "domain" in data and data.get("domain"):
            fixed_domain = normalize_mail_domain(data.get("domain"))
            if fixed_domain and fixed_domain != (row.get("domain") or ""):
                execute(conn, "UPDATE mail_domains SET domain = ? WHERE id = ?", (fixed_domain, domain_id))
                row["domain"] = fixed_domain
        warm_status = (data["warm_status"] if "warm_status" in data else row.get("warm_status") or "cold")
        warm_status = (str(warm_status) if warm_status is not None else "").strip() or "cold"
        try:
            daily_cap = int(data["daily_cap"]) if "daily_cap" in data else int(row.get("daily_cap") or 500)
        except (TypeError, ValueError):
            daily_cap = 500
        if "warm_day" in data:
            try:
                warm_day = int(data["warm_day"])
            except (TypeError, ValueError):
                warm_day = int(row.get("warm_day") or 0)
        else:
            warm_day = int(row.get("warm_day") or 0)

        # Yeni şifre girildiğinde artık düz metin SAKLANMIYOR — sadece enc.
        # (Eski kayıtlarda hâlâ düz smtp_password olabilir; _resolve_domain_smtp_password
        # bunu geriye-uyumluluk için okur ama yeni yazımlar enc-only.)
        plain_pw = None
        enc = row.get("smtp_password_enc") or ""
        if data.get("smtp_password"):
            new_pw = str(data["smtp_password"]).strip()
            try:
                enc = encrypt_secret(new_pw)
                plain_pw = ""  # eski düz metni de temizle
            except Exception as exc:
                print(f"⚠️  smtp encrypt: {exc}")
                enc = ""
                plain_pw = new_pw  # encrypt başarısızsa en azından gönderim çalışsın
        elif row.get("smtp_password") and not str(row.get("smtp_password")).startswith("enc:v1:"):
            plain_pw = str(row.get("smtp_password")).strip()

        last_err = None
        if plain_pw is not None:
            attempts = (
                (
                    """
                    UPDATE mail_domains SET
                        from_name=?, from_local=?, warm_status=?, warm_day=?, daily_cap=?,
                        smtp_password=?, smtp_password_enc=?
                    WHERE id=?
                    """,
                    (from_name, from_local, warm_status, warm_day, daily_cap, plain_pw, enc, domain_id),
                ),
                (
                    """
                    UPDATE mail_domains SET
                        from_name=?, from_local=?, warm_status=?, daily_cap=?,
                        smtp_password=?
                    WHERE id=?
                    """,
                    (from_name, from_local, warm_status, daily_cap, plain_pw, domain_id),
                ),
            )
        else:
            attempts = (
                (
                    """
                    UPDATE mail_domains SET
                        from_name=?, from_local=?, warm_status=?, warm_day=?, daily_cap=?
                    WHERE id=?
                    """,
                    (from_name, from_local, warm_status, warm_day, daily_cap, domain_id),
                ),
            )
        for sql, params in attempts:
            try:
                execute(conn, sql, params)
                last_err = None
                break
            except Exception as exc:
                last_err = exc
        if "warmup_cohort" in data:
            cohort = str(data.get("warmup_cohort") or "new").strip().lower()
            if cohort not in ("legacy", "new"):
                cohort = "new"
            try:
                execute(
                    conn,
                    "UPDATE mail_domains SET warmup_cohort = ? WHERE id = ?",
                    (cohort, domain_id),
                )
            except Exception as exc:
                last_err = last_err or exc
                print(f"⚠️  platform domain cohort: {exc}")
        if last_err:
            return jsonify({"error": f"Domain kaydedilemedi: {last_err}"}), 500

        conn.commit()
        updated = fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (domain_id,))
    _safe_fields = sorted(k for k in data.keys() if "password" not in k)
    _platform_audit(
        "domain_patch",
        f"id={domain_id} fields={_safe_fields}" + (" +smtp_password" if "smtp_password" in data else ""),
    )
    return jsonify({"ok": True, "domain": _platform_domain_public(updated)})


@app.post("/api/platform/domains/<int:domain_id>/unpause")
@require_superadmin
def platform_unpause_domain(domain_id):
    """Otomatik pause'u geri al (health_score sıfırdan 100'e, warm_status='warming').

    Gerçek sorun (bounce/fail/complaint spike) çözülmediyse health tekrar
    düşer ve domain otomatik olarak yeniden pause olur — bu buton bir
    "hile" değil, sadece false-positive/çözülmüş durumları geri açmak için.
    """
    from mail_domain_health import unpause_domain

    with closing(get_db()) as conn:
        row = fetchone(conn, "SELECT id, domain, warm_status FROM mail_domains WHERE id = ?", (domain_id,))
        if not row:
            return jsonify({"error": "Domain yok."}), 404
        ok = unpause_domain(conn, domain_id)
        if not ok:
            conn.commit()
            return jsonify({"error": f"Zaten paused/burned değil: {row['warm_status']}"}), 400
        conn.commit()
        updated = fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (domain_id,))
    _platform_audit("domain_unpause", f"domain_id={domain_id} domain={row['domain']}")
    return jsonify({"ok": True, "domain": _platform_domain_public(updated)})


@app.post("/api/platform/domains/<int:domain_id>/allocate")
@require_superadmin
def platform_allocate(domain_id):
    data = request.get_json(silent=True) or {}
    tid = int(data.get("tenant_id") or 0)
    if not tid:
        return jsonify({"error": "tenant_id gerekli."}), 400
    # replace=true → diğer firmalardan kopar, bu firmaya ver (aktar)
    replace = bool(data.get("replace", True))
    with closing(get_db()) as conn:
        if not fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (domain_id,)):
            return jsonify({"error": "Domain yok."}), 404
        if not fetchone(conn, "SELECT id FROM mail_tenants WHERE id = ?", (tid,)):
            return jsonify({"error": "Tenant yok."}), 404
        if replace:
            execute(conn, "DELETE FROM mail_domain_allocations WHERE domain_id = ?", (domain_id,))
        aid = allocate_domain(conn, domain_id, tid, exclusive=bool(data.get("exclusive")))
        conn.commit()
    _platform_audit("domain_allocate", f"domain_id={domain_id} tenant_id={tid} replace={replace}")
    return jsonify({"ok": True, "allocation_id": aid, "replaced": replace})


@app.post("/api/platform/domains/<int:domain_id>/deallocate")
@require_superadmin
def platform_deallocate(domain_id):
    """Tahsisi kaldır. tenant_id yoksa / all=true ise tüm firmalardan kopar."""
    data = request.get_json(silent=True) or {}
    all_flag = bool(data.get("all"))
    raw_tid = data.get("tenant_id")
    with closing(get_db()) as conn:
        if not fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (domain_id,)):
            return jsonify({"error": "Domain yok."}), 404
        if all_flag or raw_tid in (None, "", 0, "0"):
            execute(conn, "DELETE FROM mail_domain_allocations WHERE domain_id = ?", (domain_id,))
        else:
            deallocate_domain(conn, domain_id, int(raw_tid))
        conn.commit()
    _platform_audit("domain_deallocate", f"domain_id={domain_id} tenant_id={raw_tid} all={all_flag}")
    return jsonify({"ok": True})


def _parse_domain_ids(raw) -> list[int]:
    out = []
    for x in raw or []:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in out:
            out.append(v)
    return out


@app.post("/api/platform/domains/delete-preview")
@require_superadmin
def platform_domain_delete_preview():
    """Silme onay penceresi için: ne silinecek, ne kalacak, elle silinecek DNS kayıtları.
    alibaba_lookup=true ise Alibaba'dan salt-okunur sorgu (adresler + DNS değerleri)."""
    from mail_alibaba_report import get_config
    from mail_domain_delete import MAX_BULK, alibaba_describe, build_delete_plan, manual_dns_records

    data = request.get_json(silent=True) or {}
    ids = _parse_domain_ids(data.get("ids"))
    if not ids:
        return jsonify({"error": "ids gerekli."}), 400
    if len(ids) > MAX_BULK:
        return jsonify({"error": f"Tek seferde en fazla {MAX_BULK} domain."}), 400
    lookup = bool(data.get("alibaba_lookup"))
    plans = []
    with closing(get_db()) as conn:
        cfg = get_config(conn)
        for did in ids:
            plan = build_delete_plan(conn, did)
            if not plan:
                plans.append({"domain_id": did, "missing": True})
                continue
            ali = alibaba_describe(conn, plan["domain"]) if lookup and cfg["configured"] else None
            plan["alibaba"] = (
                {k: v for k, v in ali.items() if k != "desc"} if ali else None
            )
            plan["dns_records"] = manual_dns_records(
                plan["domain"], cfg["region"], (ali or {}).get("desc") if ali and ali.get("ok") else None
            )
            plans.append(plan)
    return jsonify({
        "plans": plans,
        "alibaba_configured": bool(cfg["configured"]),
        "alibaba_region": cfg["region"],
        "dns_automation": False,
        "dns_note": "Panelde DNS sağlayıcı (Namecheap/Cloudflare) API entegrasyonu yok — "
                    "listelenen kayıtları DNS panelinden elle sil. NS kayıtları registrar'da kalır.",
    })


def _delete_one_domain(conn, did: int, *, alibaba: bool) -> tuple[int, dict]:
    from mail_domain_delete import AlibabaDeleteFailed, DomainDeleteBlocked, delete_domain

    actor = _platform_actor()
    try:
        res = delete_domain(conn, did, actor=actor, alibaba=alibaba)
    except LookupError as exc:
        return 404, {"domain_id": did, "ok": False, "error": str(exc)}
    except DomainDeleteBlocked as exc:
        _platform_audit("domain_delete_blocked", f"id={did} domain={exc.plan.get('domain')} reason={exc}")
        return 409, {"domain_id": did, "ok": False, "error": str(exc),
                     "blocking_campaigns": exc.plan.get("blocking_campaigns")}
    except AlibabaDeleteFailed as exc:
        _platform_audit("domain_delete_failed", f"id={did} alibaba_error={exc.result.get('error')}")
        return 502, {"domain_id": did, "ok": False, "error": str(exc), "alibaba": exc.result}
    except Exception as exc:
        _platform_audit("domain_delete_failed", f"id={did} error={str(exc)[:300]}")
        return 500, {"domain_id": did, "ok": False, "error": f"Silinemedi: {exc}"}
    ali = res.get("alibaba") or {}
    _platform_audit(
        "domain_delete",
        f"id={did} domain={res['domain']} allocations={res['allocations_removed']} "
        f"warmup={','.join(res['warmup_cohorts']) or '-'} default_cleared={res['default_cleared']} "
        f"campaigns_detached={res['campaigns_detached']} sends_kept={res['sends_kept']} "
        f"ivr_detached={res['ivr_rules_detached']} "
        f"alibaba={'yes' if alibaba else 'no'}"
        + (f" ali_domain_deleted={ali.get('domain_deleted')} ali_addresses={len(ali.get('addresses_deleted') or [])}"
           if alibaba else "")
        + " dns=manual",
    )
    return 200, {"ok": True, **res}


@app.delete("/api/platform/domains/<int:domain_id>")
@require_superadmin
def platform_delete_domain(domain_id):
    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        row = fetchone(conn, "SELECT domain FROM mail_domains WHERE id = ?", (domain_id,))
        if not row:
            return jsonify({"error": "Domain bulunamadı."}), 404
        confirm = str(data.get("confirm") or "").strip().lower()
        if confirm != str(row["domain"] or "").strip().lower():
            return jsonify({"error": "Onay için domain adını aynen yaz."}), 400
        code, out = _delete_one_domain(conn, domain_id, alibaba=bool(data.get("alibaba")))
    if not out.get("ok"):
        return jsonify(out), code
    return jsonify(out)


@app.post("/api/platform/domains/bulk-delete")
@require_superadmin
def platform_bulk_delete_domains():
    """Her domain ayrı işlenir; biri engellenirse diğerleri devam eder."""
    from mail_domain_delete import MAX_BULK

    data = request.get_json(silent=True) or {}
    ids = _parse_domain_ids(data.get("ids"))
    if not ids:
        return jsonify({"error": "ids gerekli."}), 400
    if len(ids) > MAX_BULK:
        return jsonify({"error": f"Tek seferde en fazla {MAX_BULK} domain."}), 400
    typed = {
        str(x).strip().lower()
        for x in (data.get("confirm_domains") or [])
        if str(x).strip()
    }
    results = []
    with closing(get_db()) as conn:
        names = {}
        for did in ids:
            r = fetchone(conn, "SELECT domain FROM mail_domains WHERE id = ?", (did,))
            names[did] = str(r["domain"] or "").strip().lower() if r else None
        expected = {n for n in names.values() if n}
        if typed != expected:
            return jsonify({"error": "Onay için seçili domain adlarının hepsini (başka bir şey olmadan) yaz."}), 400
        for did in ids:
            if not names.get(did):
                results.append({"domain_id": did, "ok": False, "error": "Domain bulunamadı."})
                continue
            _code, out = _delete_one_domain(conn, did, alibaba=bool(data.get("alibaba")))
            results.append(out)
    deleted = sum(1 for r in results if r.get("ok"))
    _platform_audit("domain_bulk_delete", f"total={len(ids)} deleted={deleted}")
    return jsonify({"ok": True, "total": len(ids), "deleted": deleted, "results": results})


@app.get("/api/platform/warmup-program")
@require_superadmin
def platform_warmup_program_get():
    from mail_warmup_program import program_snapshot

    with closing(get_db()) as conn:
        snap = program_snapshot(conn)
        # program_snapshot() günlük cap senkronizasyonunu (sync_program_caps)
        # ve state kaydını (save_state) tetikler — commit yoksa bu yazımlar
        # bağlantı kapanınca sessizce rollback olur ve domainlerin gerçek
        # daily_cap'i asla ısıtma planına göre artmaz.
        try:
            conn.commit()
        except Exception:
            pass
    return jsonify({"program": snap})


@app.post("/api/platform/warmup-program/start")
@require_superadmin
def platform_warmup_program_start():
    from mail_warmup_program import start_program

    data = request.get_json(silent=True) or {}
    try:
        with closing(get_db()) as conn:
            snap = start_program(
                conn,
                data.get("domain_ids") or [],
                notes=data.get("notes") or "",
                cohort=data.get("cohort"),
            )
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Başlatılamadı: {exc}"}), 500
    return jsonify({"ok": True, "program": snap})


@app.patch("/api/platform/warmup-program")
@require_superadmin
def platform_warmup_program_patch():
    from mail_warmup_program import patch_program, set_task

    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        try:
            if "task_key" in data:
                snap = set_task(
                    conn,
                    str(data.get("task_key") or ""),
                    bool(data.get("done")),
                    day_date=data.get("date"),
                    cohort=data.get("cohort") or "legacy",
                )
            else:
                snap = patch_program(conn, data)
            conn.commit()
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
    return jsonify({"ok": True, "program": snap})


@app.post("/api/platform/warmup-program/realign-last-send")
@require_superadmin
def platform_warmup_program_realign():
    """Pasif günlerden sonra programı son gerçek gönderim gününe hizala."""
    from mail_warmup_program import program_snapshot, realign_to_last_send

    data = request.get_json(silent=True) or {}
    advance = bool(data.get("advance"))
    cohort = data.get("cohort") or "legacy"
    try:
        with closing(get_db()) as conn:
            result = realign_to_last_send(conn, advance=advance, cohort=cohort)
            snap = program_snapshot(conn)
            conn.commit()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": f"Hizalanamadı: {exc}"}), 500
    return jsonify({"ok": True, "realign": result, "program": snap})


@app.get("/api/platform/account-quota")
@require_superadmin
def platform_account_quota_get():
    from mail_account_quota import quota_snapshot
    from mail_credit import credit_snapshot

    with closing(get_db()) as conn:
        try:
            from mail_campaign_worker import reconcile_skipped_but_recipient_sent
            reconcile_skipped_but_recipient_sent()
        except Exception:
            pass
        snap = quota_snapshot(conn)
        credit = credit_snapshot(conn)
    return jsonify({"quota": snap, "credit": credit})


@app.patch("/api/platform/account-quota")
@require_superadmin
def platform_account_quota_patch():
    from mail_account_quota import quota_snapshot, set_quota_limit, set_quota_tz
    from mail_credit import credit_snapshot

    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        try:
            if "limit" in data:
                set_quota_limit(conn, int(data.get("limit")))
            if "tz" in data and data.get("tz"):
                set_quota_tz(conn, str(data.get("tz")))
            conn.commit()
            snap = quota_snapshot(conn)
            credit = credit_snapshot(conn)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
    _platform_audit("account_quota_patch", f"fields={sorted(data.keys())}")
    return jsonify({"ok": True, "quota": snap, "credit": credit})


@app.get("/api/platform/weekly-maintenance")
@require_superadmin
def platform_weekly_maintenance_get():
    from mail_weekly_maintenance import snapshot

    with closing(get_db()) as conn:
        snap = snapshot(conn)
    return jsonify({"maintenance": snap})


@app.post("/api/platform/weekly-maintenance/run")
@require_superadmin
def platform_weekly_maintenance_run():
    from mail_weekly_maintenance import run_weekly_maintenance

    data = request.get_json(silent=True) or {}
    force = bool(data.get("force"))
    try:
        with closing(get_db()) as conn:
            result = run_weekly_maintenance(conn, force=force)
            conn.commit()
    except Exception as exc:
        return jsonify({"error": f"Bakım çalıştırılamadı: {exc}"}), 500
    return jsonify(result)


@app.patch("/api/platform/weekly-maintenance")
@require_superadmin
def platform_weekly_maintenance_patch():
    from mail_weekly_maintenance import set_weekly_task, snapshot

    data = request.get_json(silent=True) or {}
    with closing(get_db()) as conn:
        try:
            if "task_key" in data:
                snap = set_weekly_task(
                    conn,
                    str(data.get("task_key") or ""),
                    bool(data.get("done")),
                )
            else:
                snap = snapshot(conn)
            conn.commit()
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
    return jsonify({"ok": True, "maintenance": snap})


@app.get("/app")
@require_mail_login
def mail_app():
    return render_template(
        "mailing_admin.html",
        is_superadmin=bool(session.get("mail_is_superadmin")),
        display_name=session.get("mail_display_name") or session.get("mail_username"),
        tenant_id=session.get("mail_tenant_id"),
        role="" if session.get("mail_is_superadmin") else (session.get("mail_role") or ""),
        role_label="" if session.get("mail_is_superadmin") else role_label(session.get("mail_role")),
    )


def _mail_permission_required(*required_perms):
    """Adaptor: tenant session permissions (or superadmin *)."""

    def decorator(view):
        @wraps(view)
        @require_mail_login
        def wrapped(*args, **kwargs):
            # "Sistem Ayarları" (mailing.settings) SADECE süper admin hesabında
            # olur — firma kullanıcısının izin listesinde bu anahtar yanlışlıkla
            # ya da manipülasyonla bulunsa bile burada kesin reddedilir.
            if "mailing.settings" in required_perms and not session.get("mail_is_superadmin"):
                return jsonify({"error": "Bu işlem yalnızca süper admin hesabı içindir."}), 403
            if session.get("mail_is_superadmin"):
                tid = current_tenant_id()
                is_read = request.method in ("GET", "HEAD", "OPTIONS")
                # GET'te tid=None BİLİNÇLİ "Tümü" seçimidir (bkz. Aktif tenant
                # dropdown) — dashboard/rapor/istatistik endpoint'leri bunu tüm
                # firmaların genel toplamı + firma firma dağılım olarak render
                # eder. Önceden burada HER superadmin GET'i sessizce makro'ya
                # zorlanıyordu ve "Tümü" görünümüne hiçbir zaman ulaşılamıyordu.
                # Yazma (POST/PUT/PATCH/DELETE) işlemleri somut bir tenant
                # gerektirir. Firma seçilmeden yazmayı makro'ya bağlamak,
                # süper adminin seçtiği çağrı merkezi üyesine şablon yazmasını
                # ve Ekip işlemlerini yanlış firmaya kaydırıyordu.
                if tid is None and not is_read:
                    if (request.path or "").startswith("/api/mailing"):
                        return jsonify({
                            "error": "Süper admin: üstten Aktif tenant seç (örn. makro), sonra tekrar dene."
                        }), 400
                g.mail_tenant_id = tid
                return view(*args, **kwargs)
            perms = session.get("mail_permissions") or []
            if "*" in perms:
                return view(*args, **kwargs)
            from permissions import has_permission

            if not has_permission(perms, required_perms):
                return jsonify({"error": "Yetki yok."}), 403
            # Suspended tenant hard-stop
            tid = current_tenant_id()
            if tid:
                with closing(get_db()) as conn:
                    if not tenant_active(conn, tid):
                        return jsonify({"error": "Firma askıda."}), 403
            g.mail_tenant_id = tid
            return view(*args, **kwargs)

        return wrapped

    return decorator


def _register_mailing():
    from mailing_routes import create_mailing_blueprint, create_mailing_click_blueprint

    # External worker: do not start in-process scheduler
    os.environ.setdefault("MAILING_WORKER_EXTERNAL", "1")
    app.register_blueprint(create_mailing_blueprint(_mail_permission_required))
    app.register_blueprint(create_mailing_click_blueprint())


def _startup():
    from database import migrate_mail_campaigns_pro

    with closing(get_db()) as conn:
        init_mailing_schema(conn)
        ensure_tenant_schema(conn)
        migrate_mail_campaigns_pro(conn)
        try:
            # mikromail kendi DB'sine sahip (mikromail-db, ana panelden ayrı) —
            # smartico_settings tablosu ana panelin init_schema/migrate_schema'sında
            # oluşuyordu ama mailing_app._startup() bunu hiç çağırmıyordu; bu yüzden
            # Smartico API key/host hiçbir zaman kaydedilemiyordu (relation does not exist).
            migrate_smartico(conn)
        except Exception as sc_exc:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"⚠️  migrate_smartico (mailing) hata: {sc_exc}")
        try:
            from mail_weekly_maintenance import ensure_sunday_maintenance
            _wm = ensure_sunday_maintenance(conn)
            if _wm:
                print(f"✉️  weekly/catchup maintenance: {_wm}")
        except Exception as wm_exc:
            print(f"⚠️  weekly maintenance startup: {wm_exc}")
        try:
            from mail_domain_delete import ensure_domain_delete_schema
            ensure_domain_delete_schema(conn)
        except Exception as dd_exc:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"⚠️  domain delete schema: {dd_exc}")
        conn.commit()
    init_mail_tenant_layer()
    _register_mailing()
    print("✉️  Mikromail app ready (standalone)")


_startup()
