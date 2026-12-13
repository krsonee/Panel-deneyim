"""MakroLink — kısa link (makrovip.com / makrosms.com) → makroaff.com/KOD.

Akış: makrovip.com/xxx → https://makroaff.com/AFFKOD
GA4: tek property, Measurement Protocol (tüm short host'lar).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import string
import threading
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

from database import (
    execute,
    fetchall,
    fetchone,
    insert_returning_id,
    integrity_error_type,
    iso,
    scalar,
    uses_postgres,
    utcnow,
)

IntegrityError = integrity_error_type()

try:
    from panel_config import BRAND, PANEL_BRAND, feature_enabled as _panel_feature
except ImportError:
    BRAND = {"default_short_host": "", "default_aff_base": ""}
    PANEL_BRAND = "makro"

    def _panel_feature(name):
        return name != "smartico"

DEFAULT_PUBLIC_HOST = BRAND.get("default_short_host") or ""
DEFAULT_AFF_BASE = BRAND.get("default_aff_base") or ""
LEGACY_SMARTICO_AFF_HOST = "go.aff.makroaffi.com"
CURRENT_SMARTICO_AFF_HOST = "go.aff.affilatemakrobet.com"
CURRENT_SMARTICO_AFF_BASE = "https://go.aff.affilatemakrobet.com"
MAKRO_AFF_HOST = "makroaff.com"
MAKRO_AFF_BASE = "https://makroaff.com"
SMARTICO_ENABLED = _panel_feature("smartico")
# Bizzo: en fazla N short host; Makro: 0 = sınırsız
MAX_SHORT_HOSTS = int(BRAND.get("shortlink_max_hosts") or 0)


def default_root_redirect_url():
    """Kısa domain kökü (uzantısız) → canlı casino. Marka site_url, yoksa makrogir.com."""
    pack = BRAND.get("biolink_pack") or {}
    u = (pack.get("site_url") or "").strip()
    if not u:
        u = "https://www.bizzocasino168.com" if PANEL_BRAND == "bizzo" else "https://makrogir.com"
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u.rstrip("/")


def _normalize_root_redirect(raw):
    u = (raw or "").strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u.rstrip("/")


def _max_short_hosts():
    return int(BRAND.get("shortlink_max_hosts") or 0)


# Bizzo DB’de eski seed’den kalan Makro short host’lar — asla göstermeyiz / kaydetmeyiz
_BIZZO_BLOCKED_SHORT_HOSTS = frozenset({
    "makrovip.com",
    "makrogir.com",
    "vipmakro.com",
    "sada.com",
})
_BIZZO_BLOCKED_HOST_PREFIXES = (
    "makrobet",
    "makrovip",
    "makrogir",
    "vipmakro",
    "makroaffi",
)


def _is_blocked_short_host(host):
    """Panel host ve (Bizzo'da) Makro domainleri kısa link olamaz."""
    h = _clean_host(host)
    if not h:
        return False
    if h in ("makroz.ink", "www.makroz.ink", "takipmkr.onrender.com") or h.endswith(".onrender.com"):
        return True
    if PANEL_BRAND != "bizzo":
        return False
    if h in _BIZZO_BLOCKED_SHORT_HOSTS:
        return True
    for p in _BIZZO_BLOCKED_HOST_PREFIXES:
        if h == p or h.startswith(p + ".") or h.startswith(p):
            return True
    return False


def _fallback_short_host(category=""):
    if (category or "").strip().lower() == "sms":
        return "makrosms.com"
    return _clean_host(DEFAULT_PUBLIC_HOST) or "makrovip.com"


def _safe_short_host(host, category=""):
    h = _clean_host(host or "")
    if h and not _is_blocked_short_host(h):
        return h
    return _fallback_short_host(category)


def _filter_hosts_for_brand(hosts):
    return [h for h in (hosts or []) if h and not _is_blocked_short_host(h)]


def purge_foreign_short_hosts(conn):
    """Bizzo: makrovip vb. eski seed’i DB’den sil. Makro’da no-op."""
    if PANEL_BRAND != "bizzo":
        return False
    changed = False
    raw_hosts = get_setting(conn, "short_hosts", "") or ""
    default_host = _clean_host(get_setting(conn, "public_host", "") or "")
    hosts = _parse_host_list(raw_hosts, "")
    if default_host and default_host not in hosts:
        hosts.insert(0, default_host)
    cleaned = _filter_hosts_for_brand(hosts)
    if cleaned != hosts:
        upsert_setting(conn, "short_hosts", "\n".join(cleaned))
        changed = True
    if default_host and _is_blocked_short_host(default_host):
        upsert_setting(conn, "public_host", cleaned[0] if cleaned else "")
        changed = True
    elif cleaned and default_host and default_host not in cleaned:
        upsert_setting(conn, "public_host", cleaned[0])
        changed = True
    aff = (get_setting(conn, "aff_base", "") or "").strip().lower()
    if aff and ("makroaffi" in aff or "makrovip" in aff):
        upsert_setting(conn, "aff_base", "")
        changed = True
    if changed:
        conn.commit()
    return changed


CODE_ALPHABET = string.ascii_letters + string.digits
CODE_LEN = 7

# Varsayılan MakroLink kategorileri (DB boşsa seed)
DEFAULT_LINK_CATEGORIES = (
    "Marketing",
    "Call Center",
    "Sosyal Medya",
    "Mailing",
    "Sms",
    "Seo&Meta",
    "Twitter",
    "Instagram",
    "IVR",
)
# Geriye dönük alias
LINK_CATEGORIES = DEFAULT_LINK_CATEGORIES

_CATEGORY_ALIASES = {
    "twiter": "Twitter",
    "seo & meta": "Seo&Meta",
    "seo and meta": "Seo&Meta",
    "callcenter": "Call Center",
    "call-center": "Call Center",
    "sosyalmedya": "Sosyal Medya",
}


def _clean_category_name(name):
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name or len(name) > 48:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9ÇçĞğİıÖöŞşÜü &_+./\-]+", name):
        return ""
    return name


def list_categories(conn=None):
    """DB'deki kategori listesi; yoksa varsayılanlar (+ ilk erişimde seed)."""
    if conn is None:
        return list(DEFAULT_LINK_CATEGORIES)
    raw = (get_setting(conn, "categories", "") or "").strip()
    cats = []
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                for c in data:
                    cleaned = _clean_category_name(str(c))
                    if cleaned and cleaned.lower() not in {x.lower() for x in cats}:
                        cats.append(cleaned)
        except (TypeError, ValueError, json.JSONDecodeError):
            cats = []
    if not cats:
        cats = list(DEFAULT_LINK_CATEGORIES)
        upsert_setting(conn, "categories", json.dumps(cats, ensure_ascii=False))
    return cats


def save_categories(conn, categories):
    cats = []
    for c in categories or []:
        cleaned = _clean_category_name(str(c))
        if cleaned and cleaned.lower() not in {x.lower() for x in cats}:
            cats.append(cleaned)
    if not cats:
        raise ValueError("En az bir kategori kalmalı.")
    upsert_setting(conn, "categories", json.dumps(cats, ensure_ascii=False))
    return cats


