"""Çağrı merkezi ekip kapsamı — geçici SQLite, ağ yok, mail yok.

Üye yalnız kendi şablon/gönderim/raporunu görür.
Ekip yöneticisi ve süper admin çatının tamamını görür.
Başka firmanın satırları ve eski (sahipsiz) kayıtlar silinmez.
"""
import os
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="mikromail-team-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("MAILING_SUPERADMIN_USER", None)
os.environ.pop("MAILING_SUPERADMIN_PASSWORD", None)
os.environ.pop("ADMIN_USERNAME", None)
os.environ.pop("ADMIN_PASSWORD", None)
os.environ["MAILING_WORKER_EXTERNAL"] = "1"

import database  # noqa: E402

database.DB_PATH = Path(_TMP) / "team.sqlite"

import mailing_app  # noqa: E402
from database import (  # noqa: E402
    ensure_mail_sends_real_status_columns,
    execute,
    fetchall,
    fetchone,
    get_db,
    insert_returning_id,
    iso,
    scalar,
    utcnow,
)
from mail_tenant import (  # noqa: E402
    MailScope,
    campaign_in_scope,
    create_tenant,
    create_tenant_user,
    template_in_scope,
)

PERMS = [
    "module.mailing",
    "mailing.dashboard",
    "mailing.templates",
    "mailing.campaigns",
    "mailing.reports",
]


def _scope(tenant_id, member_user_id, *, superadmin=False, sees_roof=False, actor=None):
    return MailScope(tenant_id, member_user_id, superadmin, actor, sees_roof)


def test_scope_helpers_hide_null_and_other_firm():
    roof = _scope(1, None, sees_roof=True, actor=9)
    member = _scope(1, 5, sees_roof=False, actor=5)
    assert template_in_scope({"tenant_id": None, "owner_user_id": 5}, roof) is False
    assert template_in_scope({"tenant_id": 2, "owner_user_id": 5}, roof) is False
    assert template_in_scope({"tenant_id": 1, "owner_user_id": None}, roof) is True
    assert template_in_scope({"tenant_id": 1, "owner_user_id": None}, member) is False
    assert template_in_scope({"tenant_id": 1, "owner_user_id": 5}, member) is True
    assert template_in_scope({"tenant_id": 1, "owner_user_id": 6}, member) is False
    assert campaign_in_scope({"tenant_id": 1, "actor_user_id": None}, member) is False
    assert campaign_in_scope({"tenant_id": 1, "actor_user_id": 5}, member) is True
    assert campaign_in_scope({"tenant_id": 1, "actor_user_id": None}, roof) is True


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


