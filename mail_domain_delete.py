"""Gönderen domaini panelden kalıcı silme (superadmin).

mail_domains satırı GERÇEKTEN silinir (soft-delete değil):
  - mail_domains ~20 yerde `SELECT * FROM mail_domains` ile okunuyor (havuz,
    ısıtma, heal, rotasyon, kapasite). Soft-delete her birine filtre eklemeyi
    gerektirir; birinin unutulması silinmiş domainden gönderim demek.
  - domain UNIQUE — soft-delete satırı aynı domainin ileride yeniden
    eklenmesini engellerdi.
Geçmiş bozulmaz: mail_sends / mail_campaigns satırları kalır, domain adı
`domain_name` kolonuna yazılır, sonra domain_id NULL'a çekilir (Postgres FK
silmeyi engellemesin). Silinen domainin son hali mail_domains_deleted'a
arşivlenir.

Alibaba DirectMail tarafı (opsiyonel): önce domaine bağlı gönderen adresleri
(DeleteMailAddress), sonra domain (DeleteDomain). Alibaba başarısızsa DB'ye
dokunulmaz — kullanıcı tekrar deneyebilsin.

DNS: repoda DNS sağlayıcı (Namecheap/Cloudflare) API entegrasyonu YOK; bu
modül DNS'e dokunmaz, sadece elle silinecek kayıtların listesini üretir.
"""

from __future__ import annotations

import json

from database import (
    execute,
    fetchall,
    fetchone,
    get_mail_setting,
    insert_returning_id,
    iso,
    scalar,
    upsert_mail_setting,
    uses_postgres,
    utcnow,
)

ACTIVE_CAMPAIGN_STATUSES = ("queued", "sending", "scheduled")
MAX_BULK = 100


class DomainDeleteBlocked(Exception):
    def __init__(self, message, plan=None):
        super().__init__(message)
        self.plan = plan or {}


class AlibabaDeleteFailed(Exception):
    def __init__(self, message, result=None):
        super().__init__(message)
        self.result = result or {}


def _d(row):
    return dict(row) if row is not None else None


def ensure_domain_delete_schema(conn) -> None:
    from mail_tenant import _add_column, _table_columns

    for table in ("mail_sends", "mail_campaigns"):
        if "domain_name" not in (_table_columns(conn, table) or set()):
            _add_column(conn, table, "domain_name TEXT NOT NULL DEFAULT ''")
    pk = "SERIAL PRIMARY KEY" if uses_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    execute(
        conn,
        f"""
        CREATE TABLE IF NOT EXISTS mail_domains_deleted (
            id {pk},
            domain_id INTEGER NOT NULL,
            domain TEXT NOT NULL,
            snapshot TEXT NOT NULL DEFAULT '{{}}',
            summary TEXT NOT NULL DEFAULT '{{}}',
            deleted_by TEXT NOT NULL DEFAULT '',
            deleted_at TEXT NOT NULL
        )
        """,
    )
    conn.commit()


# ── DNS (sadece liste — otomasyon yok) ─────────────────────────


