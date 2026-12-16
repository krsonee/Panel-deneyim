"""Ekip raporu — geçici SQLite, ağ yok, mail yok.

Üye ve operatör başka kişinin raporunu okuyamaz.
Çağrı yetkilisi yalnız kendi çatısındaki üye ve operatörü görür.
Süper admin her firmayı ve ekip yetkilisinin kendi satırını görür.
"""
import os
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="mikromail-rapor-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("MAILING_SUPERADMIN_USER", None)
os.environ.pop("MAILING_SUPERADMIN_PASSWORD", None)
os.environ.pop("ADMIN_USERNAME", None)
os.environ.pop("ADMIN_PASSWORD", None)
os.environ["MAILING_WORKER_EXTERNAL"] = "1"

import database  # noqa: E402

database.DB_PATH = Path(_TMP) / "rapor.sqlite"

import mailing_app  # noqa: E402
from database import (  # noqa: E402
    execute,
    get_db,
    init_audit_log_schema,
    init_mailing_schema,
    insert_returning_id,
    iso,
    utcnow,
)
from mail_tenant import create_tenant, create_tenant_user, ensure_tenant_schema  # noqa: E402

PERMS = [
    "module.mailing",
    "mailing.dashboard",
    "mailing.templates",
    "mailing.campaigns",
    "mailing.reports",
]


def _login(client, *, tenant_id, user_id, role, username, superadmin=False):
    with client.session_transaction() as sess:
        sess["mail_logged_in"] = True
        sess["mail_is_superadmin"] = superadmin
        sess["mail_tenant_id"] = tenant_id
        sess["mail_user_id"] = user_id
        sess["mail_role"] = role
        sess["mail_username"] = username
        sess["mail_display_name"] = username
        sess["mail_permissions"] = ["*"] if superadmin else list(PERMS)


def _prepare():
    with get_db() as conn:
        init_mailing_schema(conn)
        init_audit_log_schema(conn)
        ensure_tenant_schema(conn)
        conn.commit()


def _send(conn, tenant, actor, email, status, now):
    return insert_returning_id(
        conn,
        """
        INSERT INTO mail_sends (
            channel, campaign_id, contact_id, template_id, domain_id,
            to_email, to_phone, subject, status, provider_msg_id, error,
            opened_at, clicked_at, sent_at, created_at, tenant_id, actor_user_id
        ) VALUES ('bulk', NULL, NULL, NULL, NULL, ?, '', 'konu', ?, '', '', NULL, NULL, ?, ?, ?, ?)
        """,
        (email, status, now, now, tenant, actor),
    )


def _campaign(conn, tenant, actor, name, now):
    return insert_returning_id(
        conn,
        """
        INSERT INTO mail_campaigns
        (name, campaign_type, template_id, status, tag_filter, notes, created_at, updated_at, tenant_id, actor_user_id)
        VALUES (?, 'bulk', NULL, 'done', '', '', ?, ?, ?, ?)
        """,
        (name, now, now, tenant, actor),
    )


def _audit(conn, actor, action, detail, now):
    execute(
        conn,
        "INSERT INTO mail_audit_log (actor, action, detail, created_at) VALUES (?, ?, ?, ?)",
        (actor, action, detail, now),
    )


def _panel_audit(conn, username, action, detail, now):
    execute(
        conn,
        """
        INSERT INTO audit_log
        (username, display_name, action, method, path, status, ip, detail, created_at)
        VALUES (?, '', ?, 'POST', '/api/mail-auth/login', 200, '', ?, ?)
        """,
        (username, action, detail, now),
    )


