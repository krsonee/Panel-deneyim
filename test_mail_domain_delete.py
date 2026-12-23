"""Domain silme — offline (geçici SQLite, Alibaba API mock). Gerçek ağ/DB'ye dokunmaz."""

import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

os.environ.pop("DATABASE_URL", None)
os.environ.setdefault("MAILING_WORKER_EXTERNAL", "1")

import database  # noqa: E402

_TMP = tempfile.mkdtemp()
database.DB_PATH = Path(_TMP) / "test.db"

import mailing_app  # noqa: E402
from database import execute, fetchall, fetchone, get_db, get_mail_setting, iso, upsert_mail_setting, utcnow  # noqa: E402


class FakeAlibaba:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, ak_id, ak_secret, region, action, params, timeout=20):
        from mail_alibaba_report import AlibabaReportError

        self.calls.append((region, action, dict(params)))
        if action == self.fail_on:
            raise AlibabaReportError("HTTP 403 [Forbidden.RAM]: no permission")
        if action == "QueryDomainByParam":
            return {"data": {"domain": [{"DomainId": 77, "DomainName": params["KeyWord"]}]}}
        if action == "QueryMailAddressByParam":
            kw = params["KeyWord"]
            return {"data": {"mailAddress": [
                {"MailAddressId": 501, "AccountName": f"info@{kw}"},
                {"MailAddressId": 502, "AccountName": f"info@x{kw}"},
            ]}}
        if action == "DescDomain":
            return {"DkimRR": "aliyun-ap-southeast-1._domainkey", "DkimPublicKey": "MIGf", "DnsTxt": "tok123"}
        return {"RequestId": "r"}