def manual_dns_records(domain: str, region: str = "ap-southeast-1", alibaba_desc: dict | None = None) -> list[dict]:
    """DirectMail'in istediği tipik mail DNS kayıtları. Alibaba DescDomain
    yanıtı verilirse değerler oradan doldurulur; yoksa tipik değer gösterilir.
    NS kayıtlarına dokunulmaz (registrar'da, domain tamamen bırakılacaksa)."""
    domain = (domain or "").strip().lower()
    region = (region or "ap-southeast-1").strip()
    a = alibaba_desc or {}

    def pick(*keys):
        for k in keys:
            v = a.get(k)
            if v not in (None, ""):
                return str(v)
        return ""

    def fqdn(host, fallback):
        host = (host or "").strip().rstrip(".")
        if not host:
            return fallback
        if host == domain or host.endswith("." + domain):
            return host
        return f"{host}.{domain}"

    own_val = pick("DnsTxt")
    spf_val = pick("SpfRecordV2", "DnsSpf") or f"v=spf1 include:spfdm-{region}.aliyun.com -all"
    mx_val = pick("MxRecord", "DnsMx") or f"mxdm-{region}.aliyun.com"
    dkim_host = pick("DkimRR")
    dkim_val = pick("DkimPublicKey")
    dmarc_host = pick("DmarcHostRecord")
    dmarc_val = pick("DmarcRecord", "DnsDmarc")
    src = "alibaba" if a else "typical"
    return [
        {
            "purpose": "ownership",
            "type": "TXT",
            "host": f"aliyundm.{domain}",
            "value": own_val or "(Alibaba konsolundaki doğrulama değeri)",
            "source": "alibaba" if own_val else "typical",
        },
        {
            "purpose": "spf",
            "type": "TXT",
            "host": domain,
            "value": spf_val,
            "note": "SPF tek kayıttaysa sadece aliyun include kısmını çıkar.",
            "source": src,
        },
        {"purpose": "mx", "type": "MX", "host": domain, "value": mx_val, "source": src},
        {
            "purpose": "dkim",
            "type": "TXT",
            "host": fqdn(dkim_host, f"aliyun-{region}._domainkey.{domain}"),
            "value": f"v=DKIM1; k=rsa; p={dkim_val}" if dkim_val else "v=DKIM1; k=rsa; p=…",
            "source": "alibaba" if dkim_host else "typical",
        },
        {
            "purpose": "dmarc",
            "type": "TXT",
            "host": fqdn(dmarc_host, f"_dmarc.{domain}"),
            "value": dmarc_val or "v=DMARC1; p=none; …",
            "source": "alibaba" if dmarc_host else "typical",
        },
        {
            "purpose": "tracking",
            "type": "CNAME",
            "host": f"dmtrace.{domain}",
            "value": pick("CnameRecord") or "(varsa) Alibaba takip CNAME",
            "note": "Sadece open/click takibi açıldıysa vardır.",
            "source": src,
        },
    ]


# ── Alibaba DirectMail ─────────────────────────────────────────


def _alibaba_list(data: dict, outer: str, inner: str) -> list[dict]:
    d = data.get(outer) or data.get(outer.capitalize()) or {}
    if isinstance(d, dict):
        items = d.get(inner) or d.get(inner[:1].upper() + inner[1:]) or []
    else:
        items = d
    return [x for x in (items or []) if isinstance(x, dict)]


def _alibaba_call(conn, action: str, params: dict, call=None) -> dict:
    from mail_alibaba_report import _call_api, get_config

    cfg = get_config(conn)
    fn = call or _call_api
    return fn(cfg["ak_id"], cfg["ak_secret"], cfg["region"], action, params)


def alibaba_find_domain(conn, domain: str, call=None) -> dict | None:
    data = _alibaba_call(conn, "QueryDomainByParam", {"KeyWord": domain, "PageSize": 50}, call)
    for item in _alibaba_list(data, "data", "domain"):
        if str(item.get("DomainName") or "").strip().lower() == domain:
            return item
    return None


def alibaba_find_addresses(conn, domain: str, call=None) -> list[dict]:
    data = _alibaba_call(conn, "QueryMailAddressByParam", {"KeyWord": domain, "PageSize": 100}, call)
    suffix = "@" + domain
    return [
        x for x in _alibaba_list(data, "data", "mailAddress")
        if str(x.get("AccountName") or "").strip().lower().endswith(suffix)
    ]


def alibaba_describe(conn, domain: str, call=None) -> dict:
    """Salt-okunur: domain + adresler + DNS kayıt değerleri (DescDomain)."""
    from mail_alibaba_report import AlibabaReportError, get_config

    cfg = get_config(conn)
    if not cfg["configured"]:
        return {"ok": False, "configured": False, "error": "Alibaba AccessKey tanımlı değil."}
    try:
        dom = alibaba_find_domain(conn, domain, call)
        addrs = alibaba_find_addresses(conn, domain, call)
        desc = {}
        if dom and dom.get("DomainId"):
            desc = _alibaba_call(conn, "DescDomain", {"DomainId": dom["DomainId"]}, call) or {}
    except AlibabaReportError as exc:
        return {"ok": False, "configured": True, "error": str(exc)}
    return {
        "ok": True,
        "configured": True,
        "region": cfg["region"],
        "domain_found": bool(dom),
        "domain_id": (dom or {}).get("DomainId"),
        "addresses": [
            {"id": a.get("MailAddressId"), "account": a.get("AccountName")} for a in addrs
        ],
        "desc": desc,
    }