def _seed():
    now = iso(utcnow())
    with get_db() as conn:
        ensure_mail_sends_real_status_columns(conn)
        roof = create_tenant(conn, slug="cagri", name="Çağrı Merkezi")
        other = create_tenant(conn, slug="baska", name="Başka Firma")
        admin_id = create_tenant_user(
            conn, roof, "ekip", "ekip-sifre-1", role="team_admin", display_name="Ekip",
        )
        member_a = create_tenant_user(
            conn, roof, "ayse", "ayse-sifre-1", role="member", display_name="Ayşe",
        )
        member_b = create_tenant_user(
            conn, roof, "mehmet", "mehmet-sifre-1", role="member", display_name="Mehmet",
        )
        operator_id = create_tenant_user(
            conn, roof, "eski", "eski-sifre-11", role="operator", display_name="Eski Operatör",
        )
        other_user = create_tenant_user(
            conn, other, "ali", "ali-sifre-11", role="member", display_name="Ali",
        )
        legacy_id = insert_returning_id(
            conn,
            """
            INSERT INTO mail_templates
            (name, subject, html_body, text_body, created_at, updated_at, tenant_id, owner_user_id)
            VALUES (?, ?, '', '', ?, ?, ?, NULL)
            """,
            ("Eski ortak şablon", "eski", now, now, roof),
        )
        tpl_a = insert_returning_id(
            conn,
            """
            INSERT INTO mail_templates
            (name, subject, html_body, text_body, created_at, updated_at, tenant_id, owner_user_id)
            VALUES (?, ?, '', '', ?, ?, ?, ?)
            """,
            ("Ayşe şablonu", "a", now, now, roof, member_a),
        )
        tpl_b = insert_returning_id(
            conn,
            """
            INSERT INTO mail_templates
            (name, subject, html_body, text_body, created_at, updated_at, tenant_id, owner_user_id)
            VALUES (?, ?, '', '', ?, ?, ?, ?)
            """,
            ("Mehmet şablonu", "b", now, now, roof, member_b),
        )
        tpl_other = insert_returning_id(
            conn,
            """
            INSERT INTO mail_templates
            (name, subject, html_body, text_body, created_at, updated_at, tenant_id, owner_user_id)
            VALUES (?, ?, '', '', ?, ?, ?, ?)
            """,
            ("Başka firma şablonu", "x", now, now, other, other_user),
        )
        contact_a = insert_returning_id(
            conn,
            """
            INSERT INTO mail_contacts
            (email, phone, name, tags, source, unsubscribed, notes, created_at, updated_at, tenant_id)
            VALUES ('ayse@ornek.test', '', 'Ayşe', '[]', 'test', 0, '', ?, ?, ?)
            """,
            (now, now, roof),
        )
        contact_b = insert_returning_id(
            conn,
            """
            INSERT INTO mail_contacts
            (email, phone, name, tags, source, unsubscribed, notes, created_at, updated_at, tenant_id)
            VALUES ('mehmet@ornek.test', '', 'Mehmet', '[]', 'test', 0, '', ?, ?, ?)
            """,
            (now, now, roof),
        )
        contact_o = insert_returning_id(
            conn,
            """
            INSERT INTO mail_contacts
            (email, phone, name, tags, source, unsubscribed, notes, created_at, updated_at, tenant_id)
            VALUES ('ali@ornek.test', '', 'Ali', '[]', 'test', 0, '', ?, ?, ?)
            """,
            (now, now, other),
        )
        camp_a = insert_returning_id(
            conn,
            """
            INSERT INTO mail_campaigns
            (name, campaign_type, template_id, status, tag_filter, notes, created_at, updated_at, tenant_id, actor_user_id)
            VALUES ('Ayşe kampanya', 'bulk', ?, 'done', '', '', ?, ?, ?, ?)
            """,
            (tpl_a, now, now, roof, member_a),
        )
        camp_b = insert_returning_id(
            conn,
            """
            INSERT INTO mail_campaigns
            (name, campaign_type, template_id, status, tag_filter, notes, created_at, updated_at, tenant_id, actor_user_id)
            VALUES ('Mehmet kampanya', 'bulk', ?, 'done', '', '', ?, ?, ?, ?)
            """,
            (tpl_b, now, now, roof, member_b),
        )
        camp_old = insert_returning_id(
            conn,
            """
            INSERT INTO mail_campaigns
            (name, campaign_type, template_id, status, tag_filter, notes, created_at, updated_at, tenant_id, actor_user_id)
            VALUES ('Eski kampanya', 'bulk', ?, 'done', '', '', ?, ?, ?, NULL)
            """,
            (legacy_id, now, now, roof),
        )
        camp_o = insert_returning_id(
            conn,
            """
            INSERT INTO mail_campaigns
            (name, campaign_type, template_id, status, tag_filter, notes, created_at, updated_at, tenant_id, actor_user_id)
            VALUES ('Başka kampanya', 'bulk', ?, 'done', '', '', ?, ?, ?, ?)
            """,
            (tpl_other, now, now, other, other_user),
        )

        def _send(camp, contact, actor, tenant, email, opened=None):
            return insert_returning_id(
                conn,
                """
                INSERT INTO mail_sends (
                    channel, campaign_id, contact_id, template_id, domain_id,
                    to_email, to_phone, subject, status, provider_msg_id, error,
                    opened_at, clicked_at, sent_at, created_at, tenant_id, actor_user_id
                ) VALUES ('bulk', ?, ?, NULL, NULL, ?, '', 'konu', 'sent', '', '', ?, NULL, ?, ?, ?, ?)
                """,
                (camp, contact, email, opened, now, now, tenant, actor),
            )

        _send(camp_a, contact_a, member_a, roof, "ayse@ornek.test", now)
        _send(camp_b, contact_b, member_b, roof, "mehmet@ornek.test", now)
        _send(camp_old, contact_a, None, roof, "eski@ornek.test", None)
        _send(camp_o, contact_o, other_user, other, "ali@ornek.test", now)
        conn.commit()
        before_other = scalar(
            conn, "SELECT COUNT(*) FROM mail_templates WHERE tenant_id = ?", (other,)
        )
    return {
        "roof": roof,
        "other": other,
        "admin_id": admin_id,
        "member_a": member_a,
        "member_b": member_b,
        "operator_id": operator_id,
        "other_user": other_user,
        "legacy_id": legacy_id,
        "tpl_a": tpl_a,
        "tpl_b": tpl_b,
        "tpl_other": tpl_other,
        "camp_a": camp_a,
        "camp_b": camp_b,
        "before_other": int(before_other or 0),
    }