def add_category(conn, name):
    cleaned = _clean_category_name(name)
    if not cleaned:
        raise ValueError("Geçersiz kategori adı (max 48 karakter, özel karakter yok).")
    cats = list_categories(conn)
    for c in cats:
        if c.lower() == cleaned.lower():
            return {"categories": cats, "added": c, "exists": True}
    cats.append(cleaned)
    save_categories(conn, cats)
    return {"categories": cats, "added": cleaned, "exists": False}


def remove_category(conn, name):
    cleaned = _clean_category_name(name)
    if not cleaned:
        raise ValueError("Kategori adı gerekli.")
    cats = list_categories(conn)
    new_cats = [c for c in cats if c.lower() != cleaned.lower()]
    if len(new_cats) == len(cats):
        raise ValueError("Kategori bulunamadı.")
    if not new_cats:
        raise ValueError("Son kategoriyi silemezsin.")
    save_categories(conn, new_cats)
    # Linklerdeki kategori adı kalabilir (filtrede görünür); zorunlu temizleme yok
    return {"categories": new_cats, "removed": cleaned}


def normalize_category(value, *, allow_empty=True, conn=None):
    raw = (value or "").strip()
    if not raw:
        if allow_empty:
            return ""
        raise ValueError("Kategori gerekli.")
    cats = list_categories(conn)
    cmap = {c.lower(): c for c in cats}
    canon = cmap.get(raw.lower())
    if not canon:
        alias = _CATEGORY_ALIASES.get(raw.lower())
        if alias and alias.lower() in cmap:
            canon = cmap[alias.lower()]
        elif alias:
            # Alias varsayılan isimde ama listeden silinmiş olabilir
            canon = None
    if not canon:
        raise ValueError(
            "Geçersiz kategori. Seçenekler: " + ", ".join(cats)
        )
    return canon

RESERVED_PATHS = frozenset({
    "", "admin", "api", "static", "demo", "r", "health", "favicon.ico",
    "robots.txt", "sitemap.xml", "login", "logout", "mail", "mailing",
})


def get_setting(conn, key, default=None):
    val = scalar(conn, "SELECT value FROM makrolink_settings WHERE key = ?", (key,))
    return val if val is not None else default