class DomainDeleteTest(unittest.TestCase):
    def setUp(self):
        self.client = mailing_app.app.test_client()
        with self.client.session_transaction() as s:
            s["mail_logged_in"] = True
            s["mail_is_superadmin"] = True
            s["mail_username"] = "tester"
        now = iso(utcnow())
        with closing(get_db()) as conn:
            for t in ("mail_sends", "mail_campaigns", "mail_domain_allocations", "mail_ivr_rules", "mail_domains"):
                execute(conn, f"DELETE FROM {t}")
            execute(conn, "DELETE FROM mail_audit_log")
            self.d1 = self._add_domain(conn, "silinecek.com", now)
            self.d2 = self._add_domain(conn, "kalacak.com", now)
            tenant = fetchone(conn, "SELECT id FROM mail_tenants ORDER BY id LIMIT 1")
            self.tid = int(tenant["id"])
            execute(conn, "INSERT INTO mail_domain_allocations (domain_id, tenant_id, exclusive, created_at) VALUES (?, ?, 0, ?)",
                    (self.d1, self.tid, now))
            execute(conn, "INSERT INTO mail_campaigns (name, domain_id, status, created_at, updated_at) VALUES ('eski', ?, 'done', ?, ?)",
                    (self.d1, now, now))
            execute(conn, "INSERT INTO mail_sends (domain_id, to_email, status, created_at) VALUES (?, 'a@b.com', 'sent', ?)",
                    (self.d1, now))
            execute(conn, "INSERT INTO mail_ivr_rules (name, domain_id, created_at) VALUES ('ivr', ?, ?)", (self.d1, now))
            upsert_mail_setting(conn, "default_domain_id", str(self.d1))
            upsert_mail_setting(conn, "warmup_program_v1", json.dumps({
                "version": 2,
                "tracks": {"legacy": {"domain_ids": [self.d1, self.d2]}, "new": {"domain_ids": [self.d1]}},
            }))
            upsert_mail_setting(conn, "alibaba_report_ak_id", "id")
            upsert_mail_setting(conn, "alibaba_report_ak_secret", "s")
            conn.commit()

    def _add_domain(self, conn, name, now):
        from database import insert_returning_id

        return insert_returning_id(conn, "INSERT INTO mail_domains (domain, created_at) VALUES (?, ?)", (name, now))

    def test_requires_superadmin(self):
        with self.client.session_transaction() as s:
            s["mail_is_superadmin"] = False
        r = self.client.delete(f"/api/platform/domains/{self.d1}", json={"confirm": "silinecek.com"})
        self.assertEqual(r.status_code, 403)

    def test_requires_typed_name(self):
        r = self.client.delete(f"/api/platform/domains/{self.d1}", json={"confirm": "yanlis.com"})
        self.assertEqual(r.status_code, 400)

    def test_preview(self):
        fake = FakeAlibaba()
        with mock.patch("mail_alibaba_report._call_api", fake):
            r = self.client.post("/api/platform/domains/delete-preview", json={"ids": [self.d1], "alibaba_lookup": True})
        self.assertEqual(r.status_code, 200)
        p = r.get_json()["plans"][0]
        self.assertTrue(p["can_delete"])
        self.assertEqual(len(p["allocations"]), 1)
        self.assertEqual(sorted(p["warmup_cohorts"]), ["legacy", "new"])
        self.assertTrue(p["is_default_domain"])
        self.assertEqual(p["alibaba"]["addresses"], [{"id": 501, "account": "info@silinecek.com"}])
        dkim = [x for x in p["dns_records"] if x["purpose"] == "dkim"][0]
        self.assertEqual(dkim["host"], "aliyun-ap-southeast-1._domainkey.silinecek.com")
        self.assertFalse(any(a in ("DeleteDomain", "DeleteMailAddress") for _, a, _ in fake.calls))

    def test_delete_keeps_history(self):
        r = self.client.delete(f"/api/platform/domains/{self.d1}", json={"confirm": "Silinecek.com"})
        self.assertEqual(r.status_code, 200, r.get_json())
        with closing(get_db()) as conn:
            self.assertIsNone(fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (self.d1,)))
            self.assertIsNotNone(fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (self.d2,)))
            self.assertEqual(fetchall(conn, "SELECT * FROM mail_domain_allocations WHERE domain_id = ?", (self.d1,)), [])
            send = fetchone(conn, "SELECT domain_id, domain_name FROM mail_sends")
            self.assertIsNone(send["domain_id"])
            self.assertEqual(send["domain_name"], "silinecek.com")
            camp = fetchone(conn, "SELECT domain_id, domain_name FROM mail_campaigns")
            self.assertEqual(camp["domain_name"], "silinecek.com")
            self.assertIsNone(fetchone(conn, "SELECT domain_id FROM mail_ivr_rules")["domain_id"])
            self.assertEqual(get_mail_setting(conn, "default_domain_id"), "")
            st = json.loads(get_mail_setting(conn, "warmup_program_v1"))
            self.assertEqual(st["tracks"]["legacy"]["domain_ids"], [self.d2])
            self.assertEqual(st["tracks"]["new"]["domain_ids"], [])
            arch = fetchone(conn, "SELECT * FROM mail_domains_deleted WHERE domain_id = ?", (self.d1,))
            self.assertEqual(arch["domain"], "silinecek.com")
            self.assertNotIn("smtp_password", json.loads(arch["snapshot"]))
            audit = fetchone(conn, "SELECT * FROM mail_audit_log WHERE action = 'domain_delete'")
            self.assertIn("domain=silinecek.com", audit["detail"])
            self.assertEqual(audit["actor"], "tester")

    def test_refuses_active_campaign(self):
        now = iso(utcnow())
        with closing(get_db()) as conn:
            execute(conn, "INSERT INTO mail_campaigns (name, domain_id, status, created_at, updated_at) VALUES ('canli', ?, 'sending', ?, ?)",
                    (self.d1, now, now))
            conn.commit()
        r = self.client.delete(f"/api/platform/domains/{self.d1}", json={"confirm": "silinecek.com"})
        self.assertEqual(r.status_code, 409)
        with closing(get_db()) as conn:
            self.assertIsNotNone(fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (self.d1,)))
            self.assertIsNotNone(fetchone(conn, "SELECT id FROM mail_audit_log WHERE action = 'domain_delete_blocked'"))

    def test_alibaba_cascade(self):
        fake = FakeAlibaba()
        with mock.patch("mail_alibaba_report._call_api", fake):
            r = self.client.delete(f"/api/platform/domains/{self.d1}", json={"confirm": "silinecek.com", "alibaba": True})
        self.assertEqual(r.status_code, 200, r.get_json())
        actions = [(a, p) for _, a, p in fake.calls if a.startswith("Delete")]
        self.assertEqual(actions, [("DeleteMailAddress", {"MailAddressId": 501}), ("DeleteDomain", {"DomainId": 77})])
        self.assertTrue(all(reg == "ap-southeast-1" for reg, _, _ in fake.calls))

    def test_alibaba_failure_keeps_db_row(self):
        fake = FakeAlibaba(fail_on="DeleteDomain")
        with mock.patch("mail_alibaba_report._call_api", fake):
            r = self.client.delete(f"/api/platform/domains/{self.d1}", json={"confirm": "silinecek.com", "alibaba": True})
        self.assertEqual(r.status_code, 502)
        self.assertIn("dm:DeleteDomain", r.get_json()["error"])
        with closing(get_db()) as conn:
            self.assertIsNotNone(fetchone(conn, "SELECT id FROM mail_domains WHERE id = ?", (self.d1,)))

    def test_bulk(self):
        r = self.client.post("/api/platform/domains/bulk-delete",
                             json={"ids": [self.d1, self.d2], "confirm_domains": ["silinecek.com"]})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/platform/domains/bulk-delete",
                             json={"ids": [self.d1, self.d2], "confirm_domains": ["kalacak.com", "silinecek.com"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["deleted"], 2)
        with closing(get_db()) as conn:
            self.assertEqual(fetchall(conn, "SELECT id FROM mail_domains"), [])
            n = len(fetchall(conn, "SELECT id FROM mail_audit_log WHERE action = 'domain_delete'"))
            self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()
