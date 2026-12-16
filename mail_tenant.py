"""Mikromail multi-tenant + platform domain pool.

Tenants own contacts/campaigns/templates.
Domains are platform-owned and allocated to tenants (managed send).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from contextlib import closing
from functools import wraps

from flask import g, jsonify, request, session

from database import (
    execute,
    fetchall,
    fetchone,
    get_db,
    insert_returning_id,
    iso,
    scalar,
    uses_postgres,
    utcnow,
)

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")

TENANT_TABLES = (
    "mail_contacts",
    "mail_contact_tags",
    "mail_templates",
    "mail_campaigns",
    "mail_sends",
    "mail_import_jobs",
    "mail_ivr_rules",
    "mail_ivr_events",
    "mail_crm_notes",
    "mail_crm_tasks",
    "mail_scrub_jobs",
    "mail_suppressions",
    "mail_audit_log",
)


def _table_columns(conn, table: str) -> set:
    try:
        if uses_postgres():
            rows = fetchall(
                conn,
                """
                SELECT column_name AS name FROM information_schema.columns
                WHERE table_name = ? AND table_schema = 'public'
                """,
                (table,),
            )
        else:
            rows = fetchall(conn, f"PRAGMA table_info({table})")
        out = set()
        for r in rows or []:
            d = dict(r)
            out.add((d.get("name") or d.get("column_name") or "").lower())
        return out
    except Exception:
        return set()


def _add_column(conn, table: str, col_def: str):
    try:
        execute(conn, f"ALTER TABLE {table} ADD COLUMN {col_def}")
        conn.commit()
    except Exception:
        # ROLLBACK ÇOK ÖNEMLİ: bu helper ensure_tenant_schema içinde onlarca
        # kolon eklemek için art arda çağrılıyor (mail_domains, mail_tenant_users,
        # mail_tenants, TENANT_TABLES döngüsü...). Rollback yapılmadan sadece
        # exception yutulursa Postgres transaction'ı "aborted" kalır ve AYNI
        # conn ile yapılan SONRAKİ tüm sorgular (default tenant bootstrap dahil)
        # "current transaction is aborted" ile sessizce arka arkaya patlar.
        try:
            conn.rollback()
        except Exception:
            pass


def mailing_secret_key() -> bytes:
    raw = (os.environ.get("MAILING_SECRET_KEY") or os.environ.get("SECRET_KEY") or "dev-mail-secret").encode()
    return hashlib.sha256(raw).digest()


def encrypt_secret(plain: str) -> str:
    """Lightweight encrypt (HMAC-masked XOR stream). Prefix enc:v1:"""
    if plain is None:
        return ""
    text = str(plain)
    if not text:
        return ""
    if text.startswith("enc:v1:"):
        return text
    key = mailing_secret_key()
    data = text.encode("utf-8")
    out = bytearray()
    for i, b in enumerate(data):
        out.append(b ^ key[i % len(key)] ^ ((i * 17) & 0xFF))
    mac = hmac.new(key, bytes(out), hashlib.sha256).digest()[:16]
    return "enc:v1:" + base64.urlsafe_b64encode(mac + bytes(out)).decode("ascii")


def decrypt_secret(blob: str) -> str:
    if not blob:
        return ""
    text = str(blob)
    if not text.startswith("enc:v1:"):
        return text
    key = mailing_secret_key()
    try:
        raw = base64.urlsafe_b64decode(text[7:].encode("ascii"))
        mac, data = raw[:16], raw[16:]
        expect = hmac.new(key, data, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expect):
            return ""
        out = bytearray()
        for i, b in enumerate(data):
            out.append(b ^ key[i % len(key)] ^ ((i * 17) & 0xFF))
        return out.decode("utf-8")
    except Exception:
        return ""


def ensure_tenant_schema(conn) -> None:
    """Create tenant/domain-pool tables and add tenant_id columns."""
    now = iso(utcnow())
    if uses_postgres():
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS mail_tenants (
                id SERIAL PRIMARY KEY,
                slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                plan TEXT NOT NULL DEFAULT 'starter',
                max_contacts INTEGER NOT NULL DEFAULT 500000,
                max_sends_day INTEGER NOT NULL DEFAULT 50000,
                max_domains INTEGER NOT NULL DEFAULT 5,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_tenant_users (
                id SERIAL PRIMARY KEY,
                tenant_id INTEGER NOT NULL REFERENCES mail_tenants(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'operator',
                permissions TEXT NOT NULL DEFAULT '[]',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(tenant_id, username)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_superadmins (
                id SERIAL PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_domain_allocations (
                id SERIAL PRIMARY KEY,
                domain_id INTEGER NOT NULL REFERENCES mail_domains(id) ON DELETE CASCADE,
                tenant_id INTEGER NOT NULL REFERENCES mail_tenants(id) ON DELETE CASCADE,
                exclusive INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(domain_id, tenant_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_usage_daily (
                id SERIAL PRIMARY KEY,
                tenant_id INTEGER NOT NULL REFERENCES mail_tenants(id) ON DELETE CASCADE,
                day TEXT NOT NULL,
                sent_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(tenant_id, day)
            )
            """,
        ]
    else:
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS mail_tenants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                plan TEXT NOT NULL DEFAULT 'starter',
                max_contacts INTEGER NOT NULL DEFAULT 500000,
                max_sends_day INTEGER NOT NULL DEFAULT 50000,
                max_domains INTEGER NOT NULL DEFAULT 5,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_tenant_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id INTEGER NOT NULL REFERENCES mail_tenants(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'operator',
                permissions TEXT NOT NULL DEFAULT '[]',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(tenant_id, username)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_superadmins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_domain_allocations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                domain_id INTEGER NOT NULL REFERENCES mail_domains(id) ON DELETE CASCADE,
                tenant_id INTEGER NOT NULL REFERENCES mail_tenants(id) ON DELETE CASCADE,
                exclusive INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(domain_id, tenant_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mail_usage_daily (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tenant_id INTEGER NOT NULL REFERENCES mail_tenants(id) ON DELETE CASCADE,
                day TEXT NOT NULL,
                sent_count INTEGER NOT NULL DEFAULT 0,
                failed_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(tenant_id, day)
            )
            """,
        ]
    for sql in stmts:
        try:
            execute(conn, sql)
            conn.commit()
        except Exception as exc:
            # Rollback şart — aksi halde bu CREATE TABLE başarısız olursa
            # (örn. FK referansı henüz yoksa) transaction "aborted" kalır ve
            # aşağıdaki TÜM kolon migration'ları + tenant bootstrap sessizce
            # "current transaction is aborted" ile art arda başarısız olur.
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"⚠️  tenant schema: {exc}")

    # Domain pool columns on mail_domains
    dom_cols = _table_columns(conn, "mail_domains")
    for col, typ in (
        ("warm_status", "TEXT NOT NULL DEFAULT 'cold'"),
        ("warm_day", "INTEGER NOT NULL DEFAULT 0"),
        ("daily_cap", "INTEGER NOT NULL DEFAULT 500"),
        ("hourly_cap", "INTEGER NOT NULL DEFAULT 50"),
        ("health_score", "INTEGER NOT NULL DEFAULT 100"),
        ("smtp_password_enc", "TEXT NOT NULL DEFAULT ''"),
        ("platform_owned", "INTEGER NOT NULL DEFAULT 1"),
        # legacy = mevcut ısınmış havuz; new = yeni eklenen ısıtma domainleri
        ("warmup_cohort", "TEXT NOT NULL DEFAULT 'new'"),
        # bulk = toplu kampanya, tx = sadece OTP / işlem maili
        ("purpose", "TEXT NOT NULL DEFAULT 'bulk'"),
        # Otomatik pause'un NEDENİ (bounce_rate=... / fail_rate=... vb.) —
        # önceden sadece server log'una yazılıyordu, panelde hiç görünmüyordu;
        # bir domain paused olduğunda kullanıcı NEDEN olduğunu göremiyordu.
        ("health_note", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col not in dom_cols:
            _add_column(conn, "mail_domains", f"{col} {typ}")
    try:
        _legacy = (
            "vipozelileti.com",
            "vippozelileti.com",
            "vipppozelileti.com",
            "vipileti.com",
            "pronetmail.com",
        )
        ph = ",".join(["?"] * len(_legacy))
        execute(
            conn,
            f"""
            UPDATE mail_domains
            SET warmup_cohort = 'legacy'
            WHERE LOWER(domain) IN ({ph})
              AND COALESCE(NULLIF(warmup_cohort, ''), 'new') = 'new'
            """,
            _legacy,
        )
    except Exception as exc:
        print(f"⚠️  warmup_cohort bootstrap: {exc}")

    # Firma kullanıcı güvenliği: her hesap ilk girişte şifre değiştirmeye VE
    # Google Authenticator (TOTP) kurmaya zorlanır — must_change_password /
    # totp_enabled ikisi de 1'e ulaşmadan tam oturum (mail_logged_in) hiç
    # açılmaz (bkz mailing_app.py api_login / partial-session akışı).
    # DEFAULT 1 / DEFAULT 0 ekleme sırasında MEVCUT satırlara da uygulanır —
    # bu kasıtlı: süper adminin açtığı her hesap için istenen kural.
    tu_cols = _table_columns(conn, "mail_tenant_users")
    if "must_change_password" not in tu_cols:
        _add_column(conn, "mail_tenant_users", "must_change_password INTEGER NOT NULL DEFAULT 1")
    if "totp_secret" not in tu_cols:
        _add_column(conn, "mail_tenant_users", "totp_secret TEXT NOT NULL DEFAULT ''")
    if "totp_enabled" not in tu_cols:
        _add_column(conn, "mail_tenant_users", "totp_enabled INTEGER NOT NULL DEFAULT 0")

    # Gecmis veri gizleme kesim noktasi — set edilirse (NULL degilse) o tenant'in
    # NON-superadmin oturumlari SADECE created_at >= data_visible_from olan
    # kampanya/rapor/gonderim/dashboard rakamlarini gorur. Superadmin/impersonation
    # bundan hic etkilenmez, her zaman tam gecmisi gorur. Varsayilan NULL = kisitlama yok.
    tenant_cols = _table_columns(conn, "mail_tenants")
    if "data_visible_from" not in tenant_cols:
        _add_column(conn, "mail_tenants", "data_visible_from TEXT")

    for table in TENANT_TABLES:
        cols = _table_columns(conn, table)
        if not cols:
            continue
        if "tenant_id" not in cols:
            _add_column(conn, table, "tenant_id INTEGER NOT NULL DEFAULT 1")
            try:
                execute(conn, f"UPDATE {table} SET tenant_id = 1 WHERE tenant_id IS NULL OR tenant_id = 0")
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
        try:
            execute(conn, f"CREATE INDEX IF NOT EXISTS idx_{table}_tenant ON {table}(tenant_id)")
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    # Çağrı merkezi: şablon ve gönderim kişiye yazılır. NULL = eski kayıt
    # (çatı yöneticisi ve süper admin görür; üye görmez). Mevcut satırlar
    # doldurulmaz — başka firmaların geçmişi yerinde kalır.
    for table, col in (
        ("mail_templates", "owner_user_id"),
        ("mail_campaigns", "actor_user_id"),
        ("mail_sends", "actor_user_id"),
    ):
        cols = _table_columns(conn, table)
        if not cols:
            continue
        if col not in cols:
            _add_column(conn, table, f"{col} INTEGER")
        try:
            execute(conn, f"CREATE INDEX IF NOT EXISTS idx_{table}_{col} ON {table}({col})")
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    # Bootstrap default tenant
    if not fetchone(conn, "SELECT id FROM mail_tenants WHERE slug = ?", ("makro",)):
        try:
            insert_returning_id(
                conn,
                """
                INSERT INTO mail_tenants
                (slug, name, status, plan, max_contacts, max_sends_day, max_domains, notes, created_at, updated_at)
                VALUES (?, ?, 'active', 'platform', 5000000, 500000, 50, ?, ?, ?)
                """,
                ("makro", "Makro", "Platform tenant (migrated)", now, now),
            )
            conn.commit()
        except Exception as exc:
            # Birden fazla worker aynı anda boot ederse (slug UNIQUE) ikinci
            # INSERT çakışabilir — rollback yapılmazsa altındaki superadmin
            # bootstrap / repair çağrıları da sessizce patlardı.
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"⚠️  makro tenant bootstrap: {exc}")
    # ESKİ BUG: her ensure’da “makro tahsisi yoksa ekle” → X ile silinen makro geri geliyordu.
    # Artık otomatik tahsis YOK; operatör Domain havuzu’ndan elle bağlar.
    try:
        from database import get_mail_setting, upsert_mail_setting

        boot_flag = "makro_domain_alloc_bootstrap_v2"
        if (get_mail_setting(conn, boot_flag, "") or "").strip() != "1":
            upsert_mail_setting(conn, boot_flag, "1")
    except Exception:
        pass
    try:
        execute(conn, "UPDATE mail_domains SET platform_owned = 1 WHERE platform_owned IS NULL")
        execute(
            conn,
            "UPDATE mail_domains SET warm_status = COALESCE(NULLIF(warm_status, ''), 'cold')",
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    try:
        heal_ready_domains(conn)
    except Exception as exc:
        print(f"⚠️  heal_ready_domains: {exc}")

    # Superadmin şifresi Render env ile senkron. Eski davranış tablo doluysa
    # env'i yok sayıyordu — dashboard'da şifre değişince giriş eski kalıyordu.
    _ensure_mail_superadmin_from_env(conn, now)

    _strip_settings_permission_from_tenant_users(conn)


def _ensure_mail_superadmin_from_env(conn, now) -> None:
    """Render Environment şifresini mail_superadmins ile her boot'ta eşle.

    Makro panel `ensure_primary_admin` gibi: env değişince restart yeterli.
    Tablo boşken insert, doluyken aynı username'in hash'ini güncelle.
    Env boşsa (yerel/dev) mevcut hash'e dokunma.
    """
    from werkzeug.security import generate_password_hash

    user = (
        os.environ.get("MAILING_SUPERADMIN_USER")
        or os.environ.get("ADMIN_USERNAME")
        or ""
    ).strip()
    pw = (
        os.environ.get("MAILING_SUPERADMIN_PASSWORD")
        or os.environ.get("ADMIN_PASSWORD")
        or ""
    ).strip()
    if not user or not pw:
        return
    username = user.lower()
    ph = generate_password_hash(pw, method="pbkdf2:sha256")
    try:
        row = fetchone(
            conn,
            "SELECT id FROM mail_superadmins WHERE LOWER(username) = ?",
            (username,),
        )
        if row:
            execute(
                conn,
                "UPDATE mail_superadmins SET password_hash = ?, active = 1, display_name = COALESCE(NULLIF(display_name, ''), ?) WHERE LOWER(username) = ?",
                (ph, user, username),
            )
        else:
            insert_returning_id(
                conn,
                """
                INSERT INTO mail_superadmins (username, password_hash, display_name, active, created_at)
                VALUES (?, ?, ?, 1, ?)
                """,
                (username, ph, user, now),
            )
        conn.commit()
        print(f"✉️  Mikromail superadmin env sync: {username}")
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"⚠️  superadmin env sync: {exc}")


def _strip_settings_permission_from_tenant_users(conn) -> None:
    """"mailing.settings" hiçbir firma kullanıcısında kalmasın — eski satırlar
    (bu izin varsayılan listedeyken oluşturulmuş) burada temizlenir. Backend'de
    ayrıca sert blok var, bu sadece UI/veri hijyeni içindir."""
    import json

    try:
        rows = fetchall(
            conn,
            "SELECT id, permissions FROM mail_tenant_users WHERE permissions LIKE '%mailing.settings%'",
        ) or []
    except Exception:
        return
    for r in rows:
        try:
            perms = json.loads(r["permissions"] or "[]")
        except Exception:
            continue
        if "mailing.settings" not in perms:
            continue
        cleaned = [p for p in perms if p != "mailing.settings"]
        try:
            execute(
                conn,
                "UPDATE mail_tenant_users SET permissions = ? WHERE id = ?",
                (json.dumps(cleaned), int(r["id"])),
            )
        except Exception:
            pass
    try:
        conn.commit()
    except Exception:
        pass


def _repair_bizzo_template_ownership(conn) -> int:
    """Bizzo marka şablonları (seed'de "Bizzo · " önekiyle oluşturulur) tenant_id
    sütununun DEFAULT'u yüzünden yanlış tenant'ta (genelde makro) kalmış olabilir
    — INSERT'lerde tenant_id hiç belirtilmiyordu. 'bizzo' slug'lı bir tenant
    gerçekten varsa bu şablonları ona taşır; yoksa hiçbir şey yapmaz (dokunmadan
    geçer, tek-tenant kurulumları bozmaz)."""
    try:
        bizzo = fetchone(conn, "SELECT id FROM mail_tenants WHERE slug = ?", ("bizzo",))
        if not bizzo:
            return 0
        bizzo_id = int(bizzo["id"])
        cols = _table_columns(conn, "mail_templates")
        if "tenant_id" not in cols:
            return 0
        rows = fetchall(
            conn,
            "SELECT id FROM mail_templates WHERE name LIKE 'Bizzo%' AND (tenant_id IS NULL OR tenant_id != ?)",
            (bizzo_id,),
        ) or []
        if not rows:
            return 0
        for r in rows:
            execute(conn, "UPDATE mail_templates SET tenant_id = ? WHERE id = ?", (bizzo_id, int(r["id"])))
        conn.commit()
        print(f"✉️  Bizzo şablon sahipliği düzeltildi: {len(rows)} şablon → tenant_id={bizzo_id}")
        return len(rows)
    except Exception as exc:
        print(f"⚠️  Bizzo template ownership repair: {exc}")
        return 0


_STALE_DOMAIN_NOTES = (
    "NS henüz yönlendirilmedi",
    "ns henüz yönlendirilmedi",
)


def domain_has_smtp(row) -> bool:
    if not row:
        return False
    d = dict(row) if not isinstance(row, dict) else row
    if d.get("smtp_config_id"):
        return True
    plain = str(d.get("smtp_password") or "").strip()
    enc = str(d.get("smtp_password_enc") or "").strip()
    if plain and not plain.startswith("enc:v1:"):
        return True
    return bool(enc)


def heal_ready_domains(conn) -> int:
    """SMTP şifresi kayıtlı domainleri pending/unconfigured seed durumundan çıkar.

    Ayrıca info@vipileti.com gibi yanlış yazılmış domain/from_local kayıtlarını düzelt
    (gönderimde info@info@vipileti.com 535 üretmesin).
    """
    from mail_delivery import normalize_from_local, normalize_mail_domain

    rows = fetchall(
        conn,
        """
        SELECT *
        FROM mail_domains
        """,
    ) or []
    fixed = 0
    for r in rows:
        d = dict(r)
        # Çift @ / info@domain yazımı — SMTP olsun olmasın düzelt
        raw_domain = (d.get("domain") or "").strip()
        raw_local = (d.get("from_local") or "").strip()
        clean_domain = normalize_mail_domain(raw_domain)
        clean_local = normalize_from_local(raw_local or "info")
        if clean_domain and (clean_domain != raw_domain.lower() or "@" in raw_local or raw_local != clean_local):
            execute(
                conn,
                "UPDATE mail_domains SET domain = ?, from_local = ? WHERE id = ?",
                (clean_domain, clean_local, d["id"]),
            )
            fixed += 1
            d["domain"] = clean_domain
            d["from_local"] = clean_local

        if not domain_has_smtp(d):
            continue
        status = (d.get("status") or "").strip().lower()
        dns = (d.get("dns_status") or "").strip().lower()
        notes = (d.get("notes") or "").strip()
        notes_l = notes.lower()
        stale_note = (not notes) or any(s in notes_l for s in _STALE_DOMAIN_NOTES)
        need = status in ("pending", "draft", "") or dns in ("unconfigured", "pending", "") or stale_note
        if not need:
            continue
        new_notes = "" if stale_note else notes
        execute(
            conn,
            """
            UPDATE mail_domains
            SET status = 'active', dns_status = 'ready', notes = ?
            WHERE id = ?
            """,
            (new_notes, d["id"]),
        )
        fixed += 1
    if fixed:
        try:
            conn.commit()
        except Exception:
            pass
    return fixed


def enrich_domain_public(row) -> dict:
    """UI için smtp_password_set + okunabilir durum alanları."""
    d = dict(row) if row else {}
    ready = domain_has_smtp(d)
    d["smtp_password_set"] = ready
    d.pop("smtp_password", None)
    d.pop("smtp_password_enc", None)
    if ready:
        if (d.get("dns_status") or "").lower() in ("unconfigured", "pending", ""):
            d["dns_status"] = "ready"
        if (d.get("status") or "").lower() in ("pending", "draft", ""):
            d["status"] = "active"
        note = (d.get("notes") or "").strip()
        if any(s in note.lower() for s in _STALE_DOMAIN_NOTES):
            d["notes"] = ""
        d["ready"] = True
        d["display_status"] = "ready"
    else:
        d["ready"] = False
        d["display_status"] = (d.get("dns_status") or d.get("status") or "unconfigured")
    return d


def current_tenant_id():
    if getattr(g, "mail_is_superadmin", False):
        # Superadmin may impersonate via header / session
        hdr = (request.headers.get("X-Tenant-Id") or "").strip()
        if hdr.isdigit():
            return int(hdr)
        sid = session.get("mail_tenant_id")
        if sid:
            return int(sid)
        return None
    tid = session.get("mail_tenant_id") or getattr(g, "mail_tenant_id", None)
    return int(tid) if tid else None


def _tenant_session_still_open() -> bool:
    """Kapalı veya silinmiş üye oturumu bir sonraki istekte düşer.

    Süper admin ve firma seçilmemiş oturum bu kontrole girmez.
    Sorgu hatasında paneli kilitlememek için oturum açık kalır.
    """
    if session.get("mail_is_superadmin"):
        return True
    raw_uid = session.get("mail_user_id")
    raw_tid = session.get("mail_tenant_id")
    if not raw_uid or not raw_tid:
        return True
    try:
        uid = int(raw_uid)
        tid = int(raw_tid)
    except (TypeError, ValueError):
        return True
    try:
        with closing(get_db()) as conn:
            row = fetchone(
                conn,
                "SELECT active FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
                (uid, tid),
            )
    except Exception as exc:
        print(f"⚠️  üye oturum kontrolü: {exc}")
        return True
    if not row or not int(row["active"] or 0):
        return False
    return True


def require_mail_login(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("mail_logged_in"):
            if (request.path or "").startswith("/api/"):
                return jsonify({"error": "Oturum gerekli."}), 401
            from flask import redirect, url_for

            return redirect("/login")
        if not _tenant_session_still_open():
            session.clear()
            if (request.path or "").startswith("/api/"):
                return jsonify({"error": "Bu hesabın girişi kapalı."}), 403
            from flask import redirect

            return redirect("/login")
        g.mail_is_superadmin = bool(session.get("mail_is_superadmin"))
        g.mail_tenant_id = session.get("mail_tenant_id")
        g.mail_username = session.get("mail_username")
        return view(*args, **kwargs)

    return wrapped


def require_superadmin(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("mail_logged_in") or not session.get("mail_is_superadmin"):
            return jsonify({"error": "Süper admin gerekli."}), 403
        return view(*args, **kwargs)

    return wrapped


# Çatının tamamını gören roller. operator/owner eski firmalarda durur;
# onların görünürlüğü değişmez. Yeni çağrı merkezi hesabı member veya team_admin.
ROOF_WIDE_ROLES = frozenset({"owner", "team_admin", "admin", "operator"})
# Üye alt paneli açabilen ve şablonu bir üyenin paneline yazabilen çatı rolleri.
# Operatör çatıyı görür; hesap açmaz.
ROOF_ADMIN_ROLES = frozenset({"owner", "team_admin", "admin"})
_KNOWN_TENANT_ROLES = frozenset({"owner", "team_admin", "admin", "operator", "member"})
_ROLE_ALIASES = {
    "ekip_yoneticisi": "team_admin",
    "ekip-yoneticisi": "team_admin",
    "teamadmin": "team_admin",
    "uye": "member",
    "üye": "member",
}


def normalize_tenant_role(raw, *, default: str = "member") -> str:
    role = (raw or "").strip().lower().replace(" ", "_")
    role = _ROLE_ALIASES.get(role, role)
    if not role:
        return default
    if role not in _KNOWN_TENANT_ROLES:
        raise ValueError("Rol ekip yöneticisi veya üye olmalı.")
    return role


def role_label(role) -> str:
    role = (role or "").strip().lower()
    if role == "member":
        return "Üye"
    if role == "operator":
        return "Operatör"
    if role in ("owner", "team_admin", "admin"):
        return "Ekip yöneticisi"
    if role == "superadmin":
        return "Süper admin"
    return role or ""


def _session_user_id():
    raw = session.get("mail_user_id")
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


class MailScope:
    """Kim neyi görür: üye yalnız kendini, ekip yöneticisi ve süper admin çatıyı."""

    __slots__ = ("tenant_id", "member_user_id", "is_superadmin", "actor_user_id", "sees_roof")

    def __init__(self, tenant_id, member_user_id, is_superadmin, actor_user_id, sees_roof):
        self.tenant_id = tenant_id
        self.member_user_id = member_user_id
        self.is_superadmin = is_superadmin
        self.actor_user_id = actor_user_id
        self.sees_roof = sees_roof

    @property
    def must_deny(self) -> bool:
        if self.is_superadmin:
            return False
        if not self.tenant_id:
            return True
        if not self.sees_roof and not self.member_user_id:
            return True
        return False


def mail_scope() -> MailScope:
    is_sa = bool(session.get("mail_is_superadmin"))
    tid = current_tenant_id()
    role = (session.get("mail_role") or "").strip().lower()
    uid = None if is_sa else _session_user_id()
    sees_roof = is_sa or role in ROOF_WIDE_ROLES
    member_id = None if sees_roof else uid
    return MailScope(tid, member_id, is_sa, uid, sees_roof)


def current_actor_user_id():
    """Şablon/kampanya üstüne yazılacak firma kullanıcısı. Süper adminde yok."""
    return mail_scope().actor_user_id


def session_can_manage_members() -> bool:
    """Çatı yöneticisi veya süper admin üye alt paneli açabilir."""
    if session.get("mail_is_superadmin"):
        return True
    return (session.get("mail_role") or "").strip().lower() in ROOF_ADMIN_ROLES


class OwnerUnchanged:
    """PATCH gövdesinde owner_user_id yoksa sahip değişmez."""


def resolve_template_owner(conn, scope: MailScope, requested, *, explicit: bool, creating: bool):
    """Şablonun owner_user_id değeri.

    Üye yalnız kendine yazar. Ekip yöneticisi ve süper admin, firmadaki bir
    üyeyi seçerse şablon o üyenin panelinde görünür. Seçim yoksa eski davranış:
    yazan kişinin kendi kimliği (süper adminde boş).
    """
    if scope.member_user_id:
        if explicit and requested not in (None, "", 0, "0"):
            try:
                want = int(requested)
            except (TypeError, ValueError):
                raise PermissionError("Başka üyenin paneline şablon yazamazsın.")
            if want != int(scope.member_user_id):
                raise PermissionError("Başka üyenin paneline şablon yazamazsın.")
        if creating:
            return int(scope.member_user_id)
        return OwnerUnchanged()

    if not explicit or requested in (None, "", 0, "0"):
        if creating:
            return current_actor_user_id()
        return OwnerUnchanged()

    if not session_can_manage_members():
        raise PermissionError("Şablonu üyeye yazmak için ekip yöneticisi gerekir.")
    if not scope.tenant_id:
        raise ValueError("Süper admin: üstten firma seç, sonra şablonu üyeye yaz.")
    try:
        uid = int(requested)
    except (TypeError, ValueError):
        raise ValueError("Geçersiz üye.")
    row = fetchone(
        conn,
        "SELECT id, tenant_id, role, active FROM mail_tenant_users WHERE id = ?",
        (uid,),
    )
    if not row or int(row["tenant_id"]) != int(scope.tenant_id):
        raise PermissionError("Bu üye bu firmada yok.")
    if (row["role"] or "") != "member":
        raise ValueError("Şablon yalnız bir üye paneline yazılır.")
    if not int(row["active"] or 0):
        raise ValueError("Bu üye pasif.")
    return uid


def _as_int(val):
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def template_in_scope(row, scope: MailScope) -> bool:
    if not row:
        return False
    if scope.is_superadmin and not scope.tenant_id:
        return True
    if not scope.tenant_id:
        return False
    row_tid = _as_int(row.get("tenant_id") if isinstance(row, dict) else dict(row).get("tenant_id"))
    if row_tid is None or row_tid != int(scope.tenant_id):
        return False
    if scope.member_user_id:
        owner = _as_int(row.get("owner_user_id") if isinstance(row, dict) else dict(row).get("owner_user_id"))
        return owner is not None and owner == int(scope.member_user_id)
    return True


def campaign_in_scope(row, scope: MailScope) -> bool:
    if not row:
        return False
    data = row if isinstance(row, dict) else dict(row)
    if scope.is_superadmin and not scope.tenant_id:
        return True
    if not scope.tenant_id:
        return False
    row_tid = _as_int(data.get("tenant_id"))
    if row_tid is None or row_tid != int(scope.tenant_id):
        return False
    if scope.member_user_id:
        actor = _as_int(data.get("actor_user_id"))
        return actor is not None and actor == int(scope.member_user_id)
    return True


def template_list_filter(scope: MailScope):
    clauses = []
    params = []
    if scope.tenant_id:
        clauses.append("t.tenant_id = ?")
        params.append(int(scope.tenant_id))
    if scope.member_user_id:
        clauses.append("t.owner_user_id = ?")
        params.append(int(scope.member_user_id))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def send_visibility_sql(tenant_id, member_user_id, alias: str = ""):
    """Gönderim sorgusuna eklenecek AND parçası (başında AND yok).

    Çatı: kampanyası veya kontağı bu firmada olan gönderimler (eski liste kuralı).
    Üye: ayrıca kendi actor'ı veya kendi kampanyası.
    İkisi de boşsa (süper admin, firma seçili değil) filtre yok.
    """
    a = alias or ""
    parts = []
    params = []
    if tenant_id:
        parts.append(
            f"({a}campaign_id IN (SELECT id FROM mail_campaigns WHERE tenant_id = ?)"
            f" OR {a}contact_id IN (SELECT id FROM mail_contacts WHERE tenant_id = ?))"
        )
        params.extend([int(tenant_id), int(tenant_id)])
    if member_user_id:
        parts.append(
            f"({a}actor_user_id = ?"
            f" OR {a}campaign_id IN (SELECT id FROM mail_campaigns WHERE actor_user_id = ?))"
        )
        params.extend([int(member_user_id), int(member_user_id)])
    return " AND ".join(parts), params


def stamp_send_owner(conn, send_id, *, tenant_id=None, actor_user_id=None) -> None:
    """Yeni gönderim satırına firma ve kişiyi yazar. Geçmiş satırlara dokunmaz."""
    if not send_id:
        return
    cols = _table_columns(conn, "mail_sends")
    sets = []
    params = []
    if tenant_id and "tenant_id" in cols:
        sets.append("tenant_id = ?")
        params.append(int(tenant_id))
    if actor_user_id and "actor_user_id" in cols:
        sets.append("actor_user_id = ?")
        params.append(int(actor_user_id))
    if not sets:
        return
    params.append(int(send_id))
    execute(conn, f"UPDATE mail_sends SET {', '.join(sets)} WHERE id = ?", tuple(params))


def annotate_user_labels(conn, rows, id_key="actor_user_id", out_key="actor_label"):
    ids = []
    for r in rows or []:
        n = _as_int(r.get(id_key))
        if n:
            ids.append(n)
    labels = {}
    if ids:
        uniq = sorted(set(ids))
        ph = ",".join(["?"] * len(uniq))
        try:
            users = fetchall(
                conn,
                f"SELECT id, username, display_name FROM mail_tenant_users WHERE id IN ({ph})",
                tuple(uniq),
            ) or []
            for u in users:
                d = dict(u)
                labels[int(d["id"])] = (d.get("display_name") or "").strip() or (d.get("username") or "")
        except Exception:
            labels = {}
    for r in rows or []:
        n = _as_int(r.get(id_key))
        r[out_key] = labels.get(n, "") if n else ""
    return rows


def annotate_send_actors(conn, rows):
    """Gönderim satırında kişi yoksa kampanyanın actor'ını gösterir."""
    if not rows:
        return rows
    need = []
    for r in rows:
        if not _as_int(r.get("actor_user_id")) and _as_int(r.get("campaign_id")):
            need.append(int(r["campaign_id"]))
    camp_actor = {}
    if need:
        uniq = sorted(set(need))
        ph = ",".join(["?"] * len(uniq))
        try:
            found = fetchall(
                conn,
                f"SELECT id, actor_user_id FROM mail_campaigns WHERE id IN ({ph})",
                tuple(uniq),
            ) or []
            for c in found:
                d = dict(c)
                camp_actor[int(d["id"])] = d.get("actor_user_id")
        except Exception:
            camp_actor = {}
    for r in rows:
        if not _as_int(r.get("actor_user_id")):
            cid = _as_int(r.get("campaign_id"))
            if cid and camp_actor.get(cid):
                r["actor_user_id"] = camp_actor.get(cid)
    return annotate_user_labels(conn, rows)


def tenant_active(conn, tenant_id: int) -> bool:
    row = fetchone(conn, "SELECT status FROM mail_tenants WHERE id = ?", (tenant_id,))
    return bool(row) and (row["status"] or "") == "active"


def domain_allocated_to_tenant(conn, domain_id: int, tenant_id: int) -> bool:
    n = scalar(
        conn,
        "SELECT COUNT(*) FROM mail_domain_allocations WHERE domain_id = ? AND tenant_id = ?",
        (domain_id, tenant_id),
    )
    return bool(n)


def list_allocated_domains(conn, tenant_id: int):
    return fetchall(
        conn,
        """
        SELECT d.* FROM mail_domains d
        JOIN mail_domain_allocations a ON a.domain_id = d.id
        WHERE a.tenant_id = ?
        ORDER BY d.id ASC
        """,
        (tenant_id,),
    )


def assert_tenant_domain(conn, domain_id: int, tenant_id: int | None):
    """Raise PermissionError if tenant cannot use domain."""
    if tenant_id is None:
        # superadmin without impersonation: allow any platform domain
        row = fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (domain_id,))
        if not row:
            raise PermissionError("Domain bulunamadı.")
        return
    if not domain_allocated_to_tenant(conn, domain_id, tenant_id):
        raise PermissionError("Bu domain tenant'a tahsis edilmemiş.")


def bump_usage(conn, tenant_id: int, *, sent: int = 0, failed: int = 0):
    if not tenant_id:
        return
    day = iso(utcnow())[:10]
    if uses_postgres():
        execute(
            conn,
            """
            INSERT INTO mail_usage_daily (tenant_id, day, sent_count, failed_count)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (tenant_id, day) DO UPDATE SET
                sent_count = mail_usage_daily.sent_count + EXCLUDED.sent_count,
                failed_count = mail_usage_daily.failed_count + EXCLUDED.failed_count
            """,
            (tenant_id, day, int(sent), int(failed)),
        )
    else:
        row = fetchone(
            conn,
            "SELECT id, sent_count, failed_count FROM mail_usage_daily WHERE tenant_id = ? AND day = ?",
            (tenant_id, day),
        )
        if row:
            execute(
                conn,
                "UPDATE mail_usage_daily SET sent_count = ?, failed_count = ? WHERE id = ?",
                (int(row["sent_count"] or 0) + int(sent), int(row["failed_count"] or 0) + int(failed), row["id"]),
            )
        else:
            insert_returning_id(
                conn,
                "INSERT INTO mail_usage_daily (tenant_id, day, sent_count, failed_count) VALUES (?, ?, ?, ?)",
                (tenant_id, day, int(sent), int(failed)),
            )


def tenant_send_allowed(conn, tenant_id: int) -> tuple[bool, str]:
    row = fetchone(conn, "SELECT * FROM mail_tenants WHERE id = ?", (tenant_id,))
    if not row:
        return False, "Tenant yok."
    if (row["status"] or "") != "active":
        return False, "Tenant askıda."
    day = iso(utcnow())[:10]
    used = int(
        scalar(
            conn,
            "SELECT sent_count FROM mail_usage_daily WHERE tenant_id = ? AND day = ?",
            (tenant_id, day),
        )
        or 0
    )
    cap = int(row["max_sends_day"] or 0)
    if cap and used >= cap:
        return False, f"Günlük gönderim kotası doldu ({cap})."
    try:
        from mail_credit import can_consume
        ok_c, c_err, _ = can_consume(conn, 1, tenant_id=int(tenant_id))
        if not ok_c:
            return False, c_err
    except Exception:
        pass
    return True, ""


def normalize_slug(raw: str) -> str:
    s = (raw or "").strip().lower().replace("_", "-")
    s = re.sub(r"[^a-z0-9-]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s


def create_tenant(conn, *, slug: str, name: str, plan: str = "starter",
                  max_contacts: int = 500000, max_sends_day: int = 50000,
                  max_domains: int = 3, notes: str = "") -> int:
    slug = normalize_slug(slug)
    if not SLUG_RE.match(slug):
        raise ValueError("Geçersiz slug.")
    now = iso(utcnow())
    return insert_returning_id(
        conn,
        """
        INSERT INTO mail_tenants
        (slug, name, status, plan, max_contacts, max_sends_day, max_domains, notes, created_at, updated_at)
        VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)
        """,
        (slug, name.strip(), plan, max_contacts, max_sends_day, max_domains, notes or "", now, now),
    )


DEFAULT_TENANT_PERMISSIONS = [
    "module.mailing",
    "mailing.dashboard", "mailing.crm", "mailing.relations",
    "mailing.templates", "mailing.campaigns", "mailing.ivr",
    "mailing.reports",
]
# NOT: "mailing.settings" bilerek YOK — Sistem Ayarları (SMTP/domain/scrub) SADECE
# süper admin hesabında olur, firma kullanıcısına asla verilmez (backend'de de
# _mail_permission_required ayrıca sert bloklar, bkz mailing_app.py).


def create_tenant_user(conn, tenant_id: int, username: str, password: str, *,
                       role: str = "owner", display_name: str = "",
                       permissions: list | None = None) -> int:
    from werkzeug.security import generate_password_hash
    import json

    now = iso(utcnow())
    role = normalize_tenant_role(role, default="owner")
    perms = json.dumps(permissions if permissions is not None else DEFAULT_TENANT_PERMISSIONS)
    return insert_returning_id(
        conn,
        """
        INSERT INTO mail_tenant_users
        (tenant_id, username, password_hash, display_name, role, permissions, active,
         must_change_password, totp_secret, totp_enabled, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 1, 1, '', 0, ?, ?)
        """,
        (
            tenant_id,
            username.strip().lower(),
            generate_password_hash(password, method="pbkdf2:sha256"),
            display_name or username,
            role,
            perms,
            now,
            now,
        ),
    )


def list_tenant_users(conn, tenant_id: int):
    return fetchall(
        conn,
        "SELECT id, tenant_id, username, display_name, role, permissions, active, "
        "must_change_password, totp_enabled, "
        "created_at, updated_at FROM mail_tenant_users WHERE tenant_id = ? ORDER BY id ASC",
        (int(tenant_id),),
    )


def update_tenant_user(conn, tenant_id: int, user_id: int, *, username: str | None = None,
                       display_name: str | None = None, active: bool | None = None,
                       permissions: list | None = None, role: str | None = None) -> None:
    import json

    row = fetchone(
        conn,
        "SELECT * FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
        (int(user_id), int(tenant_id)),
    )
    if not row:
        raise ValueError("Kullanıcı bulunamadı.")
    new_role = row["role"]
    if role is not None:
        new_role = normalize_tenant_role(role)
        # Ekip yöneticisi seçimi, firmanın ilk owner hesabını owner bırakır.
        if new_role == "team_admin" and (row["role"] or "") == "owner":
            new_role = "owner"
    new_username = row["username"]
    if username is not None:
        new_username = username.strip().lower()
        if not new_username:
            raise ValueError("Kullanıcı adı boş olamaz.")
        dupe = fetchone(
            conn,
            "SELECT id FROM mail_tenant_users WHERE tenant_id = ? AND LOWER(username) = ? AND id != ?",
            (int(tenant_id), new_username, int(user_id)),
        )
        if dupe:
            raise ValueError("Bu kullanıcı adı bu firmada zaten kayıtlı.")
    new_display = display_name if display_name is not None else row["display_name"]
    new_active = int(bool(active)) if active is not None else row["active"]
    new_perms = json.dumps(permissions) if permissions is not None else row["permissions"]
    now = iso(utcnow())
    execute(
        conn,
        """
        UPDATE mail_tenant_users
        SET username = ?, display_name = ?, active = ?, permissions = ?, role = ?, updated_at = ?
        WHERE id = ? AND tenant_id = ?
        """,
        (new_username, new_display, new_active, new_perms, new_role, now, int(user_id), int(tenant_id)),
    )


def set_tenant_user_password(conn, tenant_id: int, user_id: int, new_password: str, *,
                             force_change: bool = True) -> None:
    """force_change=True (superadmin'in elle sıfırlaması): kullanıcı bir
    dahaki girişte YENİDEN zorunlu şifre değiştirme adımından geçer — verilen
    şifre sadece geçici bir "anahtar", kullanıcının kendi belirlediği şifre
    değil. Kullanıcının kendi isteğiyle (ilk giriş akışında) şifresini
    değiştirdiği self-service çağrıda force_change=False verilir."""
    from werkzeug.security import generate_password_hash

    if not new_password or len(new_password) < 8:
        raise ValueError("Şifre en az 8 karakter olmalı.")
    row = fetchone(
        conn,
        "SELECT id FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
        (int(user_id), int(tenant_id)),
    )
    if not row:
        raise ValueError("Kullanıcı bulunamadı.")
    now = iso(utcnow())
    execute(
        conn,
        "UPDATE mail_tenant_users SET password_hash = ?, must_change_password = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ?",
        (
            generate_password_hash(new_password, method="pbkdf2:sha256"),
            1 if force_change else 0,
            now,
            int(user_id),
            int(tenant_id),
        ),
    )


def reset_tenant_user_totp(conn, tenant_id: int, user_id: int) -> None:
    """Süper admin bir kullanıcının 2FA'sını sıfırlar (telefon değişti/kaybetti
    vb.) — secret temizlenir, totp_enabled=0 olur; kullanıcı bir dahaki girişte
    QR kodu tekrar okutup Authenticator'ı yeniden kurmak ZORUNDA kalır."""
    row = fetchone(
        conn,
        "SELECT id FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
        (int(user_id), int(tenant_id)),
    )
    if not row:
        raise ValueError("Kullanıcı bulunamadı.")
    now = iso(utcnow())
    execute(
        conn,
        "UPDATE mail_tenant_users SET totp_secret = '', totp_enabled = 0, updated_at = ? "
        "WHERE id = ? AND tenant_id = ?",
        (now, int(user_id), int(tenant_id)),
    )


def delete_tenant_user(conn, tenant_id: int, user_id: int) -> None:
    """Soft-delete: active=0 (denetim icin satir kalir, giris yapamaz)."""
    row = fetchone(
        conn,
        "SELECT id FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
        (int(user_id), int(tenant_id)),
    )
    if not row:
        raise ValueError("Kullanıcı bulunamadı.")
    now = iso(utcnow())
    execute(
        conn,
        "UPDATE mail_tenant_users SET active = 0, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (now, int(user_id), int(tenant_id)),
    )


def _require_member_account(conn, tenant_id: int, user_id: int):
    """Ekip ekranı yalnız bu çatının üye hesabına dokunur. Yönetici ve operatör hariç."""
    row = fetchone(
        conn,
        "SELECT id, role, username, active FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
        (int(user_id), int(tenant_id)),
    )
    if not row:
        raise ValueError("Üye bulunamadı.")
    if (row["role"] or "") != "member":
        raise PermissionError("Yalnız üye hesabı yönetilir.")
    return row


def set_tenant_member_password(conn, tenant_id: int, user_id: int, new_password: str, *,
                               force_change: bool = True) -> None:
    """Çatı yöneticisinin verdiği şifre geçicidir; üye ilk girişte yeniler."""
    _require_member_account(conn, tenant_id, user_id)
    set_tenant_user_password(
        conn, tenant_id, user_id, new_password, force_change=force_change,
    )


def set_tenant_member_active(conn, tenant_id: int, user_id: int, active: bool) -> None:
    """Girişi kapat (active=0) veya yeniden aç. Hesap satırı ve gönderimler durur."""
    _require_member_account(conn, tenant_id, user_id)
    update_tenant_user(conn, tenant_id, user_id, active=bool(active))


def purge_tenant_member(conn, tenant_id: int, user_id: int) -> None:
    """Üye satırını siler. mail_sends, kampanya ve şablon satırlarına dokunmaz."""
    _require_member_account(conn, tenant_id, user_id)
    execute(
        conn,
        "DELETE FROM mail_tenant_users WHERE id = ? AND tenant_id = ? AND role = 'member'",
        (int(user_id), int(tenant_id)),
    )


def get_data_visible_from(conn, tenant_id: int) -> str | None:
    if not tenant_id:
        return None
    row = fetchone(conn, "SELECT data_visible_from FROM mail_tenants WHERE id = ?", (int(tenant_id),))
    val = (row["data_visible_from"] if row else None) or None
    return val.strip() if isinstance(val, str) and val.strip() else None


def set_data_visible_from(conn, tenant_id: int, value: str | None) -> None:
    now = iso(utcnow())
    execute(
        conn,
        "UPDATE mail_tenants SET data_visible_from = ?, updated_at = ? WHERE id = ?",
        ((value or None), now, int(tenant_id)),
    )


def allocate_domain(conn, domain_id: int, tenant_id: int, *, exclusive: bool = False) -> int:
    now = iso(utcnow())
    existing = fetchone(
        conn,
        "SELECT id FROM mail_domain_allocations WHERE domain_id = ? AND tenant_id = ?",
        (domain_id, tenant_id),
    )
    if existing:
        return int(existing["id"])
    return insert_returning_id(
        conn,
        """
        INSERT INTO mail_domain_allocations (domain_id, tenant_id, exclusive, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (domain_id, tenant_id, 1 if exclusive else 0, now),
    )


def deallocate_domain(conn, domain_id: int, tenant_id: int) -> None:
    execute(
        conn,
        "DELETE FROM mail_domain_allocations WHERE domain_id = ? AND tenant_id = ?",
        (domain_id, tenant_id),
    )


def init_mail_tenant_layer():
    with closing(get_db()) as conn:
        ensure_tenant_schema(conn)
        conn.commit()