def upsert_setting(conn, key, value):
    if uses_postgres():
        execute(
            conn,
            """
            INSERT INTO makrolink_settings (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            (key, str(value)),
        )
    else:
        execute(
            conn,
            "INSERT OR REPLACE INTO makrolink_settings (key, value) VALUES (?, ?)",
            (key, str(value)),
        )
    conn.commit()


def _normalize_domain(domain):
    """app.py'deki normalize_domain ile aynı mantık (tracked_links ile uyumlu kalması için)."""
    raw = (domain or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw or raw.startswith("//"):
        if not raw.startswith(("http://", "https://", "//")):
            raw = "https://" + raw.lstrip("/")
        d = (urlparse(raw).hostname or "").strip().lower()
    else:
        d = raw.split("/")[0].split("?")[0].split("#")[0].strip().lower()
    d = d.removeprefix("www.")
    if d == "127.0.0.1":
        return "localhost"
    return d


def _sync_tracked_link(conn, domain, ref_code, label):
    """MakroLink'in hedef domaini + kısa kodunu tracked_links'e UPSERT eder,
    böylece bu linkten gelen ziyaretçiler takip listesinde MakroLink etiketiyle görünür."""
    domain = _normalize_domain(domain)
    ref_code = (ref_code or "").strip()
    label = (label or "").strip()[:200]
    if not domain or not ref_code:
        return
    now = iso(utcnow())
    existing = fetchone(
        conn,
        "SELECT id FROM tracked_links WHERE domain = ? AND ref_code = ?",
        (domain, ref_code),
    )
    if existing:
        execute(
            conn,
            "UPDATE tracked_links SET label = ? WHERE id = ?",
            (label, existing["id"]),
        )
        return
    try:
        insert_returning_id(
            conn,
            "INSERT INTO tracked_links (domain, ref_code, label, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
            (domain, ref_code, label, now, "makrolink"),
        )
    except IntegrityError:
        # Yarış durumu — muhtemelen aynı anda oluştu, etiketi güncelle.
        execute(
            conn,
            "UPDATE tracked_links SET label = ? WHERE domain = ? AND ref_code = ?",
            (label, domain, ref_code),
        )


def _sync_makrolink_tracking(conn, *, target_domain, code, label, affiliate_id=""):
    """Online takip için hedef domain'e hem kısa kodu hem Smartico affid'i kaydet.

    Casino sitede tracker.js varsa:
    - ?ref=makrolink-kodu  → kısa kod eşleşir
    - ?affid=12345         → Affiliate ID notu eşleşir (Smartico genelde bunu taşır)
    """
    if not target_domain:
        return
    _sync_tracked_link(conn, target_domain, code, label)
    aff = (affiliate_id or "").strip()
    if aff and aff.lower() != (code or "").strip().lower():
        _sync_tracked_link(conn, target_domain, aff, f"{label} (affid)")


MAX_ONLINE_GROUP = 150


def expand_online_domain_group(raw):
    """Canlı casino domain grubu: 'makrobet804-820' veya satır/virgül ile tek domainler.

    Aralık sözdizimi app.expand_domain_line ile aynı: prefix + start-end → prefixN.com
    """
    if isinstance(raw, list):
        lines = raw
    else:
        lines = str(raw or "").replace(",", "\n").split("\n")

    domains = []
    seen = set()
    for line in lines:
        line = (line or "").strip()
        if not line or line.startswith("#"):
            continue
        compact = re.sub(r"\s+", "", line)
        range_match = re.match(r"^([a-zA-Z][a-zA-Z0-9]*?)(\d+)-(\d+)$", compact, re.I)
        if range_match:
            prefix = range_match.group(1).lower()
            start = int(range_match.group(2))
            end = int(range_match.group(3))
            if start > end:
                start, end = end, start
            count = end - start + 1
            if count > MAX_ONLINE_GROUP:
                raise ValueError(
                    f"Online domain grubu en fazla {MAX_ONLINE_GROUP} domain olabilir "
                    f"({count} istendi). Dar bir canlı pencere kullan: örn. makrobet804-820"
                )
            for num in range(start, end + 1):
                d = f"{prefix}{num}.com"
                if d not in seen:
                    seen.add(d)
                    domains.append(d)
            continue
        d = _normalize_domain(line)
        if d and d not in seen:
            seen.add(d)
            domains.append(d)

    if len(domains) > MAX_ONLINE_GROUP:
        raise ValueError(
            f"Online domain grubu en fazla {MAX_ONLINE_GROUP} domain olabilir ({len(domains)})."
        )
    return domains


def get_online_domain_group_raw(conn):
    return (get_setting(conn, "online_domain_group", "") or "").strip()


def get_online_domains(conn):
    """Ayarlardaki canlı gruptan domain listesi (boş = online sync yok)."""
    try:
        return expand_online_domain_group(get_online_domain_group_raw(conn))
    except ValueError:
        return []


def _sync_makrolink_to_online_group(conn, *, code, label, affiliate_id=""):
    """Link'in kod + Affid'ini canlı domain grubundaki TÜM domainlere yazar."""
    domains = get_online_domains(conn)
    if not domains:
        return 0
    for domain in domains:
        _sync_makrolink_tracking(
            conn,
            target_domain=domain,
            code=code,
            label=label,
            affiliate_id=affiliate_id,
        )
    return len(domains)


def _clean_host(host):
    host = (host or "").strip().lower()
    host = host.replace("https://", "").replace("http://", "").strip("/").split("/")[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def _parse_host_list(raw, fallback=DEFAULT_PUBLIC_HOST):
    hosts = []
    seen = set()
    for part in re.split(r"[\s,;]+", str(raw or "")):
        h = _clean_host(part)
        if not h or "." not in h or h in seen:
            continue
        seen.add(h)
        hosts.append(h)
    fb = _clean_host(fallback) if fallback else ""
    if not hosts and fb and "." in fb:
        return [fb]
    return hosts


def get_config(conn, include_secrets=False):
    default_host = _clean_host(get_setting(conn, "public_host", DEFAULT_PUBLIC_HOST) or DEFAULT_PUBLIC_HOST)
    if default_host and _is_blocked_short_host(default_host):
        default_host = _fallback_short_host()
    hosts = _parse_host_list(get_setting(conn, "short_hosts", ""), default_host or DEFAULT_PUBLIC_HOST)
    if default_host and default_host not in hosts:
        hosts.insert(0, default_host)
    # Panel host + Bizzo'da makro seed asla kısa domain listesinde durmasın
    hosts = _filter_hosts_for_brand(hosts)
    if default_host and _is_blocked_short_host(default_host):
        default_host = hosts[0] if hosts else _fallback_short_host()
    elif default_host and default_host not in hosts:
        default_host = hosts[0] if hosts else _fallback_short_host()
    if not default_host and hosts:
        default_host = hosts[0]
    if not default_host and PANEL_BRAND == "makro":
        default_host = "makrovip.com"

    scheme = (get_setting(conn, "public_scheme", "https") or "https").strip().lower()
    if scheme not in ("https", "http"):
        scheme = "https"
    aff_base = (get_setting(conn, "aff_base", DEFAULT_AFF_BASE) or DEFAULT_AFF_BASE or "").strip().rstrip("/")
    if aff_base and not aff_base.startswith("http"):
        aff_base = "https://" + aff_base
    if not SMARTICO_ENABLED:
        aff_base = ""
    if PANEL_BRAND == "bizzo" and aff_base and ("makroaffi" in aff_base.lower() or "makrovip" in aff_base.lower()):
        aff_base = ""

    mid = (get_setting(conn, "ga4_measurement_id", "") or "").strip()
    secret = (get_setting(conn, "ga4_api_secret", "") or "").strip()
    group_raw = get_online_domain_group_raw(conn)
    try:
        online_domains = expand_online_domain_group(group_raw) if group_raw else []
        online_group_error = ""
    except ValueError as exc:
        online_domains = []
        online_group_error = str(exc)

    max_hosts = _max_short_hosts()
    cfg = {
        "public_host": default_host or "",
        "short_hosts": hosts,
        "public_scheme": scheme,
        "aff_base": aff_base,
        "smartico_enabled": SMARTICO_ENABLED,
        "online_domain_group": group_raw,
        "online_domains": online_domains,
        "online_domain_count": len(online_domains),
        "online_group_error": online_group_error,
        "ga4_measurement_id": mid,
        "ga4_configured": bool(mid and secret),
        "categories": list_categories(conn),
        "max_short_hosts": max_hosts,
        "brand": PANEL_BRAND,
        "root_redirect_url": (
            _normalize_root_redirect(get_setting(conn, "root_redirect_url", "") or "")
            or default_root_redirect_url()
        ),
    }
    if include_secrets:
        cfg["ga4_api_secret"] = secret
    else:
        cfg["ga4_api_secret_set"] = bool(secret)
    return cfg


def save_config(
    conn,
    public_host=None,
    short_hosts=None,
    public_scheme=None,
    aff_base=None,
    ga4_measurement_id=None,
    ga4_api_secret=None,
    online_domain_group=None,
    root_redirect_url=None,
):
    if short_hosts is not None:
        if isinstance(short_hosts, list):
            raw = "\n".join(str(x) for x in short_hosts)
        else:
            raw = str(short_hosts)
        hosts = _parse_host_list(raw, DEFAULT_PUBLIC_HOST)
        panel_blocked = [
            h for h in hosts
            if h in ("makroz.ink", "www.makroz.ink", "takipmkr.onrender.com") or h.endswith(".onrender.com")
        ]
        brand_blocked = [h for h in hosts if _is_blocked_short_host(h) and h not in panel_blocked]
        if brand_blocked:
            raise ValueError(
                "Bu panelde Makro domain kullanılamaz: " + ", ".join(brand_blocked)
            )
        hosts = _filter_hosts_for_brand(hosts)
        max_hosts = _max_short_hosts()
        if max_hosts and len(hosts) > max_hosts:
            raise ValueError(f"En fazla {max_hosts} kısa domain eklenebilir.")
        if max_hosts and not hosts:
            raise ValueError("En az bir kısa domain gerekli.")
        upsert_setting(conn, "short_hosts", "\n".join(hosts))
        # public_host listede yoksa ilkini varsayılan yap
        current_default = _clean_host(get_setting(conn, "public_host", "") or "")
        if hosts and (not current_default or current_default not in hosts or _is_blocked_short_host(current_default)):
            upsert_setting(conn, "public_host", hosts[0])
        elif not hosts and PANEL_BRAND == "bizzo":
            upsert_setting(conn, "public_host", "")

    if public_host is not None:
        host = _clean_host(public_host) or _clean_host(DEFAULT_PUBLIC_HOST)
        hosts_now = _filter_hosts_for_brand(
            _parse_host_list(get_setting(conn, "short_hosts", ""), "")
        )
        # Boş public_host + dolu short_hosts → ilk host'u koru (kazara silme)
        if not host:
            if hosts_now:
                host = hosts_now[0]
            else:
                upsert_setting(conn, "public_host", "")
                host = ""
        if host and _is_blocked_short_host(host):
            if PANEL_BRAND == "makro":
                host = _fallback_short_host()
            else:
                raise ValueError(f"Bu panelde Makro domain kullanılamaz: {host}")
        if host:
            upsert_setting(conn, "public_host", host)
            # Varsayılanı listeye ekle
            hosts = list(hosts_now)
            if host not in hosts:
                hosts.insert(0, host)
                max_hosts = _max_short_hosts()
                if max_hosts and len(hosts) > max_hosts:
                    raise ValueError(f"En fazla {max_hosts} kısa domain eklenebilir.")
                upsert_setting(conn, "short_hosts", "\n".join(hosts))
            elif hosts != _parse_host_list(get_setting(conn, "short_hosts", ""), ""):
                upsert_setting(conn, "short_hosts", "\n".join(hosts))

    if public_scheme is not None:
        scheme = (public_scheme or "https").strip().lower()
        upsert_setting(conn, "public_scheme", scheme if scheme in ("https", "http") else "https")

    if aff_base is not None:
        # Bizzo / Smartico kapalı: aff_base zorunlu değil, boş kaydet
        if not SMARTICO_ENABLED:
            upsert_setting(conn, "aff_base", "")
        else:
            base = (aff_base or "").strip().rstrip("/")
            if base and not base.startswith("http"):
                base = "https://" + base
            if not base or not _valid_url(base + "/x"):
                raise ValueError("Geçerli Smartico aff base gerekli (örn. https://go.aff.affilatemakrobet.com).")
            upsert_setting(conn, "aff_base", base)

    if online_domain_group is not None:
        raw_group = str(online_domain_group or "").strip()
        # Validate (boş serbest)
        if raw_group:
            expand_online_domain_group(raw_group)
        upsert_setting(conn, "online_domain_group", raw_group)

    if ga4_measurement_id is not None:
        mid = (ga4_measurement_id or "").strip().upper()
        if mid and not re.fullmatch(r"G-[A-Z0-9]+", mid):
            raise ValueError("GA4 Measurement ID G-XXXXXXXX formatında olmalı.")
        upsert_setting(conn, "ga4_measurement_id", mid)

    if ga4_api_secret is not None:
        # Boş string = silme; dolu = kaydet. None = dokunma — caller boş bırakırsa silmesin
        secret = (ga4_api_secret or "").strip()
        if secret:
            upsert_setting(conn, "ga4_api_secret", secret)
        elif ga4_api_secret == "":
            upsert_setting(conn, "ga4_api_secret", "")

    if root_redirect_url is not None:
        u = _normalize_root_redirect(root_redirect_url)
        if not u:
            upsert_setting(conn, "root_redirect_url", "")
        else:
            if not _valid_url(u):
                raise ValueError("Geçerli kök yönlendirme URL'si gerekli (örn. https://makrogir.com).")
            dest_host = _clean_host(urlparse(u).hostname or "")
            if dest_host in _SHORTLINK_ONLY_HOSTS or is_panel_host(dest_host):
                raise ValueError("Kök yönlendirme kısa domain veya panele olamaz.")
            upsert_setting(conn, "root_redirect_url", u)

    return get_config(conn, include_secrets=False)


def _gen_code(n=CODE_LEN):
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(n))


def _valid_code(code):
    code = (code or "").strip()
    if not code or len(code) > 32:
        return False
    if code.lower() in RESERVED_PATHS:
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9_-]+", code))


def _valid_url(url):
    url = (url or "").strip()
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc)