def test_member_team_admin_and_superadmin_scopes():
    data = _seed()
    app = mailing_app.app
    app.config["TESTING"] = True
    client = app.test_client()

    def names(role, user_id, tenant, superadmin=False):
        _login(
            client, tenant_id=tenant, user_id=user_id, role=role,
            username=role, superadmin=superadmin,
        )
        res = client.get("/api/mailing/templates")
        assert res.status_code == 200, res.get_json()
        return {t["name"] for t in res.get_json()["templates"]}

    ayse = names("member", data["member_a"], data["roof"])
    assert ayse == {"Ayşe şablonu"}
    mehmet = names("member", data["member_b"], data["roof"])
    assert mehmet == {"Mehmet şablonu"}
    ekip = names("team_admin", data["admin_id"], data["roof"])
    assert ekip == {"Eski ortak şablon", "Ayşe şablonu", "Mehmet şablonu"}
    assert "Başka firma şablonu" not in ekip
    eski = names("operator", data["operator_id"], data["roof"])
    assert "Eski ortak şablon" in eski and "Ayşe şablonu" in eski
    ali = names("member", data["other_user"], data["other"])
    assert ali == {"Başka firma şablonu"}

    _login(client, tenant_id=None, user_id=None, role="superadmin", username="root", superadmin=True)
    everyone = names("superadmin", None, None, superadmin=True)
    assert "Ayşe şablonu" in everyone and "Başka firma şablonu" in everyone

    _login(
        client, tenant_id=data["roof"], user_id=None, role="superadmin",
        username="root", superadmin=True,
    )
    impersonated = {t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]}
    assert impersonated == ekip

    _login(
        client, tenant_id=data["roof"], user_id=data["member_a"], role="member",
        username="ayse",
    )
    blocked = client.patch(
        f"/api/mailing/templates/{data['tpl_b']}",
        json={"name": "çalındı"},
    )
    assert blocked.status_code == 403
    gone = client.delete(f"/api/mailing/templates/{data['tpl_other']}")
    assert gone.status_code == 403
    with get_db() as conn:
        sends_before = int(scalar(conn, "SELECT COUNT(*) FROM mail_sends") or 0)
    test_send = client.post(
        f"/api/mailing/templates/{data['tpl_b']}/test-send",
        json={"email": "disari@ornek.test"},
    )
    assert test_send.status_code == 403
    with get_db() as conn:
        assert int(scalar(conn, "SELECT COUNT(*) FROM mail_sends") or 0) == sends_before
        still = fetchone(conn, "SELECT name, tenant_id, owner_user_id FROM mail_templates WHERE id = ?", (data["tpl_other"],))
        assert still["name"] == "Başka firma şablonu"
        assert int(still["tenant_id"]) == int(data["other"])
        legacy = fetchone(conn, "SELECT owner_user_id FROM mail_templates WHERE id = ?", (data["legacy_id"],))
        assert legacy["owner_user_id"] is None
        assert int(scalar(conn, "SELECT COUNT(*) FROM mail_templates WHERE tenant_id = ?", (data["other"],)) or 0) == data["before_other"]

    created = client.post("/api/mailing/templates", json={"name": "Ayşe yeni", "subject": "s", "text_body": "merhaba"})
    assert created.status_code == 201, created.get_json()
    new_id = created.get_json()["template"]["id"]
    with get_db() as conn:
        row = fetchone(conn, "SELECT owner_user_id, tenant_id FROM mail_templates WHERE id = ?", (new_id,))
        assert int(row["owner_user_id"]) == int(data["member_a"])
        assert int(row["tenant_id"]) == int(data["roof"])

    _login(
        client, tenant_id=data["roof"], user_id=data["member_b"], role="member",
        username="mehmet",
    )
    assert "Ayşe yeni" not in {t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]}

    _login(
        client, tenant_id=data["roof"], user_id=data["member_a"], role="member",
        username="ayse",
    )
    sends = client.get("/api/mailing/sends")
    assert sends.status_code == 200
    emails = {s["to_email"] for s in sends.get_json()["sends"]}
    assert emails == {"ayse@ornek.test"}
    assert sends.get_json()["scope"] == "member"
    kpi = client.get("/api/mailing/reports/kpi").get_json()["current"]
    assert kpi["gonderilen"] == 1
    camps = {c["name"] for c in client.get("/api/mailing/reports/campaigns").get_json()["campaigns"]}
    assert camps == {"Ayşe kampanya"}
    dash = client.get("/api/mailing/dashboard").get_json()["kpi"]
    assert dash["templates"] == 2
    assert dash["sends_real"] == 1
    opened = sum(client.get("/api/mailing/reports/engagement-timeline?days=7").get_json()["opens"])
    assert opened == 1
    summary = client.get("/api/mailing/reports/summary").get_json()
    assert sum(row["cnt"] for row in summary["by_status"]) == 1
    page = client.get("/app")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Üye" in html
    assert 'data-mm-nav="team"' not in html
    with get_db() as conn:
        execute(
            conn,
            "UPDATE mail_sends SET real_status = 'delivered' "
            "WHERE to_email IN ('ayse@ornek.test','mehmet@ornek.test','ali@ornek.test')",
        )
        conn.commit()
    confirmed = client.get("/api/mailing/delivery-health").get_json()["success_rate"]["alibaba_confirmed_7d"]
    assert confirmed["delivered"] == 1
    own_del = client.delete(f"/api/mailing/templates/{new_id}")
    assert own_del.status_code == 200, own_del.get_json()
    assert client.delete(f"/api/mailing/templates/{data['tpl_b']}").status_code == 403
    with get_db() as conn:
        assert fetchone(conn, "SELECT id FROM mail_templates WHERE id = ?", (new_id,)) is None
        assert fetchone(
            conn, "SELECT name FROM mail_templates WHERE id = ?", (data["tpl_b"],)
        )["name"] == "Mehmet şablonu"

    _login(
        client, tenant_id=data["roof"], user_id=data["admin_id"], role="team_admin",
        username="ekip",
    )
    roof_emails = {s["to_email"] for s in client.get("/api/mailing/sends").get_json()["sends"]}
    assert roof_emails == {"ayse@ornek.test", "mehmet@ornek.test", "eski@ornek.test"}
    assert "ali@ornek.test" not in roof_emails
    roof_kpi = client.get("/api/mailing/reports/kpi").get_json()["current"]["gonderilen"]
    assert roof_kpi == 3
    roof_confirmed = client.get("/api/mailing/delivery-health").get_json()["success_rate"]["alibaba_confirmed_7d"]
    assert roof_confirmed["delivered"] == 2
    roof_opened = sum(client.get("/api/mailing/reports/engagement-timeline?days=7").get_json()["opens"])
    assert roof_opened == 2
    admin_page = client.get("/app")
    admin_html = admin_page.get_data(as_text=True)
    assert "Ekip yöneticisi" in admin_html
    assert 'data-mm-nav="team"' in admin_html
    assert "Üye ekle" in admin_html
    roof_camps = {c["name"] for c in client.get("/api/mailing/reports/campaigns").get_json()["campaigns"]}
    assert "Mehmet kampanya" in roof_camps and "Başka kampanya" not in roof_camps
    labels = {s["to_email"]: s.get("actor_label") for s in client.get("/api/mailing/sends").get_json()["sends"]}
    assert labels["ayse@ornek.test"] == "Ayşe"
    assert labels["mehmet@ornek.test"] == "Mehmet"

    _login(
        client, tenant_id=data["roof"], user_id=data["member_a"], role="member",
        username="ayse",
    )
    denied_camp = client.post(
        "/api/mailing/campaigns",
        json={"name": "çal", "template_id": data["tpl_b"], "auto_domain": False, "domain_id": 1},
    )
    assert denied_camp.status_code == 403, denied_camp.get_json()
    assert client.get("/api/mailing/team/members").status_code == 403
    blocked_role = client.post(
        "/api/mailing/team/members",
        json={"username": "kacak", "password": "kacak-sifre-1", "role": "member"},
    )
    assert blocked_role.status_code == 403, blocked_role.get_json()
    stolen = client.post(
        "/api/mailing/templates",
        json={
            "name": "Ayşeden Mehmet",
            "subject": "s",
            "text_body": "hayir",
            "owner_user_id": data["member_b"],
        },
    )
    assert stolen.status_code == 403, stolen.get_json()

    _login(
        client, tenant_id=data["roof"], user_id=data["admin_id"], role="team_admin",
        username="ekip",
    )
    short_pw = client.post(
        "/api/mailing/team/members",
        json={"username": "kisa", "password": "123", "role": "member"},
    )
    assert short_pw.status_code == 400, short_pw.get_json()
    escalate = client.post(
        "/api/mailing/team/members",
        json={"username": "sahteadmin", "password": "sahte-sifre-1", "role": "team_admin"},
    )
    assert escalate.status_code == 400, escalate.get_json()
    opened_member = client.post(
        "/api/mailing/team/members",
        json={"username": "altuye", "password": "alt-sifre-1", "display_name": "Alt Üye", "role": "member"},
    )
    assert opened_member.status_code == 201, opened_member.get_json()
    assert opened_member.get_json()["role"] == "member"
    again = client.post(
        "/api/mailing/team/members",
        json={"username": "altuye", "password": "alt-sifre-1", "role": "member"},
    )
    assert again.status_code == 409, again.get_json()
    roster = client.get("/api/mailing/team/members").get_json()["users"]
    assert {u["username"] for u in roster} >= {"ayse", "mehmet", "altuye"}
    assert all(u["role"] == "member" for u in roster)
    alt_id = opened_member.get_json()["user_id"]

    roof_only = client.post(
        "/api/mailing/templates",
        json={"name": "Çatı şablonu", "subject": "s", "text_body": "cati"},
    )
    assert roof_only.status_code == 201, roof_only.get_json()
    with get_db() as conn:
        roof_row = fetchone(
            conn, "SELECT owner_user_id, tenant_id FROM mail_templates WHERE id = ?",
            (roof_only.get_json()["template"]["id"],),
        )
        assert int(roof_row["owner_user_id"]) == int(data["admin_id"])
        assert int(roof_row["tenant_id"]) == int(data["roof"])
    pushed = client.post(
        "/api/mailing/templates",
        json={
            "name": "Ekipten Ayşe",
            "subject": "s",
            "html_body": "<p>Merhaba Ayşe</p>",
            "owner_user_id": data["member_a"],
        },
    )
    assert pushed.status_code == 201, pushed.get_json()
    pushed_id = pushed.get_json()["template"]["id"]
    with get_db() as conn:
        pushed_row = fetchone(
            conn, "SELECT owner_user_id, tenant_id, html_body FROM mail_templates WHERE id = ?",
            (pushed_id,),
        )
        assert int(pushed_row["owner_user_id"]) == int(data["member_a"])
        assert int(pushed_row["tenant_id"]) == int(data["roof"])
        assert "Merhaba Ayşe" in (pushed_row["html_body"] or "")
    foreign = client.post(
        "/api/mailing/templates",
        json={
            "name": "Yanlış firma",
            "subject": "s",
            "text_body": "x",
            "owner_user_id": data["other_user"],
        },
    )
    assert foreign.status_code == 403, foreign.get_json()
    ekip_names = {t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]}
    assert "Ekipten Ayşe" in ekip_names and "Çatı şablonu" in ekip_names

    _login(
        client, tenant_id=data["roof"], user_id=data["operator_id"], role="operator",
        username="eski",
    )
    assert client.post(
        "/api/mailing/team/members",
        json={"username": "opuye", "password": "opuye-sifre-1", "role": "member"},
    ).status_code == 403
    assert client.post(
        "/api/mailing/templates",
        json={"name": "Operatörden", "subject": "s", "text_body": "x", "owner_user_id": data["member_a"]},
    ).status_code == 403

    _login(
        client, tenant_id=data["roof"], user_id=data["member_a"], role="member",
        username="ayse",
    )
    ayse_now = {t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]}
    assert "Ekipten Ayşe" in ayse_now
    assert "Çatı şablonu" not in ayse_now
    assert "Mehmet şablonu" not in ayse_now
    _login(
        client, tenant_id=data["roof"], user_id=data["member_b"], role="member",
        username="mehmet",
    )
    mehmet_now = {t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]}
    assert "Ekipten Ayşe" not in mehmet_now
    assert client.patch(
        f"/api/mailing/templates/{pushed_id}",
        json={"name": "çaldım"},
    ).status_code == 403

    _login(
        client, tenant_id=data["roof"], user_id=alt_id, role="member",
        username="altuye",
    )
    assert {t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]} == set()

    _login(
        client, tenant_id=data["roof"], user_id=None, role="superadmin",
        username="root", superadmin=True,
    )
    from_root = client.post(
        "/api/mailing/templates",
        json={
            "name": "Süperden Mehmet",
            "subject": "s",
            "text_body": "merhaba",
            "owner_user_id": data["member_b"],
        },
    )
    assert from_root.status_code == 201, from_root.get_json()
    with get_db() as conn:
        root_row = fetchone(
            conn, "SELECT owner_user_id, tenant_id FROM mail_templates WHERE id = ?",
            (from_root.get_json()["template"]["id"],),
        )
        assert int(root_row["owner_user_id"]) == int(data["member_b"])
        assert int(root_row["tenant_id"]) == int(data["roof"])
    root_member = client.post(
        "/api/mailing/team/members",
        json={"username": "superuye", "password": "super-sifre-1", "display_name": "Süper Üye"},
    )
    assert root_member.status_code == 201, root_member.get_json()
    assert root_member.get_json()["role"] == "member"

    _login(client, tenant_id=None, user_id=None, role="superadmin", username="root", superadmin=True)
    assert client.post(
        "/api/mailing/team/members",
        json={"username": "bosuye", "password": "bos-sifre-11", "role": "member"},
    ).status_code == 400
    root_page = client.get("/app").get_data(as_text=True)
    assert 'data-mm-nav="team"' in root_page

    _login(
        client, tenant_id=data["roof"], user_id=data["member_b"], role="member",
        username="mehmet",
    )
    assert "Süperden Mehmet" in {
        t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]
    }
    assert "Ekipten Ayşe" not in {
        t["name"] for t in client.get("/api/mailing/templates").get_json()["templates"]
    }
    mehmet_sends = {s["to_email"] for s in client.get("/api/mailing/sends").get_json()["sends"]}
    assert mehmet_sends == {"mehmet@ornek.test"}

    _login(client, tenant_id=None, user_id=None, role="superadmin", username="root", superadmin=True)
    platform_confirmed = client.get("/api/mailing/delivery-health").get_json()["success_rate"]["alibaba_confirmed_7d"]
    assert platform_confirmed["delivered"] == 3
    made = client.post(
        f"/api/platform/tenants/{data['roof']}/users",
        json={"username": "yeniuye", "password": "yeni-sifre-1", "display_name": "Yeni", "role": "member"},
    )
    assert made.status_code == 201, made.get_json()
    users = client.get(f"/api/platform/tenants/{data['roof']}/users").get_json()["users"]
    yeni = next(u for u in users if u["username"] == "yeniuye")
    assert yeni["role"] == "member"
    # team_admin seçimi mevcut owner'ı owner bırakır; burada ekip zaten team_admin.
    patched = client.patch(
        f"/api/platform/tenants/{data['roof']}/users/{data['member_b']}",
        json={"role": "team_admin"},
    )
    assert patched.status_code == 200, patched.get_json()
    with get_db() as conn:
        role = fetchone(
            conn, "SELECT role FROM mail_tenant_users WHERE id = ?", (data["member_b"],)
        )["role"]
        assert role == "team_admin"
        # Başka firmanın kullanıcısı duruyor.
        assert fetchone(
            conn, "SELECT id FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
            (data["other_user"], data["other"]),
        )

    _login(client, tenant_id=None, user_id=9, role="member", username="kopuk", superadmin=False)
    assert client.get("/api/mailing/templates").status_code == 403
    assert client.get("/api/mailing/sends").status_code == 403