def alibaba_delete(conn, domain: str, call=None) -> dict:
    """Önce gönderen adresler, sonra domain. Alibaba'da yoksa ok=True (zaten yok)."""
    from mail_alibaba_report import AlibabaReportError, get_config

    cfg = get_config(conn)
    out = {"ok": False, "region": cfg["region"], "addresses_deleted": [], "domain_deleted": False}
    if not cfg["configured"]:
        out["error"] = "Alibaba AccessKey tanımlı değil (Ayarlar → Alibaba rapor)."
        return out
    try:
        for a in alibaba_find_addresses(conn, domain, call):
            _alibaba_call(conn, "DeleteMailAddress", {"MailAddressId": a.get("MailAddressId")}, call)
            out["addresses_deleted"].append(a.get("AccountName"))
        dom = alibaba_find_domain(conn, domain, call)
        if dom and dom.get("DomainId"):
            _alibaba_call(conn, "DeleteDomain", {"DomainId": dom["DomainId"]}, call)
            out["domain_deleted"] = True
        else:
            out["domain_missing"] = True
    except AlibabaReportError as exc:
        msg = str(exc)
        if "Forbidden" in msg or "NoPermission" in msg or "AccessDenied" in msg:
            msg += " — RAM kullanıcısına dm:DeleteMailAddress / dm:DeleteDomain izni gerekir (rapor anahtarı salt-okunur olabilir)."
        out["error"] = msg
        return out
    out["ok"] = True
    return out


# ── Plan + silme ───────────────────────────────────────────────


def _warmup_cohorts_with(conn, domain_id: int) -> list[str]:
    from mail_warmup_program import load_state

    st = load_state(conn)
    out = []
    for cohort, tr in (st.get("tracks") or {}).items():
        ids = [int(x) for x in (tr.get("domain_ids") or []) if str(x).isdigit() or isinstance(x, int)]
        if int(domain_id) in ids:
            out.append(cohort)
    return out


def build_delete_plan(conn, domain_id: int) -> dict | None:
    row = _d(fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (int(domain_id),)))
    if not row:
        return None
    did = int(row["id"])
    ph = ",".join("?" for _ in ACTIVE_CAMPAIGN_STATUSES)
    blocking = [
        _d(r) for r in fetchall(
            conn,
            f"SELECT id, name, status FROM mail_campaigns WHERE domain_id = ? AND status IN ({ph}) ORDER BY id",
            (did, *ACTIVE_CAMPAIGN_STATUSES),
        ) or []
    ]
    allocations = [
        _d(r) for r in fetchall(
            conn,
            """
            SELECT a.tenant_id, t.slug, t.name FROM mail_domain_allocations a
            LEFT JOIN mail_tenants t ON t.id = a.tenant_id
            WHERE a.domain_id = ? ORDER BY a.tenant_id
            """,
            (did,),
        ) or []
    ]
    ivr_rules = [
        _d(r) for r in fetchall(
            conn, "SELECT id, name, active FROM mail_ivr_rules WHERE domain_id = ? ORDER BY id", (did,)
        ) or []
    ]
    try:
        is_default = str(get_mail_setting(conn, "default_domain_id", "") or "").strip() == str(did)
    except Exception:
        is_default = False
    return {
        "domain_id": did,
        "domain": row.get("domain") or "",
        "from_address": f"{row.get('from_local') or 'info'}@{row.get('domain') or ''}",
        "warm_status": row.get("warm_status") or "",
        "can_delete": not blocking,
        "blocking_campaigns": blocking,
        "allocations": allocations,
        "warmup_cohorts": _warmup_cohorts_with(conn, did),
        "is_default_domain": is_default,
        "ivr_rules": ivr_rules,
        "campaigns_detached": int(scalar(conn, "SELECT COUNT(*) FROM mail_campaigns WHERE domain_id = ?", (did,)) or 0),
        "sends_kept": int(scalar(conn, "SELECT COUNT(*) FROM mail_sends WHERE domain_id = ?", (did,)) or 0),
    }