def _aff_host(conn):
    if not SMARTICO_ENABLED:
        return ""
    base = (get_config(conn).get("aff_base") or DEFAULT_AFF_BASE or "").rstrip("/")
    if not base:
        return ""
    if not base.startswith("http"):
        base = "https://" + base
    return (urlparse(base).netloc or "").lower().removeprefix("www.")


def is_smartico_destination(conn, url):
    """Hedef Smartico go.aff mi? (özellik kapalıysa her zaman False)"""
    if not SMARTICO_ENABLED:
        return False
    u = (url or "").strip()
    if not u:
        return False
    if re.fullmatch(r"[A-Za-z0-9_-]{4,64}", u) and "://" not in u and "/" not in u:
        return True
    if not u.startswith("http"):
        u = "https://" + u.lstrip("/")
    host = (urlparse(u).netloc or "").lower().removeprefix("www.")
    aff = _aff_host(conn)
    return bool(aff and (host == aff or host.endswith("." + aff) or "go.aff." in host))


def normalize_smartico_aff_url(conn, raw):
    if not SMARTICO_ENABLED:
        raise ValueError("Smartico bu panelde kapalı. Tam site URL'si girin (https://…).")
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("Hedef link gerekli.")
    base = (get_config(conn).get("aff_base") or "").rstrip("/")
    if not base:
        raise ValueError("Smartico aff base tanımlı değil.")

    if re.fullmatch(r"[A-Za-z0-9_-]{4,64}", raw) and "://" not in raw and "/" not in raw:
        return f"{base}/{raw}"

    if not raw.startswith("http"):
        raw = "https://" + raw.lstrip("/")

    p = urlparse(raw)
    if not p.netloc:
        raise ValueError("Geçerli URL gerekli.")

    slug = (p.path or "").strip("/")
    if not slug:
        raise ValueError("Link path/slug eksik.")
    out = f"{base}/{slug.split('/')[0]}"
    if p.query:
        out += "?" + p.query
    if p.fragment:
        out += "#" + p.fragment
    return out


def _is_bare_aff_code(raw):
    raw = (raw or "").strip()
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{4,64}", raw) and "://" not in raw and "/" not in raw)


def normalize_destination_url(conn, raw):
    """Hedef: https://makroaff.com/KOD veya tam site URL'si. Smartico go.aff'e çevrilmez."""
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("Hedef link gerekli.")

    if _is_bare_aff_code(raw):
        return f"{MAKRO_AFF_BASE}/{raw}"

    if not raw.startswith("http"):
        raw = "https://" + raw.lstrip("/")

    if not _valid_url(raw):
        raise ValueError("Geçerli hedef URL gerekli (https://…).")

    p = urlparse(raw)
    host = (p.netloc or "").lower().removeprefix("www.")
    # makroaff.com/KOD — path'teki affiliate kodu aynen kalır
    if host == MAKRO_AFF_HOST or host.endswith("." + MAKRO_AFF_HOST):
        path = p.path or "/"
        out = f"{p.scheme}://{host}{path}"
        if p.query:
            out += "?" + p.query
        if p.fragment:
            out += "#" + p.fragment
        return out

    p = urlparse(raw)
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = p.path or "/"
    out = f"{p.scheme}://{host}{path}"
    if p.query:
        out += "?" + p.query
    if p.fragment:
        out += "#" + p.fragment
    return out


def _host_matches_casino_token(host, token):
    """Sadece birebir host etiketi: makrobet804.com / www.makrobet804.com.

    Eşleşmez: go.aff…, vipmakro.com, makrobet804x.com, foo-makrobet804.com
    """
    host = (host or "").lower().strip()
    token = (token or "").lower().strip()
    if not host or not token:
        return False
    if host.startswith("www."):
        host = host[4:]
    labels = host.split(".")
    return bool(labels) and labels[0] == token


def _rewrite_host_token(host, from_token, to_token):
    host = (host or "").lower().strip()
    had_www = host.startswith("www.")
    bare = host[4:] if had_www else host
    labels = bare.split(".")
    if not labels or labels[0] != from_token:
        return None
    labels[0] = to_token
    new_bare = ".".join(labels)
    return ("www." + new_bare) if had_www else new_bare