def _send_history(conn):
    rows = fetchall(
        conn,
        """
        SELECT id, to_email, status, actor_user_id, tenant_id, campaign_id
        FROM mail_sends ORDER BY id
        """,
    ) or []
    return [tuple(row) for row in rows]


def test_roof_admin_sets_password_closes_and_deletes_member():
    """Ekip yöneticisi ve süper admin üye şifresini değiştirir, girişi kapatır, hesabı siler.
    Üye başka üyeye dokunamaz. Silmek gönderim satırını silmez.
    """
    from werkzeug.security import check_password_hash

    now = iso(utcnow())
    with get_db() as conn:
        roof = create_tenant(conn, slug="sifre", name="Şifre Çatı")
        other = create_tenant(conn, slug="diger", name="Diğer Çatı")
        admin_id = create_tenant_user(
            conn, roof, "yonetici", "yonetici-sifre-1", role="team_admin", display_name="Yönetici",
        )
        ayse = create_tenant_user(
            conn, roof, "ayse2", "eski-sifre-11", role="member", display_name="Ayşe",
        )
        mehmet = create_tenant_user(
            conn, roof, "mehmet2", "mehmet-sifre-1", role="member", display_name="Mehmet",
        )
        operator_id = create_tenant_user(
            conn, roof, "operator2", "operator-sifre-1", role="operator", display_name="Operatör",
        )
        ali = create_tenant_user(
            conn, other, "ali2", "ali-sifre-111", role="member", display_name="Ali",
        )
        contact = insert_returning_id(
            conn,
            """
            INSERT INTO mail_contacts
            (email, phone, name, tags, source, unsubscribed, notes, created_at, updated_at, tenant_id)
            VALUES ('ayse2@ornek.test', '', 'Ayşe', '[]', 'test', 0, '', ?, ?, ?)
            """,
            (now, now, roof),
        )
        tpl = insert_returning_id(
            conn,
            """
            INSERT INTO mail_templates
            (name, subject, html_body, text_body, created_at, updated_at, tenant_id, owner_user_id)
            VALUES (?, ?, '', '', ?, ?, ?, ?)
            """,
            ("Ayşe2 şablonu", "a", now, now, roof, ayse),
        )
        camp = insert_returning_id(
            conn,
            """
            INSERT INTO mail_campaigns
            (name, campaign_type, template_id, status, tag_filter, notes, created_at, updated_at, tenant_id, actor_user_id)
            VALUES ('Ayşe2 kampanya', 'bulk', ?, 'done', '', '', ?, ?, ?, ?)
            """,
            (tpl, now, now, roof, ayse),
        )
        send_id = insert_returning_id(
            conn,
            """
            INSERT INTO mail_sends (
                channel, campaign_id, contact_id, template_id, domain_id,
                to_email, to_phone, subject, status, provider_msg_id, error,
                opened_at, clicked_at, sent_at, created_at, tenant_id, actor_user_id
            ) VALUES ('bulk', ?, ?, NULL, NULL, ?, '', 'konu', 'sent', '', '', NULL, NULL, ?, ?, ?, ?)
            """,
            (camp, contact, "ayse2@ornek.test", now, now, roof, ayse),
        )
        insert_returning_id(
            conn,
            """
            INSERT INTO mail_sends (
                channel, campaign_id, contact_id, template_id, domain_id,
                to_email, to_phone, subject, status, provider_msg_id, error,
                opened_at, clicked_at, sent_at, created_at, tenant_id, actor_user_id
            ) VALUES ('bulk', ?, ?, NULL, NULL, ?, '', 'konu', 'sent', '', '', NULL, NULL, ?, ?, ?, ?)
            """,
            (camp, contact, "mehmet2@ornek.test", now, now, roof, mehmet),
        )
        insert_returning_id(
            conn,
            """
            INSERT INTO mail_sends (
                channel, campaign_id, contact_id, template_id, domain_id,
                to_email, to_phone, subject, status, provider_msg_id, error,
                opened_at, clicked_at, sent_at, created_at, tenant_id, actor_user_id
            ) VALUES ('bulk', NULL, NULL, NULL, NULL, ?, '', 'konu', 'sent', '', '', NULL, NULL, ?, ?, ?, ?)
            """,
            ("ali2@ornek.test", now, now, other, ali),
        )
        conn.commit()
        before = _send_history(conn)

    app = mailing_app.app
    app.config["TESTING"] = True
    admin = app.test_client()
    member = app.test_client()
    peer = app.test_client()

    def denied(client, user_id):
        assert client.post(
            f"/api/mailing/team/members/{user_id}/password",
            json={"password": "yeni-sifre-11"},
        ).status_code == 403
        assert client.post(f"/api/mailing/team/members/{user_id}/close").status_code == 403
        assert client.post(f"/api/mailing/team/members/{user_id}/open").status_code == 403
        assert client.delete(f"/api/mailing/team/members/{user_id}").status_code == 403

    _login(peer, tenant_id=roof, user_id=mehmet, role="member", username="mehmet2")
    denied(peer, ayse)
    _login(admin, tenant_id=roof, user_id=operator_id, role="operator", username="operator2")
    denied(admin, ayse)
    with get_db() as conn:
        row = fetchone(conn, "SELECT password_hash, active FROM mail_tenant_users WHERE id = ?", (ayse,))
        assert check_password_hash(row["password_hash"], "eski-sifre-11")
        assert int(row["active"]) == 1
        assert _send_history(conn) == before

    _login(admin, tenant_id=roof, user_id=admin_id, role="team_admin", username="yonetici")
    assert admin.post(
        f"/api/mailing/team/members/{admin_id}/password",
        json={"password": "yeni-sifre-11"},
    ).status_code == 403
    assert admin.post(f"/api/mailing/team/members/{operator_id}/close").status_code == 403
    assert admin.delete(f"/api/mailing/team/members/{operator_id}").status_code == 403
    assert admin.delete(f"/api/mailing/team/members/{ali}").status_code == 404
    assert admin.post(
        f"/api/mailing/team/members/{ayse}/password",
        json={"password": "kisa"},
    ).status_code == 400

    changed = admin.post(
        f"/api/mailing/team/members/{ayse}/password",
        json={"password": "yeni-sifre-22"},
    )
    assert changed.status_code == 200, changed.get_json()
    with get_db() as conn:
        row = fetchone(
            conn,
            "SELECT password_hash, must_change_password FROM mail_tenant_users WHERE id = ?",
            (ayse,),
        )
        assert check_password_hash(row["password_hash"], "yeni-sifre-22")
        assert not check_password_hash(row["password_hash"], "eski-sifre-11")
        assert int(row["must_change_password"]) == 1

    fresh = app.test_client()
    old_login = fresh.post(
        "/api/mail-auth/login",
        json={"username": "sifre/ayse2", "password": "eski-sifre-11"},
    )
    assert old_login.status_code == 401
    new_login = fresh.post(
        "/api/mail-auth/login",
        json={"username": "sifre/ayse2", "password": "yeni-sifre-22"},
    )
    assert new_login.status_code == 200, new_login.get_json()
    assert new_login.get_json()["step"] == "change_password"

    _login(member, tenant_id=roof, user_id=ayse, role="member", username="ayse2")
    assert member.get("/api/mailing/templates").status_code == 200

    closed = admin.post(f"/api/mailing/team/members/{ayse}/close")
    assert closed.status_code == 200, closed.get_json()
    kicked = member.get("/api/mailing/templates")
    assert kicked.status_code == 403, kicked.get_json()
    assert kicked.get_json()["error"] == "Bu hesabın girişi kapalı."
    _login(member, tenant_id=roof, user_id=ayse, role="member", username="ayse2")
    closed_page = member.get("/app")
    assert closed_page.status_code == 302
    assert "/login" in (closed_page.headers.get("Location") or "")
    blocked = app.test_client().post(
        "/api/mail-auth/login",
        json={"username": "sifre/ayse2", "password": "yeni-sifre-22"},
    )
    assert blocked.status_code == 401
    duplicate = admin.post(
        "/api/mailing/team/members",
        json={"username": "ayse2", "password": "baska-sifre-1", "role": "member"},
    )
    assert duplicate.status_code == 409
    roster = admin.get("/api/mailing/team/members").get_json()["users"]
    ayse_row = next(u for u in roster if u["username"] == "ayse2")
    assert ayse_row["active"] is False
    with get_db() as conn:
        assert int(fetchone(conn, "SELECT active FROM mail_tenant_users WHERE id = ?", (ayse,))["active"]) == 0
        assert _send_history(conn) == before

    opened = admin.post(f"/api/mailing/team/members/{ayse}/open")
    assert opened.status_code == 200, opened.get_json()
    reopened = app.test_client().post(
        "/api/mail-auth/login",
        json={"username": "sifre/ayse2", "password": "yeni-sifre-22"},
    )
    assert reopened.status_code == 200, reopened.get_json()
    assert reopened.get_json()["step"] == "change_password"

    _login(member, tenant_id=roof, user_id=ayse, role="member", username="ayse2")
    assert member.get("/api/mailing/sends").status_code == 200
    deleted = admin.delete(f"/api/mailing/team/members/{ayse}")
    assert deleted.status_code == 200, deleted.get_json()
    assert member.get("/api/mailing/sends").status_code == 403
    gone = app.test_client().post(
        "/api/mail-auth/login",
        json={"username": "sifre/ayse2", "password": "yeni-sifre-22"},
    )
    assert gone.status_code == 401
    with get_db() as conn:
        assert _send_history(conn) == before
        assert fetchone(conn, "SELECT id FROM mail_tenant_users WHERE id = ?", (ayse,)) is None
        assert fetchone(conn, "SELECT name FROM mail_templates WHERE id = ?", (tpl,))["name"] == "Ayşe2 şablonu"
        assert fetchone(conn, "SELECT name FROM mail_campaigns WHERE id = ?", (camp,))["name"] == "Ayşe2 kampanya"
        send = fetchone(
            conn,
            "SELECT to_email, actor_user_id, status FROM mail_sends WHERE id = ?",
            (send_id,),
        )
        assert send["to_email"] == "ayse2@ornek.test"
        assert int(send["actor_user_id"]) == int(ayse)
        assert send["status"] == "sent"
        assert fetchone(
            conn, "SELECT id, active FROM mail_tenant_users WHERE id = ? AND tenant_id = ?",
            (ali, other),
        )

    left = {u["username"] for u in admin.get("/api/mailing/team/members").get_json()["users"]}
    assert "ayse2" not in left
    assert "mehmet2" in left
    recreated = admin.post(
        "/api/mailing/team/members",
        json={"username": "ayse2", "password": "yeni-hesap-1", "display_name": "Ayşe", "role": "member"},
    )
    assert recreated.status_code == 201, recreated.get_json()
    with get_db() as conn:
        assert _send_history(conn) == before

    _login(admin, tenant_id=None, user_id=None, role="superadmin", username="root", superadmin=True)
    assert admin.post(
        f"/api/mailing/team/members/{mehmet}/password",
        json={"password": "super-sifre-1"},
    ).status_code == 400
    _login(admin, tenant_id=roof, user_id=None, role="superadmin", username="root", superadmin=True)
    assert admin.post(
        f"/api/mailing/team/members/{mehmet}/password",
        json={"password": "super-sifre-1"},
    ).status_code == 200
    assert admin.post(f"/api/mailing/team/members/{mehmet}/close").status_code == 200
    assert admin.delete(f"/api/mailing/team/members/{mehmet}").status_code == 200
    with get_db() as conn:
        assert _send_history(conn) == before
        assert fetchone(conn, "SELECT id FROM mail_tenant_users WHERE id = ?", (mehmet,)) is None
        assert fetchone(conn, "SELECT to_email FROM mail_sends WHERE actor_user_id = ?", (mehmet,))["to_email"] == "mehmet2@ornek.test"

    page = admin.get("/app")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "İşlem" in html
    assert "Hesabı silmek gönderim geçmişini silmez" in html
    js = admin.get("/static/mailing.js").get_data(as_text=True)
    assert "Şifre değiştir" in js
    assert "Girişi kapat" in js
    assert "Girişi aç" in js
    assert "Hesabı sil" in js
    assert "Gönderim geçmişi silinmez" in js
    assert app.test_client().delete(f"/api/mailing/team/members/{ali}").status_code == 401