def _remove_from_warmup(conn, domain_id: int) -> list[str]:
    from mail_warmup_program import load_state, save_state

    st = load_state(conn)
    touched = []
    for cohort, tr in (st.get("tracks") or {}).items():
        ids = tr.get("domain_ids") or []
        keep = [x for x in ids if str(x) != str(domain_id)]
        if len(keep) != len(ids):
            tr["domain_ids"] = keep
            touched.append(cohort)
    if touched:
        save_state(conn, st)
    return touched


def delete_domain(conn, domain_id: int, *, actor: str = "", alibaba: bool = False, alibaba_call=None) -> dict:
    """Tek domain siler. Commit eder. Hata: LookupError / DomainDeleteBlocked / AlibabaDeleteFailed."""
    ensure_domain_delete_schema(conn)
    plan = build_delete_plan(conn, domain_id)
    if not plan:
        raise LookupError("Domain bulunamadı.")
    if not plan["can_delete"]:
        names = ", ".join(f"#{c['id']} {c['name']} ({c['status']})" for c in plan["blocking_campaigns"])
        raise DomainDeleteBlocked(f"Aktif gönderen kampanya var: {names}. Önce durdur/bitmesini bekle.", plan)

    domain = plan["domain"]
    did = plan["domain_id"]
    alibaba_res = None
    if alibaba:
        alibaba_res = alibaba_delete(conn, domain, call=alibaba_call)
        if not alibaba_res.get("ok"):
            raise AlibabaDeleteFailed(
                f"Alibaba silme başarısız — panelde silinmedi: {alibaba_res.get('error')}", alibaba_res
            )

    snapshot = _d(fetchone(conn, "SELECT * FROM mail_domains WHERE id = ?", (did,))) or {}
    snapshot.pop("smtp_password", None)
    snapshot.pop("smtp_password_enc", None)
    now = iso(utcnow())
    try:
        execute(conn, "UPDATE mail_sends SET domain_name = ?, domain_id = NULL WHERE domain_id = ?", (domain, did))
        execute(conn, "UPDATE mail_campaigns SET domain_name = ?, domain_id = NULL WHERE domain_id = ?", (domain, did))
        execute(conn, "UPDATE mail_ivr_rules SET domain_id = NULL WHERE domain_id = ?", (did,))
        execute(conn, "DELETE FROM mail_domain_allocations WHERE domain_id = ?", (did,))
        warmup_touched = _remove_from_warmup(conn, did)
        if plan["is_default_domain"]:
            upsert_mail_setting(conn, "default_domain_id", "")
        summary = {
            "allocations_removed": len(plan["allocations"]),
            "warmup_cohorts": warmup_touched,
            "default_cleared": plan["is_default_domain"],
            "campaigns_detached": plan["campaigns_detached"],
            "sends_kept": plan["sends_kept"],
            "ivr_rules_detached": len(plan["ivr_rules"]),
            "alibaba": alibaba_res,
        }
        insert_returning_id(
            conn,
            """
            INSERT INTO mail_domains_deleted (domain_id, domain, snapshot, summary, deleted_by, deleted_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                did,
                domain,
                json.dumps(snapshot, ensure_ascii=False, default=str),
                json.dumps(summary, ensure_ascii=False, default=str),
                (actor or "")[:120],
                now,
            ),
        )
        execute(conn, "DELETE FROM mail_domains WHERE id = ?", (did,))
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    return {"domain_id": did, "domain": domain, **summary}