def _destination_host(dest):
    raw = (dest or "").strip()
    if not raw:
        return ""
    p = urlparse(raw if "://" in raw else "https://" + raw.lstrip("/"))
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _swap_destination_host(dest, old_host, new_host):
    """Sadece host değişir; path / query / fragment (örn. /417389cp) durur."""
    dest = (dest or "").strip()
    old_host = _clean_host(old_host)
    new_host = _clean_host(new_host)
    if not dest or not old_host or not new_host:
        return dest, False
    raw = dest if "://" in dest else "https://" + dest.lstrip("/")
    p = urlparse(raw)
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host != old_host:
        return dest, False
    netloc = new_host
    if p.port:
        netloc = f"{new_host}:{p.port}"
    new = urlparse("")._replace(
        scheme=p.scheme or "https",
        netloc=netloc,
        path=p.path,
        params=p.params,
        query=p.query,
        fragment=p.fragment,
    ).geturl()
    return new, new != dest


def rewrite_legacy_smartico_aff_host(conn):
    """Tüm kısa link hedeflerinde go.aff.makroaffi.com → go.aff.affilatemakrobet.com.

    Kod, etiket, kategori, short_host, /417389cp path’ine dokunmaz.
    """
    if PANEL_BRAND != "makro":
        return {"updated": 0, "aff_base_updated": False, "scanned": 0, "skipped_other": 0}

    rows = fetchall(conn, "SELECT id, destination_url FROM makrolink_links") or []
    updated = 0
    skipped_other = 0
    already = 0
    for row in rows:
        dest = (dict(row).get("destination_url") or "").strip()
        host = _destination_host(dest)
        if host == CURRENT_SMARTICO_AFF_HOST:
            already += 1
            continue
        new_url, changed = _swap_destination_host(dest, LEGACY_SMARTICO_AFF_HOST, CURRENT_SMARTICO_AFF_HOST)
        if not changed:
            if dest and "makroaffi" in dest.lower():
                skipped_other += 1
            continue
        execute(
            conn,
            "UPDATE makrolink_links SET destination_url = ? WHERE id = ?",
            (new_url, int(row["id"])),
        )
        updated += 1

    aff = (get_setting(conn, "aff_base", "") or "").strip()
    aff_host = _destination_host(aff) if aff else ""
    aff_base_updated = False
    if aff_host == LEGACY_SMARTICO_AFF_HOST or "makroaffi" in aff.lower() or (updated and aff_host != CURRENT_SMARTICO_AFF_HOST):
        upsert_setting(conn, "aff_base", CURRENT_SMARTICO_AFF_BASE)
        aff_base_updated = True
    elif not aff and (updated or already):
        upsert_setting(conn, "aff_base", CURRENT_SMARTICO_AFF_BASE)
        aff_base_updated = True

    conn.commit()
    return {
        "updated": updated,
        "already": already,
        "scanned": len(rows),
        "skipped_other": skipped_other,
        "aff_base_updated": aff_base_updated,
        "from_host": LEGACY_SMARTICO_AFF_HOST,
        "to_host": CURRENT_SMARTICO_AFF_HOST,
    }


def bulk_rewrite_destination_hosts(conn, *, prefix="makrobet", from_num=None, to_num=None,
                                   from_host="", to_host=""):
    """Sadece seçilen host'u değiştir; path/kod/etiket/kategori durur.

    Numara modu (makrobet804→805): go.aff ve diğer domainler değişmez.
    Tam host modu: birebir host eşleşmesi (go.aff dahil).
    """
    prefix = re.sub(r"[^a-z0-9-]", "", (prefix or "makrobet").strip().lower()) or "makrobet"
    from_host = _normalize_domain(from_host) if from_host else ""
    to_host = _normalize_domain(to_host) if to_host else ""

    use_num = from_num is not None and to_num is not None and str(from_num) != "" and str(to_num) != ""
    if use_num:
        try:
            from_n = int(from_num)
            to_n = int(to_num)
        except (TypeError, ValueError):
            raise ValueError("Eski/yeni numara sayı olmalı (örn. 804 → 805).")
        if from_n < 1 or to_n < 1 or from_n > 99999 or to_n > 99999:
            raise ValueError("Numara 1–99999 arasında olmalı.")
        if from_n == to_n:
            raise ValueError("Eski ve yeni numara aynı olamaz.")
        from_token = f"{prefix}{from_n}"
        to_token = f"{prefix}{to_n}"
    else:
        if not from_host or not to_host:
            raise ValueError("Önek+numara veya eski/yeni domain gir.")
        if from_host == to_host:
            raise ValueError("Eski ve yeni domain aynı olamaz.")
        from_token = from_host.split(".")[0]
        to_token = to_host.split(".")[0]
        # Tam host modunda da sadece birebir host (path değil)
        if "." in from_host and from_host.split(".")[0] != from_token:
            raise ValueError("Geçersiz eski domain.")

    rows = fetchall(
        conn,
        "SELECT id, destination_url FROM makrolink_links WHERE COALESCE(is_active, 1) = 1",
    ) or []
    now = iso(utcnow())
    updated = []
    skipped_smartico = 0
    skipped_other = 0
    for row in rows:
        d = dict(row)
        dest = (d.get("destination_url") or "").strip()
        if not dest:
            continue
        p = urlparse(dest if "://" in dest else "https://" + dest)
        host = (p.netloc or "").lower()
        if not host:
            skipped_other += 1
            continue

        if use_num or not from_host:
            if is_smartico_destination(conn, dest):
                skipped_smartico += 1
                continue
            if not _host_matches_casino_token(host, from_token):
                skipped_other += 1
                continue
            new_host = _rewrite_host_token(host, from_token, to_token)
        else:
            # Tam host: birebir eşleşme (www farkı tolere). Path durur; go.aff dahil.
            bare = host[4:] if host.startswith("www.") else host
            if bare != from_host:
                skipped_other += 1
                continue
            new_host = to_host

        if not new_host or new_host == host:
            skipped_other += 1
            continue

        path = p.path or "/"
        new_url = f"{p.scheme or 'https'}://{new_host}{path}"
        if p.query:
            new_url += "?" + p.query
        if p.fragment:
            new_url += "#" + p.fragment
        execute(
            conn,
            "UPDATE makrolink_links SET destination_url = ?, updated_at = ? WHERE id = ?",
            (new_url, now, int(d["id"])),
        )
        updated.append({"id": int(d["id"]), "from": dest, "to": new_url})
    conn.commit()
    return {
        "updated": len(updated),
        "skipped_smartico": skipped_smartico,
        "skipped_other": skipped_other,
        "from_token": from_token if use_num else from_host,
        "to_token": to_token if use_num else to_host,
        "items": updated[:50],
    }


def short_url(conn, code, host=None, category=""):
    cfg = get_config(conn)
    h = _safe_short_host(host or cfg.get("public_host") or "", category)
    return f"{cfg['public_scheme']}://{h}/{code}"


def short_urls_for_code(conn, code):
    """Tüm kayıtlı short host’larda aynı kodun URL listesi."""
    cfg = get_config(conn)
    code = (code or "").strip()
    if not code:
        return []
    out = []
    for h in cfg.get("short_hosts") or []:
        if h and not _is_blocked_short_host(h):
            out.append(f"{cfg['public_scheme']}://{h}/{code}")
    if not out and cfg.get("public_host"):
        out.append(f"{cfg['public_scheme']}://{cfg['public_host']}/{code}")
    return out