def test_superadmin_login_selects_firm_then_manages_member_panel():
    """Canlı genel admin: girişte tenant yok. Firma seçilmeden üye şablonu makro'ya düşmez.
    Firma seçilince şablon, üye açma, şifre, giriş kapatma ve silme o firmanın üyesine işler.
    Üye başka üyenin şablonunu görmez.
    """
    from werkzeug.security import generate_password_hash

    now = iso(utcnow())
    with get_db() as conn:
        if not fetchone(conn, "SELECT id FROM mail_superadmins WHERE username = ?", ("root",)):
            execute(
                conn,
                """
                INSERT INTO mail_superadmins (username, password_hash, display_name, active, created_at)
                VALUES (?, ?, ?, 1, ?)
                """,
                ("root", generate_password_hash("root-sifre-1", method="pbkdf2:sha256"), "Root", now),
            )
        roof = create_tenant(conn, slug="cagri-admin", name="Çağrı Admin")
        member = create_tenant_user(
            conn, roof, "ayse3", "ayse-sifre-1", role="member", display_name="Ayşe",
        )
        peer = create_tenant_user(
            conn, roof, "mehmet3", "mehmet-sifre-1", role="member", display_name="Mehmet",
        )
        makro = fetchone(conn, "SELECT id FROM mail_tenants WHERE slug = ?", ("makro",))
        conn.commit()
        makro_id = int(makro["id"]) if makro else None

    app = mailing_app.app
    app.config["TESTING"] = True
    admin = app.test_client()
    login = admin.post("/api/mail-auth/login", json={"username": "root", "password": "root-sifre-1"})
    assert login.status_code == 200, login.get_json()
    me = admin.get("/api/mail-auth/me").get_json()
    assert me["is_superadmin"] is True
    assert me["tenant_id"] is None

    blocked_member = admin.post(
        "/api/mailing/team/members",
        json={"username": "fatma3", "password": "fatma-sifre-1", "role": "member"},
    )
    assert blocked_member.status_code == 400, blocked_member.get_json()
    blocked_tpl = admin.post(
        "/api/mailing/templates",
        json={
            "name": "Yanlış firma",
            "subject": "s",
            "text_body": "x",
            "owner_user_id": member,
        },
    )
    assert blocked_tpl.status_code == 400, blocked_tpl.get_json()
    with get_db() as conn:
        leaked = fetchone(
            conn, "SELECT id, tenant_id FROM mail_templates WHERE name = ?", ("Yanlış firma",)
        )
        assert leaked is None
        if makro_id:
            assert fetchone(
                conn,
                "SELECT id FROM mail_templates WHERE name = ? AND tenant_id = ?",
                ("Yanlış firma", makro_id),
            ) is None

    picked = admin.post("/api/mail-auth/select-tenant", json={"tenant_id": roof})
    assert picked.status_code == 200, picked.get_json()
    roster = admin.get("/api/mailing/team/members")
    assert roster.status_code == 200, roster.get_json()
    assert {u["username"] for u in roster.get_json()["users"]} == {"ayse3", "mehmet3"}

    made = admin.post(
        "/api/mailing/team/members",
        json={"username": "fatma3", "password": "fatma-sifre-1", "display_name": "Fatma", "role": "member"},
    )
    assert made.status_code == 201, made.get_json()
    fatma = made.get_json()["user_id"]

    saved = admin.post(
        "/api/mailing/templates",
        json={
            "name": "Ayşe paneli",
            "subject": "s",
            "html_body": "<p>Merhaba Ayşe</p>",
            "owner_user_id": member,
        },
    )
    assert saved.status_code == 201, saved.get_json()
    tpl_id = saved.get_json()["template"]["id"]
    with get_db() as conn:
        row = fetchone(
            conn, "SELECT tenant_id, owner_user_id FROM mail_templates WHERE id = ?", (tpl_id,)
        )
        assert int(row["tenant_id"]) == int(roof)
        assert int(row["owner_user_id"]) == int(member)

    assert admin.post(
        f"/api/mailing/team/members/{fatma}/password",
        json={"password": "fatma-sifre-2"},
    ).status_code == 200
    assert admin.post(f"/api/mailing/team/members/{fatma}/close").status_code == 200
    assert admin.post(f"/api/mailing/team/members/{fatma}/open").status_code == 200
    assert admin.delete(f"/api/mailing/team/members/{fatma}").status_code == 200

    member_client = app.test_client()
    _login(member_client, tenant_id=roof, user_id=member, role="member", username="ayse3")
    ayse_names = {t["name"] for t in member_client.get("/api/mailing/templates").get_json()["templates"]}
    assert "Ayşe paneli" in ayse_names
    peer_client = app.test_client()
    _login(peer_client, tenant_id=roof, user_id=peer, role="member", username="mehmet3")
    mehmet_names = {t["name"] for t in peer_client.get("/api/mailing/templates").get_json()["templates"]}
    assert "Ayşe paneli" not in mehmet_names
    assert peer_client.post(
        "/api/mailing/templates",
        json={"name": "çal", "subject": "s", "text_body": "x", "owner_user_id": member},
    ).status_code == 403

    page = admin.get("/app").get_data(as_text=True)
    assert "Tenant Yönetimi'nden firmayı açar" in page
    js = admin.get("/static/mailing.js").get_data(as_text=True)
    assert "slug === \"makro\"" not in js
    plat = admin.get("/static/mailing_platform.js").get_data(as_text=True)
    assert "applyActiveTenant" in plat