def _seed():
    now = iso(utcnow())
    with get_db() as conn:
        roof = create_tenant(conn, slug="cagri", name="Çağrı Merkezi")
        other = create_tenant(conn, slug="baska", name="Başka Firma")
        ekip = create_tenant_user(
            conn, roof, "ekip", "ekip-sifre-1", role="team_admin", display_name="Ekip",
        )
        ikinci = create_tenant_user(
            conn, roof, "ikinci", "ikinci-sifre-1", role="team_admin", display_name="İkinci",
        )
        ayse = create_tenant_user(
            conn, roof, "ayse", "ayse-sifre-1", role="member", display_name="Ayşe",
        )
        mehmet = create_tenant_user(
            conn, roof, "mehmet", "mehmet-sifre-1", role="member", display_name="Mehmet",
        )
        execute(conn, "UPDATE mail_tenant_users SET active = 0 WHERE id = ?", (mehmet,))
        eski = create_tenant_user(
            conn, roof, "eski", "eski-sifre-11", role="operator", display_name="Eski",
        )
        ayse_b = create_tenant_user(
            conn, other, "ayse", "ayse-b-sifre-1", role="member", display_name="Ayşe B",
        )
        ali = create_tenant_user(
            conn, other, "ali", "ali-sifre-11", role="member", display_name="Ali",
        )
        _send(conn, roof, ayse, "ayse@ornek.test", "sent", now)
        _send(conn, roof, ayse, "ayse-fail@ornek.test", "failed", now)
        _send(conn, roof, mehmet, "mehmet@ornek.test", "sent", now)
        _send(conn, roof, mehmet, "mehmet-sim@ornek.test", "simulated", now)
        _send(conn, roof, eski, "eski@ornek.test", "sent", now)
        for _ in range(4):
            _send(conn, roof, ekip, "ekip@ornek.test", "sent", now)
        for _ in range(7):
            _send(conn, roof, ikinci, "ikinci@ornek.test", "sent", now)
        for _ in range(9):
            _send(conn, other, ayse_b, "ayse-b@ornek.test", "sent", now)
        _send(conn, other, ali, "ali@ornek.test", "sent", now)
        # Yanlış firma damgası bu üyeye yazılmasın.
        _send(conn, other, ayse, "sizinti@ornek.test", "sent", now)
        _campaign(conn, roof, ayse, "Ayşe kampanya", now)
        _campaign(conn, roof, ekip, "Ekip kampanya", now)
        _audit(conn, "cagri/ayse", "login_success", f"tenant_id={roof} user_id={ayse}", now)
        _audit(conn, "ayse", "login_success", f"tenant_id={roof}", now)
        _audit(conn, "ayse", "login_success", "", now)
        _audit(conn, "cagri/ekip", "login_success", f"tenant_id={roof} user_id={ekip}", now)
        _audit(conn, "cagri/ekip", "login_success_2fa", f"tenant_id={roof}", now)
        _audit(conn, "cagri/ekip", "campaign_pause", f"tenant_id={roof} id=1", now)
        _audit(conn, "cagri/ekip", "login_failed", "", now)
        for _ in range(3):
            _audit(conn, "baska/ayse", "login_success", f"tenant_id={other} user_id={ayse_b}", now)
        _panel_audit(conn, "cagri/ayse", "login_success", f"tenant_id={roof}", now)
        _panel_audit(conn, "ayse", "login_success", "", now)
        _panel_audit(conn, "baska/ali", "login", f"tenant_id={other}", now)
        conn.commit()
    return {
        "roof": roof,
        "other": other,
        "ekip": ekip,
        "ikinci": ikinci,
        "ayse": ayse,
        "mehmet": mehmet,
        "eski": eski,
        "ayse_b": ayse_b,
        "ali": ali,
    }


def _index(payload):
    return {(r["tenant_name"], r["username"]): r for r in payload["rows"]}