def _row_to_dict(conn, row):
    if not row:
        return None
    d = dict(row)
    cat = (d.get("category") or "").strip()
    try:
        bound = _safe_short_host(d.get("short_host") or "", cat)
    except Exception:
        bound = _fallback_short_host(cat)
    d["short_host"] = bound
    d["short_url"] = short_url(conn, d["code"], host=bound, category=cat)
    all_urls = short_urls_for_code(conn, d["code"])
    if d["short_url"] and d["short_url"] not in all_urls:
        all_urls = [d["short_url"]] + all_urls
    if d["short_url"] and d["short_url"] in all_urls:
        all_urls = [d["short_url"]] + [u for u in all_urls if u != d["short_url"]]
    d["short_urls"] = all_urls
    d["clicks"] = int(d.get("click_count") or 0)
    # Panel host üzerinden test (DNS/custom domain hazır olmasa da)
    code = (d.get("code") or "").strip()
    d["panel_url"] = f"/r/{code}" if code else ""
    d["test_url"] = d["panel_url"]
    return d


def list_links(conn, q_text=None, limit=5000):
    rows = fetchall(
        conn,
        """
        SELECT * FROM makrolink_links
        WHERE COALESCE(is_active, 1) = 1
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (int(limit),),
    )
    items = [_row_to_dict(conn, r) for r in rows]
    q_text = (q_text or "").strip().lower()
    if q_text:
        items = [
            x for x in items
            if q_text in (x.get("code") or "").lower()
            or q_text in (x.get("label") or "").lower()
            or q_text in (x.get("destination_url") or "").lower()
            or q_text in (x.get("affiliate_id") or "").lower()
            or q_text in (x.get("ref_code") or "").lower()
            or q_text in (x.get("category") or "").lower()
            or q_text in (x.get("short_host") or "").lower()
        ]
    return items


def _allowed_short_hosts(conn):
    cfg = get_config(conn)
    hosts = [h for h in (cfg.get("short_hosts") or []) if h and not _is_blocked_short_host(h)]
    ph = _safe_short_host(cfg.get("public_host") or "")
    if ph and ph not in hosts:
        hosts.append(ph)
    return hosts, ph


def resolve_bound_short_host(conn, raw, *, required=False):
    """Oluşturma/düzenlemede seçilen kısa domain. Boş = tüm host’larda açılır (eski davranış)."""
    allowed, public_host = _allowed_short_hosts(conn)
    h = _clean_host(raw)
    if h:
        if _is_blocked_short_host(h):
            raise ValueError("makroz.ink paneldir, kısa link değil. makrovip.com veya makrosms.com seç.")
        if h not in allowed:
            raise ValueError("Bu kısa domain listede yok. Önce Ayarlar’dan ekle.")
        return h
    if required:
        if len(allowed) == 1:
            return allowed[0]
        if public_host and len(allowed) <= 1:
            return public_host
        raise ValueError("Kısa link hangi domain üzerinden oluşacak, seç.")
    return ""


def get_link_by_code(conn, code, active_only=True, host=None, require_host=False):
    code = (code or "").strip().lower()
    if not _valid_code(code):
        return None
    extra = " AND COALESCE(is_active, 1) = 1" if active_only else ""
    host = _clean_host(host) if host else ""
    row = None
    used_host_filter = False
    if require_host and host:
        try:
            row = fetchone(
                conn,
                """
                SELECT * FROM makrolink_links
                WHERE lower(code) = ?""" + extra + """
                  AND (TRIM(COALESCE(short_host, '')) = '' OR lower(short_host) = ?)
                """,
                (code, host),
            )
            used_host_filter = True
        except Exception as exc:
            # short_host kolonu yok / transaction abort → host filtresiz devam
            print(f"⚠️  get_link_by_code host filter: {exc}")
            try:
                conn.rollback()
            except Exception:
                pass
            used_host_filter = False
            row = None
    if not used_host_filter:
        row = fetchone(
            conn,
            "SELECT * FROM makrolink_links WHERE lower(code) = ?" + extra,
            (code,),
        )
    return _row_to_dict(conn, row) if row else None


def create_link(
    conn,
    destination_url,
    label="",
    code=None,
    affiliate_id="",
    smartico_link_id="",
    ref_code="",
    created_by="",
    target_domain=None,
    category="",
    short_host=None,
):
    destination_url = normalize_destination_url(conn, destination_url)
    if not _valid_url(destination_url):
        raise ValueError("Geçerli hedef URL gerekli.")

    label = (label or "").strip()[:200]
    if not label:
        raise ValueError("Etiket gerekli.")
    code = (code or "").strip().lower()
    if not code:
        raise ValueError("Özel kod gerekli.")
    if not _valid_code(code):
        raise ValueError("Kod geçersiz (harf/rakam/_/- , reserved değil).")
    cfg_hosts = get_config(conn)
    if PANEL_BRAND == "bizzo" and not (cfg_hosts.get("short_hosts") or cfg_hosts.get("public_host")):
        raise ValueError(
            "Önce Kısa domainler'e domain ekle ve Kaydet (örn. bizzokazan.site). "
            "Render Custom Domain + Cloudflare DNS şart."
        )
    affiliate_id = (affiliate_id or "").strip()[:64]
    smartico_link_id = (smartico_link_id or "").strip()[:64]
    ref_code = (ref_code or "").strip()[:128]
    created_by = (created_by or "").strip()[:64]
    target_domain = _normalize_domain(target_domain) if target_domain else ""
    # Per-link domain yerine canlı grup kullanılır; kayıtta grup özetini sakla (geriye dönük alan)
    if not target_domain:
        group_raw = get_online_domain_group_raw(conn)
        if group_raw:
            target_domain = ("group:" + group_raw)[:200]
    category = normalize_category(category, allow_empty=False, conn=conn)
    bound_host = resolve_bound_short_host(
        conn, short_host, required=(PANEL_BRAND != "bizzo")
    )
    now = iso(utcnow())

    # smartico_link_id sadece gerçek go.aff hedeflerinde
    if is_smartico_destination(conn, destination_url):
        slug = urlparse(destination_url).path.strip("/").split("/")[0]
        if not smartico_link_id and slug:
            smartico_link_id = slug[:64]
    else:
        smartico_link_id = ""

    revive_id = None
    existing = fetchone(
        conn,
        "SELECT id, is_active FROM makrolink_links WHERE lower(code) = ?",
        (code,),
    )
    if existing:
        if int(existing["is_active"] or 0) == 1:
            raise ValueError("Bu kısa kod zaten kullanılıyor.")
        # Pasif (silinmiş) linkin kodu — yeniden canlandır, yeni verilerle güncelle.
        revive_id = existing["id"]

    if revive_id is not None:
        execute(
            conn,
            """
            UPDATE makrolink_links
            SET code = ?, destination_url = ?, label = ?, affiliate_id = ?, smartico_link_id = ?,
                ref_code = ?, click_count = 0, is_active = 1, created_by = ?,
                created_at = ?, updated_at = ?, target_domain = ?, category = ?, short_host = ?
            WHERE id = ?
            """,
            (
                code, destination_url, label, affiliate_id, smartico_link_id, ref_code,
                created_by, now, now, target_domain, category, bound_host, revive_id,
            ),
        )
        link_id = revive_id
    elif uses_postgres():
        cur = execute(
            conn,
            """
            INSERT INTO makrolink_links
              (code, destination_url, label, affiliate_id, smartico_link_id, ref_code,
               click_count, is_active, created_by, created_at, updated_at, target_domain, category, short_host)
            VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                code, destination_url, label, affiliate_id, smartico_link_id, ref_code,
                created_by, now, now, target_domain, category, bound_host,
            ),
        )
        link_id = cur.fetchone()["id"]
    else:
        cur = execute(
            conn,
            """
            INSERT INTO makrolink_links
              (code, destination_url, label, affiliate_id, smartico_link_id, ref_code,
               click_count, is_active, created_by, created_at, updated_at, target_domain, category, short_host)
            VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?, ?, ?, ?)
            """,
            (
                code, destination_url, label, affiliate_id, smartico_link_id, ref_code,
                created_by, now, now, target_domain, category, bound_host,
            ),
        )
        link_id = cur.lastrowid

    # Online: canlı domain grubundaki tüm casino domainlerine Affid + kod yaz
    _sync_makrolink_to_online_group(
        conn,
        code=code,
        label=label,
        affiliate_id=affiliate_id,
    )

    conn.commit()
    row = fetchone(conn, "SELECT * FROM makrolink_links WHERE id = ?", (link_id,))
    return _row_to_dict(conn, row)


