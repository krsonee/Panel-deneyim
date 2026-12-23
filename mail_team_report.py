"""Ekip raporu — kişi başı gönderim ve panel kullanımı.

Yeni bir izleme ürünü yok. Sayılar mevcut tablolardan gelir:
mail_sends (gönderilen), mail_campaigns (açılan kampanya),
mail_audit_log ve varsa audit_log (başarılı giriş ve diğer işlem).

Çağrı yetkilisi yalnız kendi çatısındaki üye ve eski operatörü görür.
Süper admin her firmayı görür; ekip yetkilisinin kendi satırı da dahildir.
Üye bu raporu okuyamaz.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from database import fetchall, safe_rollback
from mail_tenant import _table_columns, role_label

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TENANT_IN_DETAIL = re.compile(r"tenant_id\s*=\s*(\d+)", re.I)
_LOGIN_OK = frozenset({"login", "login_success", "login_success_2fa"})
# Çağrı yetkilisinin gördüğü kadro. Ekip yetkilisi (owner/team_admin/admin)
# kendi satırını burada görmez; onu süper admin görür.
_STAFF_ROLES = frozenset({"member", "operator"})

_COLUMN_NOTE = (
    "Gönderilen mail, iletilen veya simüle edilmiş gönderimdir. "
    "Giriş, denetim kaydındaki başarılı giriştir. "
    "Panel işlemi, açılan kampanya ile giriş dışındaki denetim kaydıdır."
)


def parse_report_day(raw) -> str | None:
    s = (raw or "").strip()[:10]
    if not s:
        return None
    if not _DAY_RE.match(s):
        raise ValueError("Tarih YYYY-MM-DD olmalı.")
    datetime.strptime(s, "%Y-%m-%d")
    return s


def _next_day(day: str) -> str:
    return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")


def _as_int(val):
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _fold(val) -> str:
    return (val or "").strip().casefold()


def _start_bound(date_from, created_since):
    bounds = [b for b in (date_from, created_since) if b]
    return max(bounds) if bounds else None


def _time_clause(date_from, date_to, created_since, column="created_at"):
    clauses = []
    params = []
    start = _start_bound(date_from, created_since)
    if start:
        clauses.append(f"CAST({column} AS TEXT) >= ?")
        params.append(start)
    if date_to:
        clauses.append(f"CAST({column} AS TEXT) < ?")
        params.append(_next_day(date_to))
    return clauses, params


def _audit_kind(action) -> str | None:
    name = _fold(action)
    if name in _LOGIN_OK:
        return "login"
    if not name or name.startswith("login"):
        return None
    return "action"


def team_usage_report(
    conn,
    *,
    tenant_id: int | None,
    include_supervisors: bool,
    date_from: str | None = None,
    date_to: str | None = None,
    created_since: str | None = None,
) -> dict:
    """Görünür kişiler ve sayıları.

    tenant_id doluysa yalnız o firma. include_supervisors False ise
    owner/team_admin/admin satırları dönmez. Tarih ve created_since
    gönderim, kampanya ve denetim sayısına uygulanır; kişi listesi kalır.
    """
    people_sql = """
        SELECT u.id, u.tenant_id, u.username, u.display_name, u.role, u.active,
               t.name AS tenant_name, t.slug
        FROM mail_tenant_users u
        JOIN mail_tenants t ON t.id = u.tenant_id
        WHERE COALESCE(t.status, '') != 'deleted'
    """
    people_params = []
    if tenant_id:
        people_sql += " AND u.tenant_id = ?"
        people_params.append(int(tenant_id))
    if not include_supervisors:
        staff = sorted(_STAFF_ROLES)
        people_sql += (
            " AND LOWER(COALESCE(u.role, '')) IN ("
            + ",".join(["?"] * len(staff))
            + ")"
        )
        people_params.extend(staff)
    raw_people = fetchall(conn, people_sql, tuple(people_params)) or []

    by_id = {}
    by_actor = {}
    by_tenant_label = {}
    candidates = set()

    for raw in raw_people:
        person = dict(raw)
        uid = _as_int(person.get("id"))
        tid = _as_int(person.get("tenant_id"))
        if not uid or not tid:
            continue
        username = (person.get("username") or "").strip()
        display = (person.get("display_name") or "").strip()
        slug = (person.get("slug") or "").strip()
        row = {
            "user_id": uid,
            "tenant_id": tid,
            "tenant_name": person.get("tenant_name") or "",
            "username": username,
            "display_name": display or username,
            "role": (person.get("role") or "").strip().lower(),
            "role_label": role_label(person.get("role")),
            "active": 1 if int(person.get("active") or 0) else 0,
            "sent": 0,
            "logins": 0,
            "actions": 0,
        }
        by_id[(tid, uid)] = row
        labels = {_fold(username), _fold(display)}
        labels.discard("")
        slug_user = f"{_fold(slug)}/{_fold(username)}" if slug and username else ""
        if slug_user and slug_user != "/":
            by_actor[slug_user] = row
            candidates.add(slug_user)
        for label in labels:
            candidates.add(label)
            key = (tid, label)
            prev = by_tenant_label.get(key, row)
            by_tenant_label[key] = row if prev is row else None

    def _attribute(actor, detail):
        actor_l = _fold(actor)
        if actor_l and actor_l in by_actor:
            return by_actor[actor_l]
        if not actor_l:
            return None
        match = _TENANT_IN_DETAIL.search(detail or "")
        if not match:
            return None
        return by_tenant_label.get((int(match.group(1)), actor_l))

    def _add_counts(table, extra_sql, extra_params, field):
        clauses = ["actor_user_id IS NOT NULL", "tenant_id IS NOT NULL"]
        params = []
        if tenant_id:
            clauses.append("tenant_id = ?")
            params.append(int(tenant_id))
        if extra_sql:
            clauses.append(extra_sql)
            params.extend(extra_params)
        time_sql, time_params = _time_clause(date_from, date_to, created_since)
        clauses.extend(time_sql)
        params.extend(time_params)
        rows = fetchall(
            conn,
            f"""
            SELECT actor_user_id AS user_id, tenant_id AS tenant_id, COUNT(*) AS n
            FROM {table}
            WHERE {" AND ".join(clauses)}
            GROUP BY actor_user_id, tenant_id
            """,
            tuple(params),
        ) or []
        for item in rows:
            data = dict(item)
            key = (_as_int(data.get("tenant_id")), _as_int(data.get("user_id")))
            row = by_id.get(key)
            if row:
                row[field] += int(data.get("n") or 0)

    def _add_send_counts():
        # Gönderim logu kampanya/kontak firmasına bakar; damgasız satırda
        # mail_sends.tenant_id varsayılan 1 kalır ve actor boş olabilir.
        # Ekip raporu aynı geçmişi saysın: kişi gönderide yoksa kampanyadan,
        # firma kampanya veya kontaktan alınır.
        actor_expr = "COALESCE(s.actor_user_id, c.actor_user_id)"
        tenant_expr = (
            "CASE"
            " WHEN c.tenant_id IS NOT NULL THEN c.tenant_id"
            " WHEN ct.tenant_id IS NOT NULL THEN ct.tenant_id"
            " ELSE s.tenant_id END"
        )
        clauses = [
            "s.status IN ('sent', 'simulated')",
            f"{actor_expr} IS NOT NULL",
            f"{tenant_expr} IS NOT NULL",
        ]
        params = []
        if tenant_id:
            clauses.append(
                "(c.tenant_id = ? OR ct.tenant_id = ?"
                " OR (c.tenant_id IS NULL AND ct.tenant_id IS NULL AND s.tenant_id = ?))"
            )
            params.extend([int(tenant_id), int(tenant_id), int(tenant_id)])
        time_sql, time_params = _time_clause(
            date_from, date_to, created_since, column="s.created_at",
        )
        clauses.extend(time_sql)
        params.extend(time_params)
        rows = fetchall(
            conn,
            f"""
            SELECT {actor_expr} AS user_id, {tenant_expr} AS tenant_id, COUNT(*) AS n
            FROM mail_sends s
            LEFT JOIN mail_campaigns c ON c.id = s.campaign_id
            LEFT JOIN mail_contacts ct ON ct.id = s.contact_id
            WHERE {" AND ".join(clauses)}
            GROUP BY {actor_expr}, {tenant_expr}
            """,
            tuple(params),
        ) or []
        for item in rows:
            data = dict(item)
            key = (_as_int(data.get("tenant_id")), _as_int(data.get("user_id")))
            row = by_id.get(key)
            if row:
                row["sent"] += int(data.get("n") or 0)

    if by_id:
        _add_send_counts()
        _add_counts("mail_campaigns", "", (), "actions")
        _add_audit_counts(
            conn, by_id, candidates, _attribute, date_from, date_to, created_since,
        )

    rows = list(by_id.values())
    rows.sort(key=lambda r: (
        (r["tenant_name"] or "").casefold(),
        -int(r["sent"]),
        (r["display_name"] or r["username"]).casefold(),
        r["user_id"],
    ))
    if include_supervisors:
        audience = (
            "Tüm firmalar. Ekip yetkilisinin kendi gönderimi ve panel kullanımı da listelenir. "
            + _COLUMN_NOTE
        )
        scope_name = "platform"
    else:
        audience = (
            "Bu çatının üyeleri. Başka kişi veya başka firma yok. "
            "Ekip yetkilisinin kendi satırı burada görünmez. "
            + _COLUMN_NOTE
        )
        scope_name = "roof"
    return {
        "scope": scope_name,
        "show_firm": bool(include_supervisors and not tenant_id),
        "include_supervisors": bool(include_supervisors),
        "note": audience,
        "rows": rows,
        "totals": {
            "people": len(rows),
            "sent": sum(r["sent"] for r in rows),
            "logins": sum(r["logins"] for r in rows),
            "actions": sum(r["actions"] for r in rows),
        },
    }


def _add_audit_counts(conn, by_id, candidates, attribute, date_from, date_to, created_since):
    if not candidates or not by_id:
        return
    ordered = sorted(candidates)
    placeholders = ",".join(["?"] * len(ordered))
    time_sql, time_params = _time_clause(date_from, date_to, created_since)
    time_and = (" AND " + " AND ".join(time_sql)) if time_sql else ""

    def _bump(hit, kind, n):
        if not hit or kind not in ("login", "action"):
            return
        if kind == "login":
            hit["logins"] += n
        else:
            hit["actions"] += n

    if _table_columns(conn, "mail_audit_log"):
        try:
            audit_rows = fetchall(
                conn,
                f"""
                SELECT actor, action, detail, COUNT(*) AS n
                FROM mail_audit_log
                WHERE LOWER(actor) IN ({placeholders}){time_and}
                GROUP BY actor, action, detail
                """,
                tuple(ordered) + tuple(time_params),
            ) or []
        except Exception as exc:
            safe_rollback(conn)
            print(f"⚠️  ekip raporu mail_audit_log: {exc}")
            audit_rows = []
        for item in audit_rows:
            data = dict(item)
            _bump(
                attribute(data.get("actor"), data.get("detail")),
                _audit_kind(data.get("action")),
                int(data.get("n") or 0),
            )

    if not _table_columns(conn, "audit_log"):
        return
    try:
        panel_rows = fetchall(
            conn,
            f"""
            SELECT username, display_name, action, detail, COUNT(*) AS n
            FROM audit_log
            WHERE (
                LOWER(COALESCE(username, '')) IN ({placeholders})
                OR LOWER(COALESCE(display_name, '')) IN ({placeholders})
            ){time_and}
            GROUP BY username, display_name, action, detail
            """,
            tuple(ordered) + tuple(ordered) + tuple(time_params),
        ) or []
    except Exception as exc:
        safe_rollback(conn)
        print(f"⚠️  ekip raporu audit_log: {exc}")
        return
    for item in panel_rows:
        data = dict(item)
        hit = attribute(data.get("username"), data.get("detail"))
        if hit is None:
            shown = _fold(data.get("display_name"))
            if shown and shown != _fold(data.get("username")):
                hit = attribute(data.get("display_name"), data.get("detail"))
        _bump(hit, _audit_kind(data.get("action")), int(data.get("n") or 0))