def test_team_usage_who_sees_what():
    _prepare()
    data = _seed()
    app = mailing_app.app
    app.config["TESTING"] = True
    client = app.test_client()

    _login(
        client, tenant_id=data["roof"], user_id=data["ayse"], role="member", username="ayse",
    )
    denied = client.get(
        "/api/mailing/reports/team-usage",
        query_string={"user_id": data["mehmet"], "tenant_id": data["other"]},
    )
    assert denied.status_code == 403
    denied_body = denied.get_data(as_text=True)
    assert "Mehmet" not in denied_body
    assert "ali@ornek.test" not in denied_body
    assert "Başka Firma" not in denied_body

    _login(
        client, tenant_id=data["roof"], user_id=data["eski"], role="operator", username="eski",
    )
    op = client.get("/api/mailing/reports/team-usage")
    assert op.status_code == 403
    assert "Ayşe" not in op.get_data(as_text=True)

    _login(
        client, tenant_id=data["roof"], user_id=data["ekip"], role="team_admin", username="ekip",
    )
    widened = client.get(
        "/api/mailing/reports/team-usage",
        query_string={"tenant_id": data["other"], "user_id": data["ali"], "include_supervisors": 1},
        headers={"X-Tenant-Id": str(data["other"])},
    )
    assert widened.status_code == 200, widened.get_json()
    roof = widened.get_json()
    assert roof["scope"] == "roof"
    assert roof["show_firm"] is False
    assert roof["include_supervisors"] is False
    assert "Ekip yetkilisinin kendi satırı burada görünmez" in roof["note"]
    names = {r["username"] for r in roof["rows"]}
    assert names == {"ayse", "mehmet", "eski"}
    assert roof["totals"]["sent"] == 4
    assert roof["totals"]["people"] == 3
    body = widened.get_data(as_text=True)
    assert "Başka Firma" not in body
    assert "ali@ornek.test" not in body
    assert "sizinti@ornek.test" not in body
    assert "ekip@ornek.test" not in body
    assert '"username": "ekip"' not in body
    assert '"username": "ikinci"' not in body
    assert '"username": "ali"' not in body
    indexed = _index(roof)
    ayse = indexed[("Çağrı Merkezi", "ayse")]
    assert ayse["sent"] == 1
    assert ayse["logins"] == 3
    assert ayse["actions"] == 1
    assert ayse["role_label"] == "Üye"
    mehmet = indexed[("Çağrı Merkezi", "mehmet")]
    assert mehmet["sent"] == 2
    assert mehmet["active"] == 0
    assert mehmet["logins"] == 0
    assert mehmet["actions"] == 0
    assert indexed[("Çağrı Merkezi", "eski")]["sent"] == 1
    assert indexed[("Çağrı Merkezi", "eski")]["role_label"] == "Operatör"

    old = client.get(
        "/api/mailing/reports/team-usage",
        query_string={"date_from": "1999-01-01", "date_to": "1999-01-02"},
    )
    assert old.status_code == 200
    assert old.get_json()["totals"]["sent"] == 0
    assert old.get_json()["totals"]["logins"] == 0
    assert {r["username"] for r in old.get_json()["rows"]} == {"ayse", "mehmet", "eski"}
    bad = client.get("/api/mailing/reports/team-usage", query_string={"date_from": "12/01"})
    assert bad.status_code == 400

    page = client.get("/app")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Raporlar" in html
    assert 'id="mail-team-usage-card"' in html
    assert "Ekip raporu" in html

    _login(
        client, tenant_id=data["roof"], user_id=data["ayse"], role="member", username="ayse",
    )
    member_page = client.get("/app").get_data(as_text=True)
    assert "Raporlar" in member_page
    assert "Ayşe B" not in member_page
    assert "ali@ornek.test" not in member_page

    with get_db() as conn:
        execute(
            conn,
            "UPDATE mail_tenants SET data_visible_from = ? WHERE id = ?",
            ("2999-01-01", data["roof"]),
        )
        conn.commit()
    _login(
        client, tenant_id=data["roof"], user_id=data["ekip"], role="team_admin", username="ekip",
    )
    cut = client.get("/api/mailing/reports/team-usage").get_json()
    assert cut["totals"]["sent"] == 0
    assert {r["username"] for r in cut["rows"]} == {"ayse", "mehmet", "eski"}

    _login(
        client, tenant_id=data["roof"], user_id=None, role="superadmin",
        username="root", superadmin=True,
    )
    platform = client.get(
        "/api/mailing/reports/team-usage",
        headers={"X-Tenant-Id": str(data["roof"])},
    )
    assert platform.status_code == 200, platform.get_json()
    all_rows = platform.get_json()
    assert all_rows["scope"] == "platform"
    assert all_rows["show_firm"] is True
    assert all_rows["include_supervisors"] is True
    assert "Ekip yetkilisinin kendi gönderimi" in all_rows["note"]
    seen = _index(all_rows)
    assert seen[("Çağrı Merkezi", "ayse")]["sent"] == 1
    assert seen[("Çağrı Merkezi", "ayse")]["logins"] == 3
    assert seen[("Çağrı Merkezi", "ekip")]["sent"] == 4
    assert seen[("Çağrı Merkezi", "ekip")]["logins"] == 2
    assert seen[("Çağrı Merkezi", "ekip")]["actions"] == 2
    assert seen[("Çağrı Merkezi", "ekip")]["role_label"] == "Ekip yöneticisi"
    assert seen[("Çağrı Merkezi", "ikinci")]["sent"] == 7
    assert seen[("Başka Firma", "ayse")]["sent"] == 9
    assert seen[("Başka Firma", "ayse")]["logins"] == 3
    assert seen[("Başka Firma", "ali")]["sent"] == 1
    assert seen[("Başka Firma", "ali")]["logins"] == 1
    assert all_rows["totals"]["sent"] == 25
    assert "password" not in platform.get_data(as_text=True)
    firms = {r["tenant_name"] for r in all_rows["rows"]}
    assert firms == {"Çağrı Merkezi", "Başka Firma"}