def deactivate_link(conn, link_id):
    now = iso(utcnow())
    cur = execute(
        conn,
        "UPDATE makrolink_links SET is_active = 0, updated_at = ? WHERE id = ?",
        (now, int(link_id)),
    )
    conn.commit()
    return cur.rowcount > 0


def update_link(
    conn,
    link_id,
    destination_url=None,
    label=None,
    code=None,
    affiliate_id=None,
    ref_code=None,
    target_domain=None,
    category=None,
    short_host=None,
):
    row = fetchone(conn, "SELECT * FROM makrolink_links WHERE id = ?", (int(link_id),))
    if not row:
        raise ValueError("Link bulunamadı.")
    row = dict(row)
    if int(row.get("is_active") or 0) != 1:
        raise ValueError("Pasif link düzenlenemez.")

    if destination_url is not None:
        dest = normalize_destination_url(conn, destination_url)
    else:
        dest = row["destination_url"]
    if not _valid_url(dest):
        raise ValueError("Geçerli hedef URL gerekli.")

    if label is not None:
        lab = (label or "").strip()[:200]
        if not lab:
            raise ValueError("Etiket gerekli.")
    else:
        lab = row.get("label") or ""

    if code is not None:
        new_code = (code or "").strip().lower()
        if not new_code:
            raise ValueError("Özel kod gerekli.")
        if not _valid_code(new_code):
            raise ValueError("Kod geçersiz (harf/rakam/_/- , reserved değil).")
        if new_code != (row.get("code") or "").lower():
            other = fetchone(
                conn,
                """
                SELECT id FROM makrolink_links
                WHERE lower(code) = ? AND id != ? AND COALESCE(is_active, 1) = 1
                """,
                (new_code, int(link_id)),
            )
            if other:
                raise ValueError("Bu kısa kod zaten kullanılıyor.")
    else:
        new_code = row.get("code") or ""

    if affiliate_id is not None:
        aff = (affiliate_id or "").strip()[:64]
    else:
        aff = row.get("affiliate_id") or ""

    ref = ref_code if ref_code is not None else row.get("ref_code")
    ref = (ref or "").strip()[:128]

    if target_domain is not None and str(target_domain).strip() and not str(target_domain).strip().startswith("group:"):
        new_target_domain = _normalize_domain(target_domain)
    else:
        group_raw = get_online_domain_group_raw(conn)
        new_target_domain = (("group:" + group_raw)[:200] if group_raw else (row.get("target_domain") or ""))

    if category is not None:
        new_category = normalize_category(category, allow_empty=True, conn=conn)
    else:
        new_category = row.get("category") or ""

    if short_host is not None:
        new_short_host = resolve_bound_short_host(
            conn, short_host, required=(PANEL_BRAND != "bizzo")
        )
    else:
        new_short_host = _clean_host(row.get("short_host") or "")

    now = iso(utcnow())
    execute(
        conn,
        """
        UPDATE makrolink_links
        SET destination_url = ?, label = ?, code = ?, affiliate_id = ?, ref_code = ?,
            target_domain = ?, category = ?, short_host = ?, updated_at = ?
        WHERE id = ?
        """,
        (dest, lab, new_code, aff, ref, new_target_domain, new_category, new_short_host, now, int(link_id)),
    )
    _sync_makrolink_to_online_group(
        conn,
        code=new_code,
        label=lab,
        affiliate_id=aff,
    )
    conn.commit()
    return _row_to_dict(conn, fetchone(conn, "SELECT * FROM makrolink_links WHERE id = ?", (int(link_id),)))


def _hash_ip(ip):
    ip = (ip or "").strip()
    if not ip:
        return ""
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:32]


def send_ga4_click(cfg, *, link_code, aff_slug, short_host, destination_url, client_id):
    """Measurement Protocol — redirect'i bloklamaz (thread)."""
    mid = (cfg.get("ga4_measurement_id") or "").strip()
    secret = (cfg.get("ga4_api_secret") or "").strip()
    if not mid or not secret:
        return

    payload = {
        "client_id": client_id or secrets.token_hex(8),
        "events": [
            {
                "name": "makrolink_click",
                "params": {
                    "link_code": (link_code or "")[:100],
                    "aff_slug": (aff_slug or "")[:100],
                    "short_host": (short_host or "")[:100],
                    "destination": (destination_url or "")[:300],
                    "engagement_time_msec": 1,
                },
            }
        ],
    }
    url = (
        "https://www.google-analytics.com/mp/collect"
        f"?measurement_id={urllib.parse.quote(mid)}"
        f"&api_secret={urllib.parse.quote(secret)}"
    )
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "MakroLink/1.0"},
        method="POST",
    )

    def _run():
        try:
            with urllib.request.urlopen(req, timeout=4) as resp:
                resp.read()
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def test_ga4(conn):
    """GA4 Measurement Protocol doğrulama (debug endpoint, senkron)."""
    cfg = get_config(conn, include_secrets=True)
    mid = (cfg.get("ga4_measurement_id") or "").strip()
    secret = (cfg.get("ga4_api_secret") or "").strip()
    if not mid:
        return {"ok": False, "error": "GA4 Measurement ID eksik (G-…)."}
    if not secret:
        return {"ok": False, "error": "GA4 API Secret eksik. Ayarlara kaydet."}

    payload = {
        "client_id": f"makrolink-test.{secrets.token_hex(4)}",
        "events": [
            {
                "name": "makrolink_ga4_test",
                "params": {
                    "debug_mode": 1,
                    "engagement_time_msec": 1,
                    "short_host": (cfg.get("public_host") or "")[:100],
                },
            }
        ],
    }
    debug_url = (
        "https://www.google-analytics.com/debug/mp/collect"
        f"?measurement_id={urllib.parse.quote(mid)}"
        f"&api_secret={urllib.parse.quote(secret)}"
    )
    live_url = (
        "https://www.google-analytics.com/mp/collect"
        f"?measurement_id={urllib.parse.quote(mid)}"
        f"&api_secret={urllib.parse.quote(secret)}"
    )
    body = json.dumps(payload).encode("utf-8")
    try:
        req = urllib.request.Request(
            debug_url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "MakroLink/1.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw[:500]}
        messages = parsed.get("validationMessages") or []
        if messages:
            return {
                "ok": False,
                "error": "; ".join(
                    (m.get("description") or m.get("validationCode") or str(m)) for m in messages
                )[:400],
                "debug": parsed,
            }
        # Debug OK → gerçek bir test eventi de gönder (Realtime'da görünsün)
        try:
            live_req = urllib.request.Request(
                live_url,
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": "MakroLink/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(live_req, timeout=6) as live_resp:
                live_resp.read()
        except Exception:
            pass
        return {
            "ok": True,
            "message": "GA4 kabul etti. Realtime’da ‘makrolink_ga4_test’ olayını kontrol et (1–2 dk).",
            "measurement_id": mid,
        }
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return {"ok": False, "error": f"HTTP {exc.code}: {detail or exc.reason}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


def resync_all_tracking(conn):
    """Aktif MakroLink'lerin Affid+kodunu canlı domain grubundaki tüm domainlere yazar."""
    domains = get_online_domains(conn)
    if not domains:
        return {
            "ok": False,
            "error": "Önce Ayarlar’da canlı casino domain grubunu yaz (örn. makrobet804-820).",
            "synced": 0,
            "domains": 0,
        }
    rows = fetchall(
        conn,
        """
        SELECT code, label, affiliate_id
        FROM makrolink_links
        WHERE COALESCE(is_active, 1) = 1
        """,
    )
    synced = 0
    for row in rows:
        r = dict(row)
        _sync_makrolink_to_online_group(
            conn,
            code=r.get("code") or "",
            label=r.get("label") or "",
            affiliate_id=r.get("affiliate_id") or "",
        )
        synced += 1
    # Link kayıtlarında grup işaretini güncelle
    group_raw = get_online_domain_group_raw(conn)
    marker = ("group:" + group_raw)[:200] if group_raw else ""
    if marker:
        execute(
            conn,
            """
            UPDATE makrolink_links
            SET target_domain = ?, updated_at = ?
            WHERE COALESCE(is_active, 1) = 1
            """,
            (marker, iso(utcnow())),
        )
    conn.commit()
    return {"ok": True, "synced": synced, "domains": len(domains)}


def record_click_and_resolve(conn, code, ip="", user_agent="", referer="", short_host=""):
    host = _clean_host(short_host)
    # Kısa domain listesindeki her host aynı kodu açar (makrovip / makroz.ink / makrosms).
    # Host-bind kopyalanacak URL içindir; yönlendirmeyi 404 yapmaz.
    link = get_link_by_code(conn, code, active_only=True, host=None, require_host=False)
    if not link:
        return None
    now = iso(utcnow())
    ip_hash = _hash_ip(ip)
    execute(
        conn,
        """
        INSERT INTO makrolink_clicks
          (link_id, code, clicked_at, ip_hash, user_agent, referer)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            link["id"],
            link["code"],
            now,
            ip_hash,
            (user_agent or "")[:500],
            (referer or "")[:500],
        ),
    )
    execute(
        conn,
        "UPDATE makrolink_links SET click_count = COALESCE(click_count, 0) + 1, updated_at = ? WHERE id = ?",
        (now, link["id"]),
    )
    conn.commit()

    cfg = get_config(conn, include_secrets=True)
    host = _clean_host(short_host) or cfg["public_host"]
    slug = link.get("smartico_link_id") or urlparse(link["destination_url"]).path.strip("/").split("/")[0]
    client_id = ip_hash or secrets.token_hex(8)
    # UUID-ish for GA: insert dashes into hex
    if len(client_id) >= 16:
        cid = f"{client_id[:8]}-{client_id[8:12]}-{client_id[12:16]}-{client_id[16:20] if len(client_id) > 16 else '0000'}-{client_id[20:32] if len(client_id) >= 32 else client_id[:12].ljust(12, '0')}"
    else:
        cid = client_id
    send_ga4_click(
        cfg,
        link_code=link["code"],
        aff_slug=slug,
        short_host=host,
        destination_url=link["destination_url"],
        client_id=cid,
    )
    return link["destination_url"]


_PANEL_HOSTS = frozenset({
    "makroz.ink",
    "www.makroz.ink",
    "takipmkr.onrender.com",
    "localhost",
    "127.0.0.1",
})


def is_panel_host(host):
    """makroz.ink / takipmkr = yönetim paneli. Kısa link domaini değil."""
    host = _clean_host((host or "").split(":")[0])
    if not host:
        return False
    if host in _PANEL_HOSTS:
        return True
    if host.endswith(".onrender.com"):
        return True
    try:
        base = (os.environ.get("PUBLIC_BASE_URL") or "").strip()
        parsed = urlparse(base if "://" in base else "https://" + base)
        ph = _clean_host(parsed.hostname or parsed.netloc or "")
        if ph and host == ph:
            return True
    except Exception:
        pass
    return False


_SHORTLINK_ONLY_HOSTS = frozenset({
    "makrovip.com",
    "makrosms.com",
})


def shortlink_root_destination(conn=None, request_host=None):
    """Uzantısız kısa domain → canlı site. Ayar yoksa marka site_url (makrogir.com)."""
    stored = ""
    if conn is not None:
        try:
            stored = get_setting(conn, "root_redirect_url", "") or ""
        except Exception:
            stored = ""
    dest = _normalize_root_redirect(stored) or default_root_redirect_url()
    dest_host = _clean_host(urlparse(dest).hostname or "")
    req = _clean_host((request_host or "").split(":")[0])
    if dest_host and (dest_host == req or dest_host in _SHORTLINK_ONLY_HOSTS or is_panel_host(dest_host)):
        dest = default_root_redirect_url()
        dest_host = _clean_host(urlparse(dest).hostname or "")
        if dest_host == req or dest_host in _SHORTLINK_ONLY_HOSTS or is_panel_host(dest_host):
            dest = "https://makrogir.com"
    return dest


def is_shortlink_only_host(host, conn=None):
    """makrovip.com / makrosms.com — panel açılmaz; kök canlı site, /kod kısa link."""
    host = _clean_host((host or "").split(":")[0])
    if not host or is_panel_host(host):
        return False
    if host in _SHORTLINK_ONLY_HOSTS:
        return True
    return is_makrolink_host(host, conn)


def is_makrolink_host(host, conn=None):
    host = _clean_host((host or "").split(":")[0])
    if not host:
        return False
    if conn is None:
        return host == DEFAULT_PUBLIC_HOST
    cfg = get_config(conn)
    return host in cfg["short_hosts"] or host == cfg["public_host"]
