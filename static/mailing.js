(function () {
  "use strict";

  var mailActiveTab = "dashboard";
  var mailPerms = [];
  var mailTemplates = [];
  var mailDomains = [];
  var mailTags = [];
  var mailTagCounts = [];
  var mailCampPollTimer = null;
  var mailLoaded = false;
  var mailTplMode = "simple";
  var mailImportQueue = [];
  var mailImportBusy = false;
  var mailImportCurrentJobId = null;
  var MAIL_IMPORT_SESSION_KEY = "makro_mail_import_v1";
  var MAIL_IMPORT_DISMISSED_KEY = "makro_mail_import_dismissed_v1";
  var MAIL_TAB_STORAGE_KEY = "makro_mail_tab";
  var mailImportPollTimer = null;
  var mailScrubPollTimer = null;
  var mailScrubJobId = null;
  var mailImportRefreshTimer = null;
  var mailImportHandledJobs = {};
  var mailImportActiveXhr = null;
  var mailEngagementChart = null;
  var mailContactsHubTab = "crm";
  var MAIL_AUTO_SPLIT_BYTES = 20 * 1024 * 1024;
  var MAIL_CHUNK_TARGET_BYTES = 10 * 1024 * 1024;
  var MAIL_UPLOAD_STALL_MS = 120 * 1000;
  var MAIL_EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/i;

  function mailExtractEmail(raw) {
    var s = String(raw == null ? "" : raw)
      .replace(/^\uFEFF/, "")
      .replace(/[\u200B-\u200D\uFEFF]/g, "")
      .trim();
    if (!s) return "";
    s = s.replace(/^mailto:\s*/i, "");
    var angle = s.match(/<\s*([^<>\s]+@[^<>\s]+)\s*>/);
    if (angle) s = angle[1];
    s = s.replace(/^["'\[]+|["'\]]+$/g, "").trim();
    // Satırda isim + e-posta / tab / CSV hücresi varsa @ içeren parçayı al
    if (/\s/.test(s) || s.indexOf(",") >= 0 || s.indexOf(";") >= 0 || s.indexOf("\t") >= 0) {
      var m = s.match(/[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}/i);
      if (m) s = m[0];
    }
    s = s.toLowerCase().replace(/[<>]/g, "").replace(/[.,;:]+$/g, "").trim();
    return s;
  }

  function mailAnalyzeEmails(text) {
    var raw = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
    var valid = [];
    var invalid = [];
    var seen = {};
    function consider(piece) {
      var original = String(piece || "").trim();
      if (!original) return;
      var e = mailExtractEmail(original);
      if (e && MAIL_EMAIL_RE.test(e)) {
        if (!seen[e]) { seen[e] = 1; valid.push(e); }
        return;
      }
      // Sadece e-posta gibi görünenleri "hatalı" say (saf isim satırlarını şişirme)
      if (original.indexOf("@") >= 0) {
        invalid.push(original.length > 48 ? original.slice(0, 45) + "…" : original);
      }
    }
    var lines = raw.split("\n");
    if (lines.length > 1) {
      lines.forEach(function (line) {
        line = line.trim();
        if (!line) return;
        if (line.indexOf("@") >= 0) {
          consider(line);
        } else {
          // e-postasız satır — sessizce atla (başlık / isim kolonu)
        }
      });
    } else {
      // Tek satır / boşluksuz liste
      raw.split(/[\s,;]+/).filter(Boolean).forEach(consider);
    }
    // Hiç satır yoksa ama virgüllü tek blok varsa yukarıdaki else yeter;
    // çok satırda hiç @ yoksa tüm metinde global ara
    if (!valid.length && !invalid.length && raw.indexOf("@") >= 0) {
      var global = raw.match(/[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}/gi) || [];
      global.forEach(consider);
    }
    return { valid: valid, invalid: invalid, tokens: valid.concat(invalid) };
  }

  function mmIcon(name) {
    var p = {
      edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
      trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/>',
      retry: '<path d="M1 4v6h6"/><path d="M3.5 15a9 9 0 1 0 .7-8.1L1 10"/>',
      send: '<path d="M22 2 11 13"/><path d="M22 2l-7 20-4-9-9-4 20-7z"/>',
      pause: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>',
      play: '<path d="M8 5v14l11-7z"/>',
      copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
      warm: '<path d="M12 2v6"/><path d="M12 18v4"/><path d="m4.9 4.9 4.2 4.2"/><path d="m14.9 14.9 4.2 4.2"/><path d="M2 12h6"/><path d="M16 12h6"/>',
      alloc: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 11h-6"/><path d="M19 8v6"/>',
      eye: '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8S1 12 1 12z"/><circle cx="12" cy="12" r="3"/>',
      shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>'
    };
    return '<svg class="mm-ico" viewBox="0 0 24 24" aria-hidden="true">' + (p[name] || "") + "</svg>";
  }

  function mmIconBtn(cls, title, icon, extra) {
    return '<button type="button" class="btn btn-icon mm-tip-btn ' + cls + '" data-tip="' + esc(title) +
      '" title="' + esc(title) + '" aria-label="' + esc(title) + '" ' + (extra || "") + ">" +
      mmIcon(icon) + "</button>";
  }

  function mmStatusBadge(status) {
    var s = String(status || "").toLowerCase();
    var label = status || "—";
    var cls = "mm-badge-muted";
    if (s === "simulated" || s === "simüle") {
      cls = "mm-badge-warn";
      label = "Simüle (SMTP yok)";
    } else if (s === "başarısız") {
      cls = "mm-badge-danger";
      label = "Başarısız";
    } else if (s === "gönderildi") {
      cls = "mm-badge-ok";
      label = "Gönderildi";
    } else if (s === "kuyrukta" || s === "atlandı" || s === "gidiyor") {
      cls = "mm-badge-warn";
    } else if (s === "active" || s === "warm" || s === "done" || s === "sent" || s === "ok" || s === "valid" || s === "tamam") {
      cls = "mm-badge-ok";
    } else if (s === "cold") cls = "mm-badge-info";
    else if (s === "pending" || s === "queued" || s === "scheduled" || s === "draft" || s === "warming" || s === "sending" || s === "skipped") cls = "mm-badge-warn";
    else if (s === "error" || s === "failed" || s === "burned" || s === "suspended" || s === "invalid" || s === "unconfigured" || s === "cancelled") cls = "mm-badge-danger";
    else if (s === "paused") cls = "mm-badge-muted";
    else if (s.indexOf("durduruldu") === 0) cls = "mm-badge-warn";
    return '<span class="mm-badge ' + cls + '">' + esc(label) + "</span>";
  }

  function mailShowDeliveryAlert(health, providerMode) {
    var box = document.getElementById("mail-delivery-alert");
    var text = document.getElementById("mail-delivery-alert-text");
    if (!box || !text) return;
    var h = health || {};
    var mode = (providerMode || h.provider_mode || "").toLowerCase();
    var show = false;
    var msg = "";
    if (mode !== "smtp" || h.verdict === "stub_mode") {
      show = true;
      msg = "⚠️ STUB MOD — mailler kutuya gitmiyor, panel sadece simüle ediyor. Ayarlar → SMTP / DirectMail.";
    } else if (h.verdict === "simulated_only" || h.verdict === "all_failed" || h.verdict === "no_recent_sends") {
      show = true;
      msg = "⚠️ " + (h.message || "Son günlerde gerçek SMTP gönderimi yok.");
    } else if (h.message && !h.ok) {
      show = true;
      msg = "⚠️ " + h.message;
    }
    box.hidden = !show;
    if (show) text.textContent = msg;
    mailRenderSuccessRate(h.success_rate);
  }

  function mailFmtSuccessRate(sr) {
    if (!sr || sr.rate == null) return "—";
    return sr.rate.toFixed(1).replace(".", ",") + "%";
  }

  function mailRenderSuccessRate(sr) {
    sr = sr || {};
    var d24 = sr.last_24h || {};
    var d7 = sr.last_7d || {};
    var el24 = document.getElementById("mail-success-rate-24h");
    var el7 = document.getElementById("mail-success-rate-7d");
    var note = document.getElementById("mail-success-rate-note");
    if (el24) {
      el24.textContent = mailFmtSuccessRate(d24);
      el24.className = "";
      if (d24.tier === "danger") el24.style.color = "var(--red, #ef4444)";
      else if (d24.tier === "warn") el24.style.color = "var(--amber, #f59e0b)";
      else if (d24.tier === "good") el24.style.color = "var(--green, #22c55e)";
      else el24.style.color = "";
    }
    if (el7) {
      el7.textContent = mailFmtSuccessRate(d7);
      if (d7.tier === "danger") el7.style.color = "var(--red, #ef4444)";
      else if (d7.tier === "warn") el7.style.color = "var(--amber, #f59e0b)";
      else if (d7.tier === "good") el7.style.color = "var(--green, #22c55e)";
      else el7.style.color = "";
    }
    if (note) {
      if (d7.total) {
        var msg = "Son 7 gün: " + fmtNum(d7.accepted) + " kabul / " + fmtNum(d7.rejected) + " fail+bounce (n=" + fmtNum(d7.total) + "). ";
        if (d7.tier === "danger") msg += "⚠️ %80 sürdürme eşiğinin altında — Alibaba limiti kısabilir. Liste temizliği (scrub) yap.";
        else if (d7.tier === "warn") msg += "%90 limit-artış eşiğinin altında ama %80 üstünde — artış istemeden önce scrub + doğrulanmış liste kullan.";
        else msg += "Alibaba'nın limit artırma eşiğinin (%90) üzerinde — iyi durumda.";
        // Askıda/doğrulanamamış (queued) gönderim sayısı — büyükse oran henüz
        // güvenilir değil demektir (bkz 21.08: silinen kampanya enkazı 24s
        // boyunca bu orana hiç girmemişti). Şeffaflık için ayrıca gösterilir.
        if (d7.pending_unresolved > 200) {
          msg += " ⏳ " + fmtNum(d7.pending_unresolved) + " gönderim hâlâ 'queued' — bu oran henüz bunları içermiyor, sistem bunları otomatik çözümleyecek.";
        }
        var ali7 = sr.alibaba_confirmed_7d || {};
        if (ali7.rate != null && ali7.coverage >= 20) {
          msg += " Alibaba gerçek teslimat (son 7 gün): %" +
            String(ali7.rate).replace(".", ",") +
            " (" + fmtNum(ali7.delivered) + "/" + fmtNum(ali7.total) +
            ", kapsama %" + String(ali7.coverage).replace(".", ",") + ").";
        }
        note.textContent = msg;
      } else {
        note.textContent = "Son 7 günde ölçülebilir gönderim yok.";
      }
    }
  }

  function mmMsgIdCell(id) {
    var raw = String(id || "").trim();
    if (!raw) return '<span class="muted">—</span>';
    return '<span class="mm-msgid"><code title="' + esc(raw) + '">' + esc(raw) + "</code>" +
      mmIconBtn("mm-copy-msgid btn-secondary", "Kopyala", "copy", 'data-copy="' + esc(raw) + '"') +
      "</span>";
  }

  var MAIL_IMPORT_BADGE = {
    uploading: { bg: "rgba(59,130,246,0.18)", color: "#93c5fd", border: "rgba(59,130,246,0.35)", label: "Yükleniyor" },
    processing: { bg: "rgba(34,197,94,0.15)", color: "#86efac", border: "rgba(34,197,94,0.35)", label: "İşleniyor" },
    pending: { bg: "rgba(245,158,11,0.15)", color: "#fcd34d", border: "rgba(245,158,11,0.35)", label: "Başlıyor" },
    done: { bg: "rgba(34,197,94,0.15)", color: "#86efac", border: "rgba(34,197,94,0.35)", label: "Tamamlandı" },
    error: { bg: "rgba(239,68,68,0.15)", color: "#fca5a5", border: "rgba(239,68,68,0.38)", label: "Hata" },
    cancelled: { bg: "rgba(148,163,184,0.12)", color: "#cbd5e1", border: "rgba(148,163,184,0.3)", label: "İptal" },
    idle: { bg: "rgba(148,163,184,0.12)", color: "#cbd5e1", border: "rgba(148,163,184,0.3)", label: "Hazır" }
  };

  var MAIL_TAB_PERMS = {
    dashboard: "mailing.dashboard",
    relations: ["mailing.relations", "mailing.crm"],
    smartico: "mailing.crm",
    crm: "mailing.crm",
    templates: "mailing.templates",
    campaigns: "mailing.campaigns",
    ivr: "mailing.ivr",
    tx: "mailing.settings",
    reports: "mailing.reports",
    settings: "mailing.settings"
  };

  function mailHas(key) {
    if (!mailPerms || !mailPerms.length) return true;
    if (mailPerms.indexOf("*") >= 0) return true;
    if (Array.isArray(key)) {
      for (var i = 0; i < key.length; i++) {
        if (mailPerms.indexOf(key[i]) >= 0) return true;
      }
      return false;
    }
    return mailPerms.indexOf(key) >= 0;
  }

  function mailFirstAllowedTab() {
    var order = ["dashboard", "relations", "smartico", "crm", "templates", "campaigns", "tx", "ivr", "reports", "settings"];
    for (var i = 0; i < order.length; i++) {
      if (mailHas(MAIL_TAB_PERMS[order[i]])) return order[i];
    }
    return "dashboard";
  }

  function mailApi(path, opts) {
    opts = opts || {};
    var timeoutMs = opts.timeoutMs || 45000;
    var retries = opts.retries != null ? opts.retries : 1;
    var attempt = 0;

    function once() {
      attempt += 1;
      var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      var timer = controller ? setTimeout(function () { controller.abort(); }, timeoutMs) : null;
      var fetchOpts = Object.assign({ headers: {} }, opts);
      delete fetchOpts.timeoutMs;
      delete fetchOpts.retries;
      fetchOpts.headers = Object.assign({}, fetchOpts.headers || {});
      if (window.MAIL_STANDALONE && window.MAIL_TENANT_ID) {
        fetchOpts.headers["X-Tenant-Id"] = String(window.MAIL_TENANT_ID);
      }
      if (fetchOpts.body && typeof fetchOpts.body === "object" && !(fetchOpts.body instanceof FormData)) {
        fetchOpts.headers["Content-Type"] = "application/json";
        fetchOpts.body = JSON.stringify(fetchOpts.body);
      }
      if (controller) fetchOpts.signal = controller.signal;
      fetchOpts.credentials = fetchOpts.credentials || "same-origin";
      return fetch(path, fetchOpts).then(function (r) {
        if (timer) clearTimeout(timer);
        if (r.status === 401) {
          location.href = window.MAIL_STANDALONE ? "/login" : "/admin/login";
          return { ok: false, status: 401, data: { error: "Oturum düştü — tekrar giriş yap" } };
        }
        return r.text().then(function (text) {
          var data = {};
          if (text) {
            try {
              data = JSON.parse(text);
            } catch (parseErr) {
              var snippet = String(text).replace(/\s+/g, " ").slice(0, 140);
              data = {
                error: "Sunucu JSON dönmedi (HTTP " + r.status + ")" +
                  (snippet ? (": " + snippet) : "")
              };
              return { ok: false, status: r.status, data: data };
            }
          }
          return { ok: r.ok, status: r.status, data: data || {} };
        });
      }).catch(function (err) {
        if (timer) clearTimeout(timer);
        var isAbort = err && err.name === "AbortError";
        var msg = isAbort
          ? "İstek zaman aşımı — tekrar dene"
          : ("İstek başarısız: " + ((err && err.message) || "ağ hatası"));
        if (attempt <= retries && (isAbort || !err || err.name === "TypeError")) {
          return new Promise(function (resolve) {
            setTimeout(function () { resolve(once()); }, 400 * attempt);
          });
        }
        return { ok: false, status: 0, data: { error: msg } };
      });
    }
    return once();
  }

  var _mailEnsureTenantPromise = null;
  function mailEnsureTenant() {
    if (!window.MAIL_STANDALONE || !window.MAIL_IS_SUPERADMIN) {
      return Promise.resolve(window.MAIL_TENANT_ID || null);
    }
    if (window.MAIL_TENANT_ID) return Promise.resolve(window.MAIL_TENANT_ID);
    if (_mailEnsureTenantPromise) return _mailEnsureTenantPromise;
    _mailEnsureTenantPromise = fetch("/api/platform/tenants", { credentials: "same-origin" })
      .then(function (r) { return r.json().catch(function () { return {}; }); })
      .then(function (data) {
        var rows = (data && data.tenants) || [];
        var makro = rows.find(function (t) { return t.slug === "makro"; }) || rows[0];
        if (!makro) return null;
        return fetch("/api/mail-auth/select-tenant", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ tenant_id: Number(makro.id) })
        }).then(function (r) {
          if (!r.ok) return null;
          window.MAIL_TENANT_ID = Number(makro.id);
          var sel = document.getElementById("mm-tenant-select");
          if (sel) sel.value = String(makro.id);
          var hint = document.getElementById("mm-tenant-hint");
          if (hint) hint.textContent = "Tenant #" + makro.id + " (" + makro.slug + ") seçildi";
          return window.MAIL_TENANT_ID;
        });
      })
      .catch(function () { return null; })
      .then(function (tid) {
        if (!window.MAIL_TENANT_ID) _mailEnsureTenantPromise = null;
        return tid;
      });
    return _mailEnsureTenantPromise;
  }

  var _mailToastTimer = null;
  function mailToast(msg) {
    var el = document.getElementById("toast");
    if (!el) { alert(msg); return; }
    // Önceki toast'ın zamanlayıcısı hâlâ beklemedeyse bu yeni mesajı erken
    // gizleyebiliyordu (iki toast 2.8s içinde art arda gelirse) — her
    // çağrıda önceki timer temizlenir.
    if (_mailToastTimer) clearTimeout(_mailToastTimer);
    el.textContent = msg;
    el.classList.add("show");
    _mailToastTimer = setTimeout(function () { el.classList.remove("show"); }, 2800);
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtTime(iso) {
    if (!iso) return "—";
    try {
      var d = new Date(iso);
      if (isNaN(d.getTime())) return iso;
      return d.toLocaleString("tr-TR", { dateStyle: "short", timeStyle: "short" });
    } catch (e) {
      return iso;
    }
  }

  /** datetime-local (tarayıcı yerel saati) → UTC ISO Z — sunucu TR varsaymasın */
  function mailScheduleLocalToUtcIso(localVal) {
    if (!localVal) return "";
    var v = String(localVal).trim();
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(v)) v += ":00";
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?/.exec(v);
    if (!m) return v;
    var d = new Date(
      Number(m[1]),
      Number(m[2]) - 1,
      Number(m[3]),
      Number(m[4]),
      Number(m[5]),
      Number(m[6] || 0)
    );
    if (isNaN(d.getTime())) return v;
    return d.toISOString();
  }

  function fmtNum(n) {
    n = Number(n) || 0;
    try { return n.toLocaleString("tr-TR"); } catch (e) { return String(n); }
  }

  function fmtBytes(n) {
    n = Number(n) || 0;
    var units = ["B", "KB", "MB", "GB"];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(1)) + " " + units[i];
  }

  function mailUploadWithProgress(url, formData, onProgress, opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      var xhr = new XMLHttpRequest();
      mailImportActiveXhr = xhr;
      var lastAt = Date.now();
      var lastLoaded = 0;
      var stallIv = setInterval(function () {
        if (Date.now() - lastAt > (opts.stallMs || MAIL_UPLOAD_STALL_MS)) {
          clearInterval(stallIv);
          mailImportActiveXhr = null;
          try { xhr.abort(); } catch (e) { /* ignore */ }
          resolve({
            ok: false,
            status: 0,
            data: {
              error: "Yükleme durdu (bağlantı kesildi veya sunucu yanıt vermiyor). Dosya otomatik parçalara bölünerek tekrar denenecek.",
              stalled: true
            }
          });
        }
      }, 4000);
      function done(res) {
        clearInterval(stallIv);
        mailImportActiveXhr = null;
        resolve(res);
      }
      xhr.open("POST", url, true);
      xhr.timeout = 6 * 60 * 60 * 1000;
      if (xhr.upload) {
        xhr.upload.addEventListener("progress", function (e) {
          if (e.loaded > lastLoaded) {
            lastLoaded = e.loaded;
            lastAt = Date.now();
          }
          if (onProgress) onProgress(e.loaded, e.lengthComputable ? e.total : 0);
        });
      }
      xhr.onload = function () {
        if (xhr.status === 401) { location.href = "/admin/login"; done(null); return; }
        var data = null;
        try { data = JSON.parse(xhr.responseText); } catch (e) { data = null; }
        done({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, data: data });
      };
      xhr.onerror = function () {
        done({ ok: false, status: 0, data: { error: "Ağ hatası - yükleme kesildi." } });
      };
      xhr.ontimeout = function () {
        done({ ok: false, status: 0, data: { error: "Yükleme zaman aşımına uğradı." } });
      };
      xhr.send(formData);
    });
  }

  var MAIL_BULK_MAX_BYTES = 5 * 1024 * 1024 * 1024;

  function mailValidateImportFile(file) {
    var lowerName = file.name.toLowerCase();
    if (!/\.(csv|xlsx|xlsm)$/.test(lowerName)) return "sadece .csv veya .xlsx yükleyebilirsin";
    if (file.size > MAIL_BULK_MAX_BYTES) return "5GB üstü, bölüp tekrar dene";
    if (/\.(xlsx|xlsm)$/.test(lowerName) && file.size > MAIL_AUTO_SPLIT_BYTES) {
      return "Excel " + fmtBytes(file.size) + " çok büyük — Render timeout yapar. "
        + "Tekrarsız Mail 20m-merged.csv dosyasını kullan (parçalı yüklenir).";
    }
    return null;
  }

  // Yapıştırılan ham e-posta metnini (10 milyona kadar) DOM'a hiç yazdırmadan
  // CSV'ye çevirip mevcut çoklu dosya kuyruğuna sahte bir File olarak ekler.
  function mailQueueTextAsFile(rawText, tag, labelPrefix) {
    // Ham metin veya önceden ayıklanmış e-posta listesi (newline)
    var info = mailAnalyzeEmails(rawText);
    var tokens = info.valid;
    if (!tokens.length) return { count: 0, error: null, invalid: info.invalid.length };
    var csv = "email\n" + tokens.join("\n");
    var blob = new Blob([csv], { type: "text/csv" });
    var fname = (labelPrefix || "yapistirilan-liste") + "-" + Date.now() + ".csv";
    var file = null;
    try {
      if (typeof File !== "undefined") {
        file = new File([blob], fname, { type: "text/csv" });
      }
    } catch (e1) { file = null; }
    if (!file) {
      try {
        blob.name = fname;
        file = blob;
      } catch (e2) {
        return { count: tokens.length, error: "Tarayıcı dosya oluşturamadı — Kuyruğa ekle ile dene", invalid: info.invalid.length };
      }
    }
    var err = mailValidateImportFile(file);
    if (err) return { count: tokens.length, error: err, invalid: info.invalid.length };
    mailEnqueueImport(file, tag);
    return { count: tokens.length, error: null, invalid: info.invalid.length };
  }

  function mailPasteEmailsDirect(emails, tag) {
    return mailApi("/api/mailing/contacts/import/emails", {
      method: "POST",
      body: { emails: emails, tag: tag || "" },
      timeoutMs: 120000
    });
  }

  function mailReadDismissedImportJobs() {
    try {
      var raw = localStorage.getItem(MAIL_IMPORT_DISMISSED_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr : [];
    } catch (e) { return []; }
  }

  function mailDismissImportJob(jobId) {
    if (!jobId) return;
    var ids = mailReadDismissedImportJobs();
    if (ids.indexOf(jobId) < 0) ids.push(jobId);
    while (ids.length > 40) ids.shift();
    try { localStorage.setItem(MAIL_IMPORT_DISMISSED_KEY, JSON.stringify(ids)); } catch (e) { /* ignore */ }
  }

  function mailIsImportJobDismissed(jobId) {
    return mailReadDismissedImportJobs().indexOf(jobId) >= 0;
  }

  function mailMarkImportJobHandled(jobId) {
    if (jobId) mailImportHandledJobs[jobId] = true;
  }

  function mailWasImportJobHandled(jobId) {
    return !!(jobId && mailImportHandledJobs[jobId]);
  }

  function mailReadImportSession() {
    try {
      var raw = sessionStorage.getItem(MAIL_IMPORT_SESSION_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) { return null; }
  }

  function mailSaveImportSession(patch) {
    var cur = mailReadImportSession() || {};
    try {
      sessionStorage.setItem(MAIL_IMPORT_SESSION_KEY, JSON.stringify(Object.assign(cur, patch, { ts: Date.now() })));
    } catch (e) { /* quota */ }
  }

  function mailClearImportSession() {
    try { sessionStorage.removeItem(MAIL_IMPORT_SESSION_KEY); } catch (e) { /* ignore */ }
  }

  function mailFormatUploadError(res) {
    if (!res) return "Sunucuya bağlanılamadı. İnternet bağlantını veya oturum süreni kontrol et.";
    if (res.status === 401) return "Oturum süresi doldu — sayfayı yenileyip tekrar giriş yap.";
    if (res.status === 413) return "Dosya sunucu limitini aştı. Daha küçük parçalara böl.";
    if (res.status === 502 || res.status === 504) {
      return "Sunucu zaman aşımı (yük çok uzun sürdü veya bağlantı kesildi). Dosyayı parçalara bölüp tekrar dene.";
    }
    if (res.status >= 500) return "Sunucu hatası (HTTP " + res.status + "). Biraz sonra tekrar dene.";
    return (res.data && res.data.error) || ("İstek başarısız (HTTP " + res.status + ")");
  }

  function mailSetImportBadge(phase) {
    var badge = document.getElementById("mail-import-status-badge");
    var style = MAIL_IMPORT_BADGE[phase] || MAIL_IMPORT_BADGE.idle;
    if (!badge) return;
    badge.textContent = style.label;
    badge.style.background = style.bg;
    badge.style.color = style.color;
    badge.style.border = "1px solid " + style.border;
  }

  function mailShowImportDashboard(show) {
    var dash = document.getElementById("mail-import-dashboard");
    if (dash) dash.hidden = !show;
  }

  function mailSetImportDashboard(opts) {
    opts = opts || {};
    var phase = opts.phase || "idle";
    var title = opts.title || "Yükleme durumu";
    var sub = opts.sub || "";
    var showProgress = !!opts.showProgress;
    var showError = !!opts.showError;
    var errorText = opts.errorText || "";
    var showDismiss = !!opts.showDismiss;
    mailShowImportDashboard(phase !== "idle" || showError);
    mailSetImportBadge(phase);
    setText("mail-import-status-title", title);
    setText("mail-import-status-sub", sub || "—");
    var errBox = document.getElementById("mail-import-error-box");
    var errText = document.getElementById("mail-import-error-text");
    if (errBox) errBox.hidden = !showError;
    if (errText && showError) errText.textContent = errorText;
    var dismissBtn = document.getElementById("mail-import-dismiss");
    if (dismissBtn) dismissBtn.hidden = !showDismiss;
    var progBox = document.getElementById("mail-bulk-progress");
    if (progBox) progBox.hidden = !showProgress;
  }

  function mailStatusLabelTr(status) {
    var map = {
      pending: "Bekliyor",
      running: "İşleniyor",
      done: "Tamam",
      error: "Hata",
      cancelled: "İptal",
      cancelling: "İptal ediliyor"
    };
    return map[status] || status || "—";
  }

  function mailRenderImportHistory(jobs) {
    var box = document.getElementById("mail-import-history");
    var list = document.getElementById("mail-import-history-list");
    if (!box || !list) return false;
    var rows = (jobs || []).slice(0, 8);
    if (!rows.length) { box.hidden = true; return false; }
    box.hidden = false;
    list.innerHTML = rows.map(function (j) {
      var isActive = j.status === "pending" || j.status === "running" || j.status === "cancelling";
      var statusColor = j.status === "error" ? "#fca5a5"
        : j.status === "done" ? "#86efac"
        : j.status === "cancelled" ? "#cbd5e1"
        : isActive ? "#93c5fd" : "#cbd5e1";
      var progress = isActive || j.status === "done"
        ? (" · " + fmtNum(j.processed_rows || 0) + " satır")
        : "";
      var errHint = j.status === "error" && j.error
        ? ' <span style="color:#fca5a5;">— ' + esc(j.error) + "</span>" : "";
      var activeMark = isActive ? ' <span style="color:#93c5fd;font-weight:700;">● aktif</span>' : "";
      return '<div style="display:flex;justify-content:space-between;gap:0.5rem;flex-wrap:wrap;padding:0.4rem 0;border-bottom:1px solid rgba(148,163,184,0.12);">' +
        "<span><strong>" + esc(j.filename || "Dosya") + "</strong>" + activeMark +
        ' · <span style="color:' + statusColor + ';">' + esc(mailStatusLabelTr(j.status)) + "</span>" +
        progress + (j.tag ? ' · <span class="muted">' + esc(j.tag) + "</span>" : "") + errHint + "</span>" +
        '<span class="muted">' + esc(fmtTime(j.updated_at || j.created_at)) + "</span></div>";
    }).join("");
    return true;
  }

  function mailBulkSetError(msg, fileLabel, jobId) {
    var progBox = document.getElementById("mail-bulk-progress");
    var progBar = document.getElementById("mail-bulk-progress-bar");
    var progText = document.getElementById("mail-bulk-progress-text");
    if (progBox) progBox.hidden = false;
    if (progBar) { progBar.style.width = "100%"; progBar.style.background = "#ef4444"; }
    if (progText) progText.textContent = (fileLabel ? (fileLabel + " — ") : "") + "Hata: " + msg;
    mailSetImportDashboard({
      phase: "error",
      title: fileLabel ? (fileLabel + " yüklenemedi") : "Yükleme başarısız",
      sub: "Aşağıdaki hatayı kontrol et. Gerekirse dosyayı parçalara bölüp yeniden yükle.",
      showProgress: true,
      showError: true,
      errorText: msg,
      showDismiss: true
    });
    if (jobId) mailMarkImportJobHandled(jobId);
    mailClearImportSession();
  }

  function mailBulkResetBar() {
    var progBar = document.getElementById("mail-bulk-progress-bar");
    if (progBar) progBar.style.background = "";
  }

  function mailRenderImportQueue() {
    var box = document.getElementById("mail-bulk-queue");
    var list = document.getElementById("mail-bulk-queue-list");
    if (!box || !list) return;
    if (!mailImportQueue.length) { box.hidden = true; return; }
    box.hidden = false;
    list.textContent = mailImportQueue.length + " dosya · " +
      mailImportQueue.map(function (item) { return item.file.name; }).join(", ");
  }

  function mailUpdateBulkFormState() {
    var btn = document.querySelector('#mail-bulk-import-form button[type="submit"]');
    if (!btn) return;
    btn.disabled = false;
    var origText = btn.getAttribute("data-orig-text") || btn.textContent;
    btn.setAttribute("data-orig-text", origText);
    if (mailImportBusy || mailImportQueue.length) {
      btn.textContent = "Kuyruğa ekle";
    } else {
      btn.textContent = origText;
    }
  }

  function mailSplitCsvIntoChunks(file, targetBytes) {
    targetBytes = targetBytes || MAIL_CHUNK_TARGET_BYTES;
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onerror = function () { reject(new Error("Dosya okunamadı")); };
      reader.onload = function () {
        try {
          var text = String(reader.result || "");
          var lines = text.split(/\r?\n/).filter(function (ln) { return ln.trim(); });
          if (!lines.length) { resolve([]); return; }
          var hasHeader = /^email$/i.test(lines[0].trim());
          var header = "email";
          var dataLines = hasHeader ? lines.slice(1) : lines;
          var chunks = [];
          var buf = [header];
          var size = header.length + 1;
          var base = file.name.replace(/\.csv$/i, "");
          function flush(partNo) {
            if (buf.length <= 1) return;
            var body = buf.join("\n");
            var fname = base + "-part" + partNo + ".csv";
            chunks.push(new File([body], fname, { type: "text/csv" }));
            buf = [header];
            size = header.length + 1;
          }
          var partNo = 1;
          dataLines.forEach(function (line) {
            var add = line.length + 1;
            if (size + add > targetBytes && buf.length > 1) {
              flush(partNo++);
            }
            buf.push(line);
            size += add;
          });
          flush(partNo);
          resolve(chunks);
        } catch (e) {
          reject(e);
        }
      };
      reader.readAsText(file);
    });
  }

  function mailEnqueueImport(file, tag, opts) {
    opts = opts || {};
    if (mailActiveTab !== "crm") switchMailTab("crm");
    if (!opts.skipSplit && /\.csv$/i.test(file.name) && file.size > MAIL_AUTO_SPLIT_BYTES) {
      mailShowImportDashboard(true);
      mailSetImportDashboard({
        phase: "pending",
        title: file.name,
        sub: "Büyük CSV parçalara bölünüyor… (Render timeout'u önlemek için ~10MB parçalar)",
        showProgress: false
      });
      mailSplitCsvIntoChunks(file, MAIL_CHUNK_TARGET_BYTES).then(function (parts) {
        if (!parts.length) {
          mailBulkSetError("CSV boş veya bölünemedi.", file.name);
          return;
        }
        mailToast(file.name + ": " + parts.length + " parçaya bölündü, sırayla yükleniyor");
        parts.forEach(function (p) { mailImportQueue.push({ file: p, tag: tag }); });
        mailRenderImportQueue();
        mailUpdateBulkFormState();
        if (!mailImportBusy) mailStartNextImport();
      }).catch(function () {
        mailBulkSetError("Dosya okunurken hata oluştu. Daha küçük parçalara bölüp tekrar dene.", file.name);
      });
      return;
    }
    mailImportQueue.push({ file: file, tag: tag });
    mailRenderImportQueue();
    mailUpdateBulkFormState();
    mailSetImportDashboard({
      phase: "pending",
      title: file.name,
      sub: fmtBytes(file.size) + (tag ? (" · etiket: " + tag) : "") + " — kuyruğa alındı",
      showProgress: false
    });
    if (!mailImportBusy) {
      mailStartNextImport();
    } else {
      mailToast(file.name + ": kuyruğa eklendi · " + mailImportQueue.length + " dosya sırada");
    }
  }

  function mailStartNextImport() {
    if (mailImportBusy) return;
    mailEnsureTenant().then(function () {
      if (mailImportBusy) return;
      var next = mailImportQueue.shift();
      mailRenderImportQueue();
      if (!next) {
        mailImportBusy = false;
        mailUpdateBulkFormState();
        return;
      }
      mailImportBusy = true;
      mailUpdateBulkFormState();
      mailRunImportItem(next.file, next.tag);
    });
  }

  function mailRunImportItem(file, tag) {
    var progBox = document.getElementById("mail-bulk-progress");
    var progBar = document.getElementById("mail-bulk-progress-bar");
    var progText = document.getElementById("mail-bulk-progress-text");
    var cancelBtn = document.getElementById("mail-bulk-cancel");
    mailImportCurrentJobId = null;
    mailBulkResetBar();
    mailShowImportDashboard(true);
    if (progBox) progBox.hidden = false;
    if (progBar) progBar.style.width = "2%";
    if (progText) progText.textContent = file.name + " — dosya sunucuya gönderiliyor… %0 · 0 B / " + fmtBytes(file.size);
    if (cancelBtn) { cancelBtn.hidden = false; cancelBtn.textContent = "Yüklemeyi iptal"; }
    mailSetImportDashboard({
      phase: "uploading",
      title: file.name,
      sub: (/\.(xlsx|xlsm)$/i.test(file.name) && file.size > MAIL_AUTO_SPLIT_BYTES)
        ? "UYARI: Büyük Excel Render'da takılır — Tekrarsız Mail 20m-merged.csv kullan."
        : "Dosya sunucuya yükleniyor — büyük dosyalarda bu adım uzun sürebilir, sayfayı kapatma.",
      showProgress: true,
      showError: false
    });
    mailSaveImportSession({
      phase: "upload",
      fileName: file.name,
      fileSize: file.size,
      tag: tag || "",
      jobId: null
    });

    var fd = new FormData();
    fd.append("file", file);
    fd.append("tag", tag);

    function finishItem() {
      mailImportCurrentJobId = null;
      if (cancelBtn) cancelBtn.hidden = true;
      mailImportBusy = false;
      mailUpdateBulkFormState();
      mailStartNextImport();
    }

    var uploadStarted = Date.now();
    var lastPct = 0;
    mailUploadWithProgress("/api/mailing/contacts/import/start", fd, function (loaded, total) {
      var pct = total > 0 ? Math.max(2, Math.round((loaded / total) * 100)) : lastPct;
      if (total > 0) lastPct = pct;
      if (progBar) {
        progBar.style.width = pct + "%";
        progBar.style.background = "var(--green,#22c55e)";
        progBar.style.minWidth = pct > 0 ? "4px" : "0";
      }
      var line = file.name + " — yükleniyor: %" + pct;
      if (total > 0) line += " · " + fmtBytes(loaded) + " / " + fmtBytes(total);
      else line += " · " + fmtBytes(loaded) + " gönderildi";
      if (progText) progText.textContent = line;
      mailSaveImportSession({
        phase: "upload",
        fileName: file.name,
        fileSize: file.size,
        tag: tag || "",
        jobId: null,
        loaded: loaded,
        total: total || file.size,
        pct: pct,
        ts: Date.now()
      });
      mailSetImportDashboard({
        phase: "uploading",
        title: file.name,
        sub: total > 0
          ? ("Sunucuya aktarılıyor: %" + pct + " · " + fmtBytes(loaded) + " / " + fmtBytes(total))
          : (fmtBytes(loaded) + " gönderildi — bağlantı devam ediyor…"),
        showProgress: true
      });
    }, { stallMs: MAIL_UPLOAD_STALL_MS }).then(function (res) {
      if (!res || !res.ok) {
        var errMsg = mailFormatUploadError(res);
        if (res && res.data && res.data.stalled && /\.csv$/i.test(file.name) && file.size > MAIL_AUTO_SPLIT_BYTES && !file.name.match(/-part\d+\.csv$/i)) {
          mailToast(file.name + ": takıldı — parçalara bölünüp yeniden deneniyor…");
          mailImportBusy = false;
          mailEnqueueImport(file, tag, { skipSplit: false });
          return;
        }
        mailToast(file.name + ": " + errMsg);
        mailBulkSetError(errMsg, file.name);
        finishItem();
        mailRefreshImportStatus();
        return;
      }
      mailToast(file.name + ": yükleme tamam, arka planda işleniyor…");
      mailImportCurrentJobId = res.data.job_id;
      mailSaveImportSession({
        phase: "process",
        fileName: file.name,
        fileSize: file.size,
        tag: tag || "",
        jobId: res.data.job_id
      });
      if (cancelBtn) cancelBtn.hidden = false;
      var uploadSec = Math.max(1, Math.round((Date.now() - uploadStarted) / 1000));
      mailSetImportDashboard({
        phase: "processing",
        title: file.name,
        sub: "Dosya alındı (" + uploadSec + " sn). Satırlar işleniyor — bu adım dosya boyutuna göre saatler sürebilir.",
        showProgress: true
      });
      mailPollImportJob(res.data.job_id, finishItem, file.name);
    });
  }

  function mailTabToNav(tab) {
    if (tab === "crm" || tab === "smartico" || tab === "relations") return "contacts";
    return tab || "dashboard";
  }

  function mailSyncSideNav(tab) {
    var nav = mailTabToNav(tab);
    document.querySelectorAll("#mm-side-nav [data-mm-nav]").forEach(function (btn) {
      var key = btn.getAttribute("data-mm-nav");
      // Platform items (plat-*) sadece mmNavigate ile yönetilir
      if (key && key.indexOf("plat-") === 0) {
        btn.classList.remove("active");
        return;
      }
      btn.classList.toggle("active", key === nav);
    });
    var el = document.querySelector('#mm-side-nav [data-mm-nav="' + nav + '"]');
    if (el) {
      var t = document.getElementById("mm-page-title");
      var s = document.getElementById("mm-page-sub");
      if (t) t.textContent = el.getAttribute("data-title") || "";
      if (s) s.textContent = el.getAttribute("data-sub") || "";
    }
  }

  function mailSyncContactsSubnav(tab) {
    var sub = document.getElementById("mail-contacts-subnav");
    var contactsTabs = { crm: 1, smartico: 1, relations: 1 };
    var show = !!contactsTabs[tab];
    if (sub) {
      if (show) sub.removeAttribute("hidden");
      else sub.setAttribute("hidden", "");
    }
    if (show) {
      mailContactsHubTab = tab;
      document.querySelectorAll("#mail-contacts-subnav [data-contacts-tab]").forEach(function (btn) {
        btn.classList.toggle("active", btn.getAttribute("data-contacts-tab") === tab);
      });
    }
  }

  function mailCanManageMembers() {
    if (window.MAIL_IS_SUPERADMIN) return true;
    var role = String(window.MAIL_ROLE || "").toLowerCase();
    return role === "owner" || role === "team_admin" || role === "admin";
  }

  function switchMailTab(name) {
    name = name || "dashboard";
    if (name === "team") {
      if (!mailCanManageMembers()) name = mailFirstAllowedTab();
    } else if (!mailHas(MAIL_TAB_PERMS[name])) {
      name = mailFirstAllowedTab();
    }
    mailActiveTab = name;
    try { localStorage.setItem(MAIL_TAB_STORAGE_KEY, mailActiveTab); } catch (e) { /* ignore */ }
    document.querySelectorAll("#mail-tabs .acc-tab").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-mail-tab") === mailActiveTab);
    });
    document.querySelectorAll("#module-mailing-panel .acc-pane[data-mail-pane]").forEach(function (pane) {
      var on = pane.getAttribute("data-mail-pane") === mailActiveTab;
      pane.classList.toggle("active", on);
      if (on) pane.removeAttribute("hidden");
      else pane.setAttribute("hidden", "");
    });
    mailSyncContactsSubnav(mailActiveTab);
    mailSyncSideNav(mailActiveTab);
    try {
      var mainInner = document.querySelector(".main-inner");
      if (mainInner) mainInner.scrollTop = 0;
      window.scrollTo(0, 0);
    } catch (e) { /* ignore */ }
    mailLoadTab(mailActiveTab);
    return mailActiveTab;
  }

  function mailNavigate(nav) {
    var map = {
      dashboard: "dashboard",
      contacts: mailContactsHubTab || "crm",
      templates: "templates",
      team: "team",
      campaigns: "campaigns",
      ivr: "ivr",
      tx: "tx",
      reports: "reports",
      settings: "settings"
    };
    var tab = map[nav] || nav;
    if (nav === "contacts" && !mailHas(MAIL_TAB_PERMS[tab])) {
      // hub içinde izinli ilk alt sekme
      var hubOrder = ["crm", "smartico", "relations"];
      for (var i = 0; i < hubOrder.length; i++) {
        if (mailHas(MAIL_TAB_PERMS[hubOrder[i]])) { tab = hubOrder[i]; break; }
      }
    }
    return switchMailTab(tab);
  }

  function mailLoadTab(tab) {
    if (tab === "dashboard") mailLoadDashboard();
    else if (tab === "relations") mailLoadRelations();
    else if (tab === "smartico") mailLoadSmarticoPlayers(false);
    else if (tab === "crm") {
      // Mail Rehber — açılışta refresh ile etiket sayıları canlı dolsun
      mailLoadContacts();
      mailLoadTags();
      mailLoadContactStats({ refresh: true });
    }
    else if (tab === "templates") {
      mailLoadTeamMembers();
      mailLoadTemplates();
    }
    else if (tab === "team") mailLoadTeamMembers();
    else if (tab === "campaigns") {
      mailLoadTags().then(mailFillCampTagSelect);
      mailLoadSelects().then(mailLoadCampaigns);
    }
    else if (tab === "ivr") { mailLoadSelects().then(mailLoadIvr); }
    else if (tab === "tx") mailLoadTx();
    else if (tab === "reports") mailLoadReports();
    else if (tab === "settings") mailLoadSettings();
  }

  var mailScSearchTimer = null;
  var mailScLastRows = [];

  function mailFmtMoney(n, cur) {
    var v = Number(n || 0);
    var s = v.toLocaleString("tr-TR", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
    return cur ? (s + " " + cur) : s;
  }

  function mailLoadSmarticoPlayers(force) {
    var status = document.getElementById("mail-sc-status");
    var tbody = document.getElementById("mail-sc-table");
    var period = ((document.getElementById("mail-sc-period") || {}).value) || "30days";
    var q = ((document.getElementById("mail-sc-q") || {}).value || "").trim();
    var matched = !!(document.getElementById("mail-sc-matched") || {}).checked;
    var ftd = !!(document.getElementById("mail-sc-ftd") || {}).checked;
    var url = "/api/mailing/crm/smartico-players?period=" + encodeURIComponent(period);
    if (force) url += "&force=1";
    if (q) url += "&q=" + encodeURIComponent(q);
    if (matched) url += "&matched=1";
    if (ftd) url += "&ftd=1";
    if (status) status.textContent = "Smartico’dan çekiliyor…";
    if (tbody) tbody.innerHTML = '<tr><td colspan="11" class="empty">Yükleniyor…</td></tr>';
    return mailApi(url, { timeoutMs: 60000 }).then(function (res) {
      if (!res || !res.ok) {
        var err = (res && res.data && (res.data.message || res.data.error)) || "Smartico üyeleri alınamadı";
        if (status) status.textContent = err;
        if (tbody) tbody.innerHTML = '<tr><td colspan="11" class="empty">' + esc(err) + "</td></tr>";
        setText("mail-sc-kpi-players", "—");
        setText("mail-sc-kpi-matched", "—");
        setText("mail-sc-kpi-ftd", "—");
        setText("mail-sc-kpi-deposit", "—");
        setText("mail-sc-kpi-withdraw", "—");
        setText("mail-sc-kpi-bonus", "—");
        return;
      }
      var d = res.data || {};
      var rows = d.rows || [];
      var cur = d.currency || "";
      mailScLastRows = rows;
      var ftdSum = 0, dep = 0, wit = 0, bon = 0, matchedN = 0;
      rows.forEach(function (r) {
        ftdSum += Number(r.ftd_count || 0);
        dep += Number(r.deposit_total || 0);
        wit += Number(r.withdrawal_total || 0);
        bon += Number(r.bonus_total || 0);
        if (r.matched) matchedN += 1;
      });
      setText("mail-sc-kpi-players", fmtNum(rows.length));
      setText("mail-sc-kpi-matched", fmtNum(matchedN));
      setText("mail-sc-kpi-ftd", fmtNum(ftdSum));
      setText("mail-sc-kpi-deposit", mailFmtMoney(dep, cur));
      setText("mail-sc-kpi-withdraw", mailFmtMoney(wit, cur));
      setText("mail-sc-kpi-bonus", mailFmtMoney(bon, cur));
      var src = d.source === "cache" ? "önbellek" : "canlı";
      if (status) {
        status.textContent = rows.length + " satır · aff #" + (d.affiliate_id || "?") +
          " · " + src + (d.group_by ? (" · group " + d.group_by) : "") +
          (d.error ? (" · uyarı: " + d.error) : "");
      }
      if (!tbody) return;
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="11" class="empty">Bu dönemde üye yok — affiliate ID / API anahtarını kontrol et</td></tr>';
        return;
      }
      tbody.innerHTML = rows.map(function (r) {
        var tags = (r.tags || []).slice(0, 4).map(function (t) {
          return '<span class="tag">' + esc(t) + "</span>";
        }).join(" ");
        var userCell = r.username
          ? ("<strong>" + esc(r.username) + "</strong>")
          : '<span class="muted">—</span>';
        var emailCell = r.email
          ? esc(r.email)
          : (r.matched ? '<span class="muted">—</span>' : '<span class="muted">eşleşmedi</span>');
        var cid = r.contact_id != null ? r.contact_id : (r.subid || "—");
        return "<tr>" +
          "<td>" + userCell + "</td>" +
          "<td>" + emailCell + "</td>" +
          "<td>" + esc(r.first_name || "") + "</td>" +
          "<td>" + esc(r.last_name || "") + "</td>" +
          "<td><span class=\"muted\">#" + esc(String(cid)) + "</span></td>" +
          "<td>" + ((r.ftd_count || 0) > 0
            ? ('<span class="tag" style="background:rgba(34,197,94,0.18);color:#86efac;">' + fmtNum(r.ftd_count) + "</span>")
            : '<span class="muted">0</span>') + "</td>" +
          "<td>" + mailFmtMoney(r.ftd_total, cur) + "</td>" +
          "<td><strong>" + mailFmtMoney(r.deposit_total, cur) + "</strong>" +
            (r.deposit_count ? (' <span class="muted">(' + fmtNum(r.deposit_count) + ")</span>") : "") + "</td>" +
          "<td>" + mailFmtMoney(r.withdrawal_total, cur) + "</td>" +
          "<td>" + mailFmtMoney(r.bonus_total, cur) + "</td>" +
          "<td>" + (tags || '<span class="muted">—</span>') + "</td>" +
          "</tr>";
      }).join("");
    });
  }

  var mailRelContactId = null;
  var mailRelLabels = {};

  function mailLoadRelations() {
    mailApi("/api/mailing/relations/overview").then(function (res) {
      if (!res || !res.ok) return;
      var d = res.data || {};
      mailRelLabels = d.lifecycle_labels || {};
      setText("mail-rel-kpi-hot", fmtNum(d.hot_contacts));
      setText("mail-rel-kpi-tasks", fmtNum(d.open_tasks));
      setText("mail-rel-kpi-overdue", fmtNum(d.overdue_tasks));
      setText("mail-rel-kpi-notes", fmtNum(d.notes_total));
      var chips = document.getElementById("mail-rel-life-chips");
      var filter = document.getElementById("mail-rel-life-filter");
      var curFilter = filter ? filter.value : "";
      if (chips) {
        chips.innerHTML = (d.by_lifecycle || []).map(function (x) {
          return '<button type="button" class="btn btn-sm mail-rel-life-chip" data-life="' + esc(x.key) + '">' +
            esc(x.label) + " · " + fmtNum(x.count) + "</button>";
        }).join("");
      }
      if (filter) {
        filter.innerHTML = '<option value="">Tümü</option>' + (d.by_lifecycle || []).map(function (x) {
          return '<option value="' + esc(x.key) + '">' + esc(x.label) + "</option>";
        }).join("");
        filter.value = curFilter;
      }
      var lifeSel = document.getElementById("mail-rel-lifecycle");
      if (lifeSel) {
        lifeSel.innerHTML = (d.by_lifecycle || []).map(function (x) {
          return '<option value="' + esc(x.key) + '">' + esc(x.label) + "</option>";
        }).join("");
      }
    });
    mailLoadRelationsPipeline();
  }

  function mailLoadRelationsPipeline() {
    var q = (document.getElementById("mail-rel-q") || {}).value || "";
    var life = (document.getElementById("mail-rel-life-filter") || {}).value || "";
    var url = "/api/mailing/relations/pipeline?limit=100";
    if (q) url += "&q=" + encodeURIComponent(q);
    if (life) url += "&lifecycle=" + encodeURIComponent(life);
    return mailApi(url).then(function (res) {
      var tbody = document.getElementById("mail-rel-table");
      if (!tbody) return;
      if (!res || !res.ok) {
        tbody.innerHTML = '<tr><td colspan="6" class="empty">Yüklenemedi</td></tr>';
        return;
      }
      var rows = res.data.contacts || [];
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="empty">Kayıt yok — skorları yenile veya rehberden kontak ekle</td></tr>';
        return;
      }
      tbody.innerHTML = rows.map(function (c) {
        return "<tr>" +
          "<td><strong>" + fmtNum(c.crm_score) + "</strong></td>" +
          "<td>" + esc(c.email) + (c.name ? ('<br><span class="muted">' + esc(c.name) + "</span>") : "") + "</td>" +
          "<td>" + esc(c.lifecycle_label || c.lifecycle) + "</td>" +
          "<td>" + esc(c.crm_owner || "—") + "</td>" +
          "<td>" + esc(fmtTime(c.last_touch_at) || "—") + "</td>" +
          '<td><button type="button" class="btn btn-sm mail-rel-open" data-id="' + c.id + '">Profil</button></td>' +
          "</tr>";
      }).join("");
    });
  }

  function mailOpenRelProfile(id) {
    mailRelContactId = id;
    var card = document.getElementById("mail-rel-profile-card");
    if (card) card.hidden = false;
    mailApi("/api/mailing/relations/contacts/" + id + "?refresh=1", { timeoutMs: 30000 }).then(function (res) {
      if (!res || !res.ok) {
        mailToast((res && res.data && res.data.error) || "Profil yüklenemedi");
        return;
      }
      mailRenderRelProfile(res.data.contact);
    });
  }

  function mailRenderRelProfile(c) {
    if (!c) return;
    setText("mail-rel-profile-title", (c.name || c.email || "Profil") + " · #" + c.id);
    var life = document.getElementById("mail-rel-lifecycle");
    if (life) life.value = c.lifecycle || "lead";
    var owner = document.getElementById("mail-rel-owner");
    if (owner) owner.value = c.crm_owner || "";
    var eng = c.engagement || {};
    setText("mail-rel-eng", "Skor " + fmtNum(c.crm_score) + " · gönderim " + fmtNum(eng.sends) + " · açılma " + fmtNum(eng.opens) + " · tıklama " + fmtNum(eng.clicks));
    var notesEl = document.getElementById("mail-rel-notes");
    if (notesEl) {
      notesEl.innerHTML = (c.notes || []).length
        ? c.notes.map(function (n) {
          return '<div style="padding:0.45rem 0.55rem;border:1px solid rgba(148,163,184,0.2);border-radius:8px;">' +
            '<div class="muted" style="font-size:0.72rem;">' + esc(fmtTime(n.created_at)) + " · " + esc(n.author || "") + "</div>" +
            "<div>" + esc(n.body) + "</div></div>";
        }).join("")
        : "<span class=\"muted\">Henüz not yok</span>";
    }
    var tasksEl = document.getElementById("mail-rel-tasks");
    if (tasksEl) {
      tasksEl.innerHTML = (c.tasks || []).length
        ? c.tasks.map(function (t) {
          var done = t.status === "done";
          return '<div style="padding:0.45rem 0.55rem;border:1px solid rgba(148,163,184,0.2);border-radius:8px;display:flex;justify-content:space-between;gap:0.5rem;align-items:center;">' +
            "<div><div>" + (done ? "<s>" : "") + esc(t.title) + (done ? "</s>" : "") + "</div>" +
            '<div class="muted" style="font-size:0.72rem;">' + esc(t.status) + (t.due_at ? (" · vade " + esc(fmtTime(t.due_at))) : "") + "</div></div>" +
            (done ? "" : '<button type="button" class="btn btn-sm mail-rel-task-done" data-id="' + t.id + '">Tamam</button>') +
            "</div>";
        }).join("")
        : "<span class=\"muted\">Açık görev yok</span>";
    }
    var tl = document.getElementById("mail-rel-timeline");
    if (tl) {
      tl.innerHTML = (c.timeline || []).length
        ? c.timeline.map(function (e) {
          return '<div style="padding:0.4rem 0;border-bottom:1px solid rgba(148,163,184,0.12);">' +
            '<span class="muted">' + esc(fmtTime(e.at)) + "</span> · <strong>" + esc(e.title) + "</strong>" +
            (e.detail ? (" — " + esc(e.detail)) : "") + "</div>";
        }).join("")
        : "<span class=\"muted\">Henüz aktivite yok</span>";
    }
  }

  function mailLoadDashboard() {
    return mailApi("/api/mailing/dashboard").then(function (res) {
      if (!res || !res.ok) return;
      var k = res.data.kpi || {};
      setText("mail-kpi-contacts", fmtNum(k.contacts));
      var sub = fmtNum(k.active_contacts || 0) + " rehber";
      if (k.contacts_approx) sub += " · approx";
      if (k.suppressed) sub += " · sup " + fmtNum(k.suppressed);
      setText("mail-kpi-contacts-sub", sub);
      setText("mail-kpi-campaigns", fmtNum(k.campaigns));
      setText("mail-kpi-sent", fmtNum(k.sends_real != null ? k.sends_real : k.sends_delivered));
      setText(
        "mail-kpi-sent-sub",
        "simüle " + fmtNum(k.sends_simulated || 0) +
          " · kuyruk " + fmtNum(k.sends_queued || 0) +
          " · fail " + fmtNum(k.sends_failed || 0)
      );
      setText("mail-kpi-ivr", fmtNum(k.ivr_events));
      var cur = k.sc_currency || "";
      setText("mail-kpi-sc-reg", fmtNum(k.sc_register));
      setText("mail-kpi-sc-dep", mailFmtMoney(k.sc_deposit_total, cur));
      setText("mail-kpi-sc-ftd", fmtNum(k.sc_ftd_count));
      setText("mail-kpi-sc-ftd-sub", mailFmtMoney(k.sc_ftd_total, cur));
      setText("mail-kpi-sc-wit", mailFmtMoney(k.sc_withdraw_total, cur));
      setText("mail-kpi-sc-bon-sub", "Bonus: " + mailFmtMoney(k.sc_bonus_total, cur));
      var scNote = document.getElementById("mail-dash-sc-note");
      var sc = res.data.smartico || {};
      if (scNote) {
        if (sc.error === "not_configured" || sc.error === "affiliate_id_missing") {
          scNote.textContent = "Smartico kartları için Ayarlar → Affiliate ID + API anahtarı gerekli.";
        } else if (sc.error) {
          scNote.textContent = "Smartico: " + sc.error;
        } else {
          scNote.textContent = "Smartico özeti (30 gün) · mail linkinden gelen kayıt/yatırım.";
        }
      }
      setText("mail-dash-note", res.data.note || "");
      mailDomains = res.data.domains || [];
      renderDomainTodayCards(res.data.domain_today || { domains: [] });
      updateProviderPill(res.data.provider_mode);
      mailShowDeliveryAlert(res.data.delivery_health, res.data.provider_mode);
      renderTenantBreakdown(res.data.by_tenant);
    });
  }

  // "Tümü" seçiliyken (superadmin, aktif tenant = boş) yukarıdaki KPI'lar
  // platform toplamıdır; bu kart bloğu her firmanın kendi rakamlarını
  // ayrı ayrı gösterir. Belirli bir firma seçiliyse gizli kalır.
  function renderTenantBreakdown(byTenant) {
    var card = document.getElementById("mail-tenant-breakdown-card");
    var box = document.getElementById("mail-tenant-breakdown");
    if (!card || !box) return;
    if (!byTenant || !byTenant.length) {
      card.hidden = true;
      box.innerHTML = "";
      return;
    }
    card.hidden = false;
    box.innerHTML = byTenant.map(function (t) {
      var k = t.kpi || {};
      var sr = (t.success_rate && t.success_rate.last_7d) || {};
      var rateTxt = sr.rate != null ? ("%" + sr.rate) : "—";
      var statusBadge = t.status && t.status !== "active"
        ? (' <span class="mm-badge mm-badge-warn" style="font-size:0.62rem;">' + esc(t.status) + "</span>")
        : "";
      return '<div class="mm-tenant-card">' +
        '<div class="mm-tenant-card-name">' + esc(t.name || t.slug || ("#" + t.tenant_id)) + statusBadge + '</div>' +
        '<div class="mm-tenant-card-row"><span>Kontak</span><strong>' + fmtNum(k.contacts) + '</strong></div>' +
        '<div class="mm-tenant-card-row"><span>Kampanya</span><strong>' + fmtNum(k.campaigns) + '</strong></div>' +
        '<div class="mm-tenant-card-row"><span>Gerçek SMTP</span><strong>' + fmtNum(k.sends_real) + '</strong></div>' +
        '<div class="mm-tenant-card-row"><span>Hata</span><strong>' + fmtNum(k.sends_failed) + '</strong></div>' +
        '<div class="mm-tenant-card-row"><span>Başarı oranı (7g)</span><strong>' + rateTxt + '</strong></div>' +
        '</div>';
    }).join("");
  }

  function updateProviderPill(mode) {
    var pill = document.getElementById("mail-provider-pill");
    if (!pill) return;
    if (mode === "smtp") {
      pill.textContent = "SMTP / DirectMail";
      pill.style.background = "var(--green-soft)";
      pill.style.borderColor = "rgba(34,197,94,0.35)";
      pill.style.color = "var(--green)";
    } else {
      pill.textContent = "Stub mod";
      pill.style.background = "var(--amber)";
      pill.style.borderColor = "rgba(245,158,11,0.35)";
      pill.style.color = "#92400e";
    }
  }

  function renderDomainChips(domains) {
    var el = document.getElementById("mail-domain-chips");
    if (!el) return;
    if (!domains.length) { el.innerHTML = '<span class="muted">Domain yok</span>'; return; }
    el.innerHTML = domains.map(function (d) {
      var ready = d.ready || d.smtp_password_set || (d.display_status === "ready") || (d.dns_status === "ready");
      var label = ready ? "ready" : (d.display_status || d.dns_status || d.status || "—");
      var badge = ready
        ? '<span class="mm-badge mm-badge-ok">ready</span>'
        : '<span class="mm-badge mm-badge-warn">' + esc(label) + "</span>";
      var smtp = d.smtp_password_set
        ? ' <span class="mm-badge mm-badge-ok">SMTP</span>'
        : ' <span class="mm-badge mm-badge-danger">SMTP yok</span>';
      return '<span class="acc-chip"><span class="acc-chip-text">' + esc(d.domain) +
        "</span> " + badge + smtp + "</span>";
    }).join("");
  }

  function mailDomainWarmBadge(st) {
    st = String(st || "").toLowerCase();
    if (st === "warm") return '<span class="mm-badge mm-badge-ok">ısınmış</span>';
    if (st === "warming") return '<span class="mm-badge mm-badge-warn">ısınıyor</span>';
    if (st === "cold") return '<span class="mm-badge mm-badge-warn">soğuk</span>';
    if (st === "paused") return '<span class="mm-badge mm-badge-danger">durdu</span>';
    if (st === "burned") return '<span class="mm-badge mm-badge-danger">yanmış</span>';
    if (st) return '<span class="mm-badge mm-badge-warn">' + esc(st) + "</span>";
    return "";
  }

  function mailDomainTodayCardHtml(d, rotateRank) {
    var sent = Number(d.sent_today) || 0;
    var ok = Number(d.success_today) || 0;
    var fail = Number(d.fail_today) || 0;
    var queued = Number(d.queued_today) || 0;
    var rem = Number(d.remaining_today) || 0;
    var cap = Number(d.daily_cap) || 0;
    var pct = cap > 0 ? Math.min(100, Math.max(0, Math.round((sent / cap) * 100))) : 0;
    var cls = "mm-dom-today-card";
    if (!d.smtp_ready || d.warm_status === "paused" || d.warm_status === "burned") cls += " is-blocked";
    else if (cap > 0 && rem <= 0) cls += " is-full";
    else if (sent > 0) cls += " is-active";
    var fillCls = "mail-quota-fill";
    if (pct >= 90 || (cap > 0 && rem <= 0)) fillCls += " is-danger";
    else if (pct >= 70) fillCls += " is-warn";
    var statusTxt = d.sendable
      ? (rotateRank === 1 ? "sıradaki" : ("havuz #" + rotateRank))
      : (d.block_reason === "cap" ? "cap doldu" : (d.block_reason || "kapalı"));
    var queuedBit = queued > 0
      ? '<div class="mm-dom-today-nums-extra">kuyruk ' + fmtNum(queued) + "</div>"
      : "";
    return '<article class="' + cls + '">' +
      '<div class="mm-dom-today-head">' +
        '<div>' +
          '<div class="mm-dom-today-name">' + esc(d.domain || "—") + "</div>" +
          '<div class="mm-dom-today-from">' + esc(d.from_email || ((d.from_local || "noreply") + "@" + (d.domain || ""))) + "</div>" +
        "</div>" +
        '<div class="mm-dom-today-badges">' + mailDomainWarmBadge(d.warm_status) + "</div>" +
      "</div>" +
      '<div class="mm-dom-today-nums">' +
        '<div class="ok"><b>' + fmtNum(ok) + "</b><span>başarılı</span></div>" +
        '<div class="fail"><b>' + fmtNum(fail) + "</b><span>fail</span></div>" +
        '<div class="all"><b>' + fmtNum(sent) + "</b><span>atıldı</span></div>" +
      "</div>" + queuedBit +
      '<div class="mail-quota-bar" aria-hidden="true"><div class="' + fillCls + '" style="width:' + pct + '%"></div></div>' +
      '<div class="mm-dom-today-foot">' +
        '<span>kalan ' + fmtNum(rem) + (cap > 0 ? (" / " + fmtNum(cap)) : "") + "</span>" +
        "<span>" + esc(statusTxt) + "</span>" +
      "</div>" +
    "</article>";
  }

  function renderDomainTodayCards(cap) {
    if (!cap) return;
    var day = cap.day_label || "";
    ["mail-dash-domain-day", "mail-camp-domain-day"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      el.textContent = day
        ? (id === "mail-camp-domain-day" ? ("Bugün · " + day) : day)
        : el.textContent;
    });
    var list = (cap.domains || []).slice();
    var ranked = list.filter(function (d) { return d.sendable; }).slice().sort(function (a, b) {
      var ar = Number(a.remaining_today) || 0;
      var br = Number(b.remaining_today) || 0;
      if (br !== ar) return br - ar;
      var ah = Number(a.health_score) || 0;
      var bh = Number(b.health_score) || 0;
      if (bh !== ah) return bh - ah;
      return (Number(b.id) || 0) - (Number(a.id) || 0);
    });
    var rankById = {};
    ranked.forEach(function (d, i) { rankById[d.id] = i + 1; });
    list.sort(function (a, b) {
      var as = Number(a.sent_today) || 0;
      var bs = Number(b.sent_today) || 0;
      if (bs !== as) return bs - as;
      var ar = Number(a.remaining_today) || 0;
      var br = Number(b.remaining_today) || 0;
      if (br !== ar) return br - ar;
      return String(a.domain || "").localeCompare(String(b.domain || ""));
    });
    var html = list.length
      ? list.map(function (d) { return mailDomainTodayCardHtml(d, rankById[d.id] || 0); }).join("")
      : '<p class="muted" style="margin:0;">Tahsisli domain yok.</p>';
    ["mail-dash-domain-cards", "mail-camp-domain-cards"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.innerHTML = html;
    });
  }

  function setText(id, val) {
    var el = document.getElementById(id);
    if (el) el.textContent = val == null || val === "" ? "—" : String(val);
  }

  // ── Mail Rehber ───────────────────────────────────────────
  var MAIL_SELECTED_KEY = "makro_mail_camp_selected_ids";
  var MAIL_PICK_SOURCE_KEY = "makro_mail_camp_pick_source";
  var mailCampPickFromTag = "";

  function mailReadCampSelectedIds() {
    try {
      var raw = sessionStorage.getItem(MAIL_SELECTED_KEY) || "[]";
      var arr = JSON.parse(raw);
      if (!Array.isArray(arr)) return [];
      return arr.map(function (x) { return Number(x); }).filter(Boolean);
    } catch (e) {
      return [];
    }
  }

  function mailWriteCampSelectedIds(ids) {
    try {
      sessionStorage.setItem(MAIL_SELECTED_KEY, JSON.stringify(ids || []));
    } catch (e) { /* ignore */ }
    mailUpdateCampSelectedHint();
    mailSyncCampPickHint();
  }

  function mailReadCampPickSource() {
    try {
      return sessionStorage.getItem(MAIL_PICK_SOURCE_KEY) || "";
    } catch (e) {
      return "";
    }
  }

  function mailWriteCampPickSource(tag) {
    mailCampPickFromTag = (tag || "").trim();
    try {
      if (mailCampPickFromTag) sessionStorage.setItem(MAIL_PICK_SOURCE_KEY, mailCampPickFromTag);
      else sessionStorage.removeItem(MAIL_PICK_SOURCE_KEY);
    } catch (e) { /* ignore */ }
  }

  function mailUpdateCampSelectedHint() {
    var hint = document.getElementById("mail-camp-selected-hint");
    if (!hint) return;
    var ids = mailReadCampSelectedIds();
    hint.textContent = ids.length
      ? (fmtNum(ids.length) + " kontak kampanya için hazır (Mail Rehber seçimi).")
      : "Mail Rehber’de kişi seçip «Seçilileri kampanyaya» de — veya burada bekleyen seçim yok.";
  }

  function mailSyncCampPickHint() {
    var hint = document.getElementById("mail-camp-pick-hint");
    if (!hint) return;
    var ids = mailReadCampSelectedIds();
    var tags = typeof mailCampSelectedTags === "function" ? mailCampSelectedTags() : [];
    var src = mailCampPickFromTag || mailReadCampPickSource();
    if (!ids.length) {
      hint.textContent = tags.length
        ? ("Manuel seçim yok — işaretli " + tags.length + " etiketin tamamı gider.")
        : "Henüz manuel seçim yok — yalnız işaretli etiketlerin tamamı gider.";
      return;
    }
    var parts = [fmtNum(ids.length) + " kişi"];
    if (src) parts[0] += " («" + src + "» içinden)";
    if (tags.length) {
      parts.push("tam etiket: " + tags.join(" · "));
      hint.textContent = parts.join(" + ") + " → birleşim gönderilir.";
    } else {
      hint.textContent = parts[0] + " — tam etiket işaretlemezsen yalnız bunlar gider.";
    }
  }

  function mailFillCampPickSource() {
    var sel = document.getElementById("mail-camp-pick-source");
    if (!sel) return;
    var prev = sel.value || mailReadCampPickSource() || "";
    var list = mailTagNameList();
    sel.innerHTML = '<option value="">— seç —</option>' + list.map(function (name) {
      return '<option value="' + esc(name) + '">' + esc(name) + "</option>";
    }).join("");
    if (prev) sel.value = prev;
  }

  function mailUncheckCampTag(tagName) {
    var box = document.getElementById("mail-camp-tag-list");
    if (!box || !tagName) return;
    box.querySelectorAll('input[type="checkbox"]').forEach(function (el) {
      if (el.value === tagName) el.checked = false;
    });
    if (typeof mailSyncCampTagHidden === "function") mailSyncCampTagHidden();
  }

  function mailCampRecipientMode() {
    var el = document.querySelector('input[name="mail-camp-recipient-mode"]:checked');
    return (el && el.value) || "tag";
  }

  function mailSyncCampRecipientModeUI() {
    var mode = mailCampRecipientMode();
    var tagBox = document.getElementById("mail-camp-mode-tag");
    var selBox = document.getElementById("mail-camp-mode-selected");
    var manBox = document.getElementById("mail-camp-mode-manual");
    if (tagBox) tagBox.hidden = mode !== "tag";
    if (selBox) selBox.hidden = mode !== "selected";
    if (manBox) manBox.hidden = mode !== "manual";
    mailUpdateCampSelectedHint();
  }

  function mailLoadTags() {
    return mailApi("/api/mailing/tags").then(function (res) {
      if (!res || !res.ok) return;
      mailTags = res.data.tags || [];
      mailFillAllTagSelects();
    });
  }

  function mailTagNameList() {
    var names = {};
    (mailTags || []).forEach(function (t) { if (t && t.name) names[t.name] = true; });
    (mailTagCounts || []).forEach(function (t) { if (t && t.name) names[t.name] = true; });
    return Object.keys(names).sort(function (a, b) { return a.localeCompare(b, "tr"); });
  }

  function mailTagCountMap() {
    var countMap = {};
    (mailTags || []).forEach(function (t) {
      if (!t || !t.name) return;
      var n = t.contact_count;
      if (n == null) n = t.count;
      if (n != null && n !== "") countMap[t.name] = Number(n);
    });
    (mailTagCounts || []).forEach(function (t) {
      if (!t || !t.name) return;
      if (t.count != null && t.count !== "") countMap[t.name] = Number(t.count);
    });
    return countMap;
  }

  function mailFillAllTagSelects() {
    var countMap = mailTagCountMap();
    var list = mailTagNameList();
    var optionsWithEmpty = function (emptyLabel) {
      return '<option value="">' + esc(emptyLabel || "Etiket yok") + "</option>" +
        list.map(function (name) {
          var c = countMap[name];
          var label = c == null ? name : (name + " (" + fmtNum(c) + ")");
          return '<option value="' + esc(name) + '">' + esc(label) + "</option>";
        }).join("");
    };
    document.querySelectorAll("select.mail-tag-select").forEach(function (sel) {
      var cur = sel.value;
      var isFilter = sel.id === "mail-contact-tag-filter";
      var emptyLabel = isFilter ? "Tüm etiketler" : "Etiket yok";
      sel.innerHTML = optionsWithEmpty(emptyLabel);
      if (cur) sel.value = cur;
    });
    mailRenderTagPickLists();
    mailFillCampTagSelect();
    mailFillCampPickSource();
    mailFillScrubTagSelect();
    mailRenderTagManageList();
    mailSyncCampPickHint();
  }

  function mailScrubSelectedTags() {
    var box = document.getElementById("mail-scrub-tag-list");
    if (!box) return [];
    return Array.prototype.map.call(
      box.querySelectorAll('input[type="checkbox"]:checked'),
      function (el) { return el.value; }
    ).filter(Boolean);
  }

  function mailSyncScrubTagHidden() {
    var tags = mailScrubSelectedTags();
    var hidden = document.getElementById("mail-scrub-tag");
    if (hidden) hidden.value = tags.join(", ");
    var picked = document.getElementById("mail-scrub-tag-picked");
    if (picked) {
      if (!tags.length) picked.textContent = "Seçim yok = tüm kontaklar";
      else if (tags.length === 1) picked.textContent = "1 etiket: " + tags[0];
      else picked.textContent = tags.length + " etiket (birleşim)";
    }
    var box = document.getElementById("mail-scrub-tag-list");
    if (box) {
      box.querySelectorAll(".mail-camp-tag-item").forEach(function (lab) {
        var inp = lab.querySelector('input[type="checkbox"]');
        lab.classList.toggle("is-checked", !!(inp && inp.checked));
      });
    }
  }

  function mailFillScrubTagSelect() {
    var box = document.getElementById("mail-scrub-tag-list");
    if (!box) return;
    var prev = {};
    mailScrubSelectedTags().forEach(function (t) { prev[t] = true; });
    var countMap = mailTagCountMap();
    var list = mailTagNameList();
    if (!list.length) {
      box.innerHTML = '<span class="muted">Önce etiket oluştur</span>';
      mailSyncScrubTagHidden();
      return;
    }
    box.innerHTML = list.map(function (name) {
      var c = countMap[name];
      var label = c == null ? name : (name + " (" + fmtNum(c) + ")");
      var checked = prev[name] ? " checked" : "";
      return '<label class="mail-camp-tag-item' + (prev[name] ? " is-checked" : "") + '">' +
        '<input type="checkbox" value="' + esc(name) + '"' + checked + "> " +
        "<span>" + esc(label) + "</span></label>";
    }).join("");
    mailSyncScrubTagHidden();
  }

  function mailGetMoveFromTag() {
    return ((document.getElementById("mail-tag-move-from") || {}).value || "").trim();
  }

  function mailGetMoveToTag() {
    var typed = ((document.getElementById("mail-tag-move-to-new") || {}).value || "").trim();
    if (typed) return typed;
    return ((document.getElementById("mail-tag-move-to") || {}).value || "").trim();
  }

  function mailGetMoveScope() {
    var checked = document.querySelector('input[name="mail-tag-scope"]:checked');
    return (checked && checked.value) || "selected";
  }

  function mailUpdateMoveSummary() {
    var sum = document.getElementById("mail-tag-move-summary");
    var fromLabel = document.getElementById("mail-tag-from-label");
    var toLabel = document.getElementById("mail-tag-to-label");
    var fromTag = mailGetMoveFromTag();
    var toTag = mailGetMoveToTag();
    var scope = mailGetMoveScope();
    var selectedCount = document.querySelectorAll(".mail-contact-check:checked").length;
    if (fromLabel) fromLabel.textContent = fromTag || "—";
    if (toLabel) toLabel.textContent = toTag || "—";
    if (!sum) return;
    var who = scope === "all"
      ? (fromTag ? ("«" + fromTag + "» içindeki herkes") : "kaynak etiket seçilmedi")
      : (selectedCount ? (selectedCount + " seçili kişi") : "tabloda henüz kimse işaretli değil");
    if (!fromTag && scope === "all") {
      sum.textContent = "Hazır değil — «Kaynak etiketteki herkes» için soldan kaynak seç.";
      return;
    }
    if (scope === "selected" && !selectedCount) {
      sum.textContent = "Hazır değil — alttaki tabloda kişi işaretle (veya kapsamı «herkes» yap).";
      return;
    }
    if (!toTag && !fromTag) {
      sum.textContent = "Hazır değil — soldan kaynak, sağdan hedef seç.";
      return;
    }
    sum.textContent = "Özet: " + who +
      (fromTag ? (" · kaynak «" + fromTag + "»") : "") +
      (toTag ? (" · hedef «" + toTag + "»") : " · hedef yok");
  }

  function mailRenderTagPickLists() {
    var fromBox = document.getElementById("mail-tag-from-list");
    var toBox = document.getElementById("mail-tag-to-list");
    if (!fromBox && !toBox) return;
    var countMap = mailTagCountMap();
    var list = mailTagNameList();
    var fromCur = mailGetMoveFromTag();
    var toCur = mailGetMoveToTag();
    var emptyHtml = '<span class="muted" style="padding:0.4rem;">Önce etiket oluştur</span>';
    function itemHtml(name, active) {
      var c = countMap[name];
      var count = c == null ? "—" : fmtNum(c);
      return '<button type="button" class="mail-tag-pick-item' + (active ? " is-active" : "") +
        '" data-tag="' + esc(name) + '"><span>' + esc(name) +
        '</span><span class="mail-tag-pick-count">' + count + "</span></button>";
    }
    if (fromBox) {
      fromBox.innerHTML = list.length
        ? list.map(function (n) { return itemHtml(n, fromCur === n); }).join("")
        : emptyHtml;
    }
    if (toBox) {
      toBox.innerHTML = list.length
        ? list.map(function (n) { return itemHtml(n, !((document.getElementById("mail-tag-move-to-new") || {}).value || "").trim() && toCur === n); }).join("")
        : emptyHtml;
    }
    mailUpdateMoveSummary();
  }

  function mailRenderTagManageList() {
    var box = document.getElementById("mail-tag-manage-list");
    if (!box) return;
    var countMap = mailTagCountMap();
    var list = mailTagNameList();
    if (!list.length) {
      box.innerHTML = '<span class="hint">Henüz etiket yok</span>';
      return;
    }
    box.innerHTML = list.map(function (name) {
      var c = countMap[name];
      if (c == null) c = 0;
      var empty = Number(c) === 0;
      return '<span class="mail-tag-manage-item' + (empty ? " is-empty" : "") + '">' +
        '<button type="button" class="mail-tag-open-btn" data-tag="' + esc(name) + '" data-count="' + c + '" title="Kontakları aç">' +
        esc(name) + '</button>' +
        '<span class="mail-tag-manage-count">' + fmtNum(c) + "</span>" +
        '<button type="button" class="mail-tag-delete-btn" data-tag="' + esc(name) + '" data-count="' + c + '" title="Etiketi sil">×</button>' +
        "</span>";
    }).join("");
  }

  // ── Etiket / kampanya kontak seçici ─────────────────────────────────────
  var mailPickerState = {
    mode: "manage", // manage | campaign
    tags: [],
    offset: 0,
    limit: 200,
    hasMore: false,
    selected: {}, // id -> true
    loading: false,
    q: ""
  };

  function mailPickerSelectedIds() {
    return Object.keys(mailPickerState.selected)
      .filter(function (k) { return mailPickerState.selected[k]; })
      .map(Number)
      .filter(function (n) { return n > 0; });
  }

  function mailPickerUpdateSelectedCount() {
    var el = document.getElementById("mail-picker-selected-count");
    if (el) el.textContent = "Seçili: " + fmtNum(mailPickerSelectedIds().length);
  }

  function mailCloseContactPicker() {
    var modal = document.getElementById("mail-contact-picker-modal");
    if (modal) modal.classList.remove("open");
  }

  function mailOpenContactPicker(opts) {
    opts = opts || {};
    mailPickerState.mode = opts.mode || "manage";
    mailPickerState.tags = (opts.tags || []).filter(Boolean);
    mailPickerState.offset = 0;
    mailPickerState.selected = {};
    mailPickerState.q = "";
    var qEl = document.getElementById("mail-picker-q");
    if (qEl) qEl.value = "";
    var title = document.getElementById("mail-picker-title");
    if (title) {
      title.textContent = mailPickerState.mode === "campaign"
        ? ("Kampanya seçimi — " + (mailPickerState.tags.join(" · ") || "etiketler"))
        : ("Etiket kontakları — " + (mailPickerState.tags[0] || ""));
    }
    var delBtn = document.getElementById("mail-picker-delete");
    var delTagBtn = document.getElementById("mail-picker-delete-tag");
    var applyBtn = document.getElementById("mail-picker-apply");
    var useAllBtn = document.getElementById("mail-picker-use-all-tags");
    if (delBtn) delBtn.hidden = mailPickerState.mode !== "manage";
    if (delTagBtn) delTagBtn.hidden = !(mailPickerState.mode === "manage" && mailPickerState.tags.length === 1);
    if (applyBtn) applyBtn.hidden = mailPickerState.mode !== "campaign";
    if (useAllBtn) useAllBtn.hidden = mailPickerState.mode !== "campaign";
    var modal = document.getElementById("mail-contact-picker-modal");
    if (modal) modal.classList.add("open");
    mailPickerUpdateSelectedCount();
    mailPickerLoad({ reset: true });
  }

  function mailPickerLoad(opts) {
    opts = opts || {};
    if (mailPickerState.loading) return Promise.resolve();
    if (opts.reset) mailPickerState.offset = 0;
    mailPickerState.loading = true;
    var tbody = document.getElementById("mail-picker-table");
    var meta = document.getElementById("mail-picker-meta");
    if (tbody && opts.reset) tbody.innerHTML = '<tr><td colspan="5" class="empty">Yükleniyor…</td></tr>';
    var url = "/api/mailing/contacts?limit=" + mailPickerState.limit + "&offset=" + mailPickerState.offset;
    if (mailPickerState.tags.length === 1) {
      url += "&tag=" + encodeURIComponent(mailPickerState.tags[0]);
    } else if (mailPickerState.tags.length > 1) {
      url += "&tags=" + encodeURIComponent(mailPickerState.tags.join(","));
    }
    if (mailPickerState.q) url += "&q=" + encodeURIComponent(mailPickerState.q);
    return mailApi(url, { timeoutMs: 60000 }).then(function (res) {
      mailPickerState.loading = false;
      if (!tbody) return;
      if (!res || !res.ok) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty">' +
          esc((res && res.data && res.data.error) || "Yüklenemedi") + "</td></tr>";
        return;
      }
      var rows = res.data.contacts || [];
      mailPickerState.hasMore = !!res.data.has_more;
      var total = res.data.total;
      var approx = res.data.total_approx;
      if (meta) {
        meta.textContent =
          (mailPickerState.tags.length ? ("Etiket: " + mailPickerState.tags.join(" · ") + " · ") : "") +
          "Gösterilen " + fmtNum(mailPickerState.offset + rows.length) +
          (total != null ? (" / " + fmtNum(total) + (approx ? "+" : "")) : "") +
          (mailPickerState.q ? (" · arama: " + mailPickerState.q) : "");
      }
      var moreBtn = document.getElementById("mail-picker-more");
      if (moreBtn) moreBtn.disabled = !mailPickerState.hasMore;
      if (!rows.length && opts.reset) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty">Kontak yok</td></tr>';
        return;
      }
      var html = rows.map(function (c) {
        var checked = mailPickerState.selected[String(c.id)] ? " checked" : "";
        var tags = (c.tags || []).slice(0, 4).map(function (t) {
          return '<span class="acc-chip"><span class="acc-chip-text">' + esc(t) + "</span></span>";
        }).join(" ");
        return "<tr>" +
          '<td><input type="checkbox" class="mail-picker-check" value="' + c.id + '"' + checked + "></td>" +
          "<td>" + esc(c.email) + (c.unsubscribed ? ' <span class="muted">(unsub)</span>' : "") + "</td>" +
          "<td>" + esc(c.name || "—") + "</td>" +
          "<td>" + esc(c.verify_status || "—") + "</td>" +
          "<td>" + (tags || "—") + "</td></tr>";
      }).join("");
      if (opts.reset) tbody.innerHTML = html;
      else tbody.insertAdjacentHTML("beforeend", html);
      mailPickerState.offset += rows.length;
    });
  }

  function mailPickerBindUi() {
    bindClick("mail-picker-close", mailCloseContactPicker);
    var modal = document.getElementById("mail-contact-picker-modal");
    if (modal) {
      modal.addEventListener("click", function (e) {
        if (e.target === modal) mailCloseContactPicker();
      });
    }
    bindClick("mail-picker-search", function () {
      mailPickerState.q = ((document.getElementById("mail-picker-q") || {}).value || "").trim();
      mailPickerLoad({ reset: true });
    });
    var qEl = document.getElementById("mail-picker-q");
    if (qEl) {
      qEl.addEventListener("keydown", function (e) {
        if (e.key === "Enter") {
          e.preventDefault();
          mailPickerState.q = (qEl.value || "").trim();
          mailPickerLoad({ reset: true });
        }
      });
    }
    bindClick("mail-picker-more", function () {
      if (mailPickerState.hasMore) mailPickerLoad({ reset: false });
    });
    bindClick("mail-picker-select-page", function () {
      document.querySelectorAll(".mail-picker-check").forEach(function (el) {
        el.checked = true;
        mailPickerState.selected[String(el.value)] = true;
      });
      mailPickerUpdateSelectedCount();
    });
    bindClick("mail-picker-clear", function () {
      mailPickerState.selected = {};
      document.querySelectorAll(".mail-picker-check").forEach(function (el) { el.checked = false; });
      mailPickerUpdateSelectedCount();
    });
    var tbody = document.getElementById("mail-picker-table");
    if (tbody) {
      tbody.addEventListener("change", function (e) {
        var el = e.target;
        if (!el || !el.classList || !el.classList.contains("mail-picker-check")) return;
        if (el.checked) mailPickerState.selected[String(el.value)] = true;
        else delete mailPickerState.selected[String(el.value)];
        mailPickerUpdateSelectedCount();
      });
    }
    bindClick("mail-picker-delete", function () {
      var ids = mailPickerSelectedIds();
      if (!ids.length) {
        mailToast("Önce kontak seç");
        return;
      }
      if (!confirm(fmtNum(ids.length) + " kontak rehberden silinsin mi?")) return;
      var delBtn = document.getElementById("mail-picker-delete");
      if (delBtn) delBtn.disabled = true;
      mailToast("Siliniyor…");
      mailApi("/api/mailing/contacts/bulk-delete", {
        method: "POST",
        body: { contact_ids: ids },
        timeoutMs: 180000
      }).then(function (res) {
        if (delBtn) delBtn.disabled = false;
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Silinemedi");
          return;
        }
        mailToast(res.data.message || "Silindi");
        ids.forEach(function (id) { delete mailPickerState.selected[String(id)]; });
        mailPickerUpdateSelectedCount();
        mailLoadContactStats();
        mailLoadContacts();
        mailPickerLoad({ reset: true });
      });
    });
    bindClick("mail-picker-delete-tag", function () {
      var tag = mailPickerState.tags[0];
      if (!tag) return;
      var typed = prompt(
        "«" + tag + "» etiketindeki TÜM kontaklar silinecek.\nOnay için etiket adını aynen yaz:\n\n" + tag
      );
      if (typed == null) {
        mailToast("Onay iptal");
        return;
      }
      if (String(typed).trim() !== tag) {
        mailToast("Etiket adı uyuşmadı — aynen yaz: " + tag);
        return;
      }
      var delTagBtn = document.getElementById("mail-picker-delete-tag");
      if (delTagBtn) delTagBtn.disabled = true;
      mailToast("Etiketteki kontaklar siliniyor… bu biraz sürebilir");
      mailApi("/api/mailing/contacts/bulk-delete", {
        method: "POST",
        body: { tag: tag, confirm_tag: tag, limit: 20000 },
        timeoutMs: 300000
      }).then(function (res) {
        if (delTagBtn) delTagBtn.disabled = false;
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Silinemedi");
          return;
        }
        mailToast(res.data.message || "Silindi");
        mailCloseContactPicker();
        mailLoadContactStats();
        mailLoadContacts();
        mailLoadTags();
      });
    });
    bindClick("mail-picker-apply", function () {
      var ids = mailPickerSelectedIds();
      if (!ids.length) {
        mailToast("Önce listeden kişi seç — veya «Etiketteki herkese gönder»");
        return;
      }
      var src = mailCampPickFromTag || mailReadCampPickSource() || (mailPickerState.tags && mailPickerState.tags[0]) || "";
      mailWriteCampPickSource(src);
      mailWriteCampSelectedIds(ids);
      // Etiket modunda kal — kısmi seçilen etiketi tam listeden çıkar
      var modeTag = document.querySelector('input[name="mail-camp-recipient-mode"][value="tag"]');
      if (modeTag) {
        modeTag.checked = true;
        mailSyncCampRecipientModeUI();
      }
      if (src) mailUncheckCampTag(src);
      mailSyncCampPickHint();
      mailToast(
        fmtNum(ids.length) + " kişi eklendi" +
        (src ? (" («" + src + "»)") : "") +
        " · tam göndermek istediğin etiketleri işaretli bırak"
      );
      mailCloseContactPicker();
    });
    bindClick("mail-picker-use-all-tags", function () {
      var modeTag = document.querySelector('input[name="mail-camp-recipient-mode"][value="tag"]');
      if (modeTag) {
        modeTag.checked = true;
        mailSyncCampRecipientModeUI();
      }
      mailWriteCampSelectedIds([]);
      mailWriteCampPickSource("");
      mailSyncCampPickHint();
      mailToast("Etiket birleşimindeki herkese gönderilecek");
      mailCloseContactPicker();
    });
    bindClick("mail-camp-open-picker", function () {
      var srcEl = document.getElementById("mail-camp-pick-source");
      var src = ((srcEl && srcEl.value) || "").trim();
      if (!src) {
        mailToast("Önce «İçinden kişi seçeceğin etiket»i seç (örn. Makro Test)");
        return;
      }
      mailWriteCampPickSource(src);
      // Tam göndermek için diğer etiketler işaretli kalsın; picker yalnız kaynak etiketten açılır
      mailOpenContactPicker({ mode: "campaign", tags: [src] });
    });
    bindClick("mail-camp-use-all-tags", function () {
      var tags = mailCampSelectedTags();
      if (!tags.length) {
        mailToast("Önce etiket seç");
        return;
      }
      var modeTag = document.querySelector('input[name="mail-camp-recipient-mode"][value="tag"]');
      if (modeTag) {
        modeTag.checked = true;
        mailSyncCampRecipientModeUI();
      }
      mailWriteCampSelectedIds([]);
      mailWriteCampPickSource("");
      mailSyncCampPickHint();
      mailToast("İşaretli etiketlerin hepsine: " + tags.join(" · "));
    });
    bindClick("mail-camp-clear-picks", function () {
      mailWriteCampSelectedIds([]);
      mailWriteCampPickSource("");
      var srcEl = document.getElementById("mail-camp-pick-source");
      if (srcEl) srcEl.value = "";
      mailSyncCampPickHint();
      mailToast("Manuel seçim temizlendi");
    });
  }

  function mailRenderTagFilterOptions() {
    mailFillAllTagSelects();
  }

  function mailRenderTagStats(byTag, opts) {
    opts = opts || {};
    mailTagCounts = byTag || [];
    var pending = {};
    (opts.pendingRecount || []).forEach(function (n) { pending[n] = true; });
    var wrap = document.getElementById("mail-crm-tag-stats");
    var list = document.getElementById("mail-crm-tag-stats-list");
    var kpiGrid = document.getElementById("mail-crm-tag-kpi-grid");
    var filterEl = document.getElementById("mail-contact-tag-filter");
    var keepFilter = filterEl ? filterEl.value : "";
    mailRenderTagFilterOptions();
    if (filterEl && keepFilter) filterEl.value = keepFilter;
    var active = (document.getElementById("mail-contact-tag-filter") || {}).value || "";

    if (kpiGrid) {
      if (!mailTagCounts.length) {
        kpiGrid.hidden = true;
        kpiGrid.innerHTML = "";
      } else {
        kpiGrid.hidden = false;
        kpiGrid.innerHTML = mailTagCounts.map(function (t, idx) {
          var isActive = active && active === t.name;
          var isPending = !!pending[t.name] && !(t.count > 0);
          var countLabel = isPending ? "…" : fmtNum(t.count);
          return '<button type="button" class="mail-tag-kpi' +
            (isActive ? " is-active" : "") +
            (isPending ? " is-pending" : "") +
            '" data-accent="' + (idx % 6) +
            '" data-mail-tag-filter="' + esc(t.name) +
            '" title="Bu etikete göre filtrele">' +
            '<div class="mail-tag-kpi-val">' + countLabel + "</div>" +
            '<div class="mail-tag-kpi-lbl">' + esc(t.name) + "</div>" +
            '<div class="mail-tag-kpi-sub">kayıtlı mail</div>' +
            "</button>";
        }).join("");
      }
    }

    if (!wrap || !list) return;
    if (!mailTagCounts.length) {
      wrap.hidden = true;
      list.innerHTML = "";
      return;
    }
    wrap.hidden = false;
    list.innerHTML = mailTagCounts.map(function (t) {
      var isActive = active && active === t.name;
      var isPending = !!pending[t.name] && !(t.count > 0);
      return '<button type="button" class="mail-tag-stat' + (isActive ? " is-active" : "") + '" data-mail-tag-filter="' + esc(t.name) + '" title="Bu etikete göre filtrele">' +
        '<span class="mail-tag-stat-name">' + esc(t.name) + "</span>" +
        '<span class="mail-tag-stat-count">' + (isPending ? "…" : fmtNum(t.count)) + "</span>" +
        "</button>";
    }).join("");
  }

  var mailTagRecountTimer = null;
  var _mailContactStatsRefreshInFlight = null;
  function mailLoadContactStats(opts) {
    opts = opts || {};
    // refresh=1 milyonlarca satırda tam etiket recount tetikler (5dk timeout) —
    // çift tıklama iki eşzamanlı ağır tarama başlatıyordu; devam eden bir
    // refresh varsa onun promise'ini paylaş.
    if (opts.refresh && _mailContactStatsRefreshInFlight) {
      return _mailContactStatsRefreshInFlight;
    }
    var parts = [];
    if (opts.refresh) parts.push("refresh=1");
    if (opts.syncTags) parts.push("sync_tags=1");
    var qs = parts.length ? ("?" + parts.join("&")) : "";
    var timeout = opts.refresh ? 300000 : 20000;
    setText("mail-crm-stat-total", "…");
    var p = mailApi("/api/mailing/contacts/stats" + qs, { timeoutMs: timeout }).then(function (res) {
      if (!res || !res.ok) {
        setText("mail-crm-stat-total", "—");
        return;
      }
      var s = res.data || {};
      setText("mail-crm-stat-total", fmtNum(s.total));
      setText("mail-crm-stat-mailed", fmtNum(s.mailed));
      setText("mail-crm-stat-never", fmtNum(s.never_mailed));
      mailRenderTagStats(s.by_tag || [], { pendingRecount: [] });
      mailFillCampTagSelect();
      // Tag listesini her stats çağrısında yeniden çekme — gereksiz DB yükü
      if (opts.refresh || opts.syncTags) mailLoadTags();
      // Otomatik recount poll kaldırıldı: milyonlarca satırda paneli kitler.
      // Etiket sayılarını yenilemek için Mail Rehber "Yenile" (refresh=1) kullanılır.
      if (mailTagRecountTimer) { clearTimeout(mailTagRecountTimer); mailTagRecountTimer = null; }
    });
    if (opts.refresh) {
      _mailContactStatsRefreshInFlight = p.finally(function () {
        _mailContactStatsRefreshInFlight = null;
      });
      return _mailContactStatsRefreshInFlight;
    }
    return p;
  }

  var mailContactsPageTotal = 0;
  var mailContactsFilterTotal = 0;

  function mailUpdateContactSelectionCount() {
    var selected = document.querySelectorAll(".mail-contact-check:checked").length;
    var page = document.querySelectorAll(".mail-contact-check").length;
    setText("mail-contacts-selected", fmtNum(selected));
    setText("mail-contacts-page", fmtNum(page || mailContactsPageTotal));
    setText("mail-contacts-total", fmtNum(mailContactsFilterTotal));
    mailUpdateMoveSummary();
  }

  function mailLoadContacts() {
    var q = (document.getElementById("mail-contact-q") || {}).value || "";
    var tag = (document.getElementById("mail-contact-tag-filter") || {}).value || "";
    var url = "/api/mailing/contacts?limit=500";
    if (q) url += "&q=" + encodeURIComponent(q);
    if (tag) url += "&tag=" + encodeURIComponent(tag);
    // 3M + etiket filtresi: COUNT kaldırıldı ama SELECT yine sürebilir
    return mailApi(url, { timeoutMs: 60000 }).then(function (res) {
      var tbody = document.getElementById("mail-contacts-table");
      if (!tbody) return;
      if (!res || !res.ok) {
        tbody.innerHTML = '<tr><td colspan="7" class="empty">Yüklenemedi</td></tr>';
        mailContactsPageTotal = 0;
        mailContactsFilterTotal = 0;
        mailUpdateContactSelectionCount();
        return;
      }
      var rows = res.data.contacts || [];
      mailContactsPageTotal = rows.length;
      mailContactsFilterTotal = Number(res.data.total != null ? res.data.total : rows.length) || 0;
      // Sayfada görünen etiketleri select listesine ekle (registry gecikmesi)
      var harvested = false;
      rows.forEach(function (c) {
        (c.tags || []).forEach(function (t) {
          if (!t) return;
          var found = (mailTagCounts || []).some(function (x) { return x && x.name === t; });
          if (!found) {
            mailTagCounts = (mailTagCounts || []).concat([{ name: t, count: null }]);
            harvested = true;
          }
        });
      });
      if (harvested) mailFillAllTagSelects();
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="7" class="empty">Kontak yok</td></tr>';
        mailUpdateContactSelectionCount();
        return;
      }
      tbody.innerHTML = rows.map(function (c) {
        var tags = (c.tags || []).map(function (t) {
          return '<span class="acc-chip"><span class="acc-chip-text">' + esc(t) + "</span></span>";
        }).join(" ");
        var vs = (c.verify_status || "").trim();
        var vd = (c.verify_detail || "").trim();
        var vLabel = vs ? esc(vs) : "—";
        if (vd) vLabel = '<span title="' + esc(vd) + '">' + vLabel + "</span>";
        return "<tr>" +
          '<td><input type="checkbox" class="mail-contact-check" value="' + c.id + '"></td>' +
          "<td>" + esc(c.email) + (c.unsubscribed ? ' <span class="muted">(unsub)</span>' : "") + "</td>" +
          "<td>" + esc(c.name) + "</td>" +
          "<td>" + vLabel + "</td>" +
          "<td>" + (tags || "—") + "</td>" +
          "<td>" + esc(c.source) + "</td>" +
          '<td style="white-space:nowrap;display:flex;gap:0.3rem;">' +
            mmIconBtn("mail-edit-contact", "Düzenle", "edit", 'data-id="' + c.id + '"') + " " +
            mmIconBtn("mail-del-contact btn-danger", "Sil", "trash", 'data-id="' + c.id + '"') +
          "</td></tr>";
      }).join("");
      mailUpdateContactSelectionCount();
    });
  }

  function mailResetContactForm() {
    var form = document.getElementById("mail-contact-form");
    if (form) form.reset();
    var idEl = document.getElementById("mail-c-id");
    if (idEl) idEl.value = "";
    var life = document.getElementById("mail-c-lifecycle");
    if (life) life.value = "lead";
    mailCloseContactModal();
  }

  function mailOpenContactModal() {
    var overlay = document.getElementById("mail-contact-edit-overlay");
    if (overlay) overlay.hidden = false;
  }

  function mailCloseContactModal() {
    var overlay = document.getElementById("mail-contact-edit-overlay");
    if (overlay) overlay.hidden = true;
  }

  function mailCollectContactFormBody() {
    var tagSelect = ((document.getElementById("mail-c-tags") || {}).value || "").trim();
    var tagText = ((document.getElementById("mail-c-tags-text") || {}).value || "").trim();
    var tags = [];
    if (tagText) {
      tagText.split(/[,;]+/).forEach(function (t) {
        t = (t || "").trim();
        if (t && tags.indexOf(t) < 0) tags.push(t);
      });
    }
    if (tagSelect && tags.indexOf(tagSelect) < 0) tags.push(tagSelect);
    return {
      email: (document.getElementById("mail-c-email").value || "").trim(),
      name: (document.getElementById("mail-c-name").value || "").trim(),
      phone: (document.getElementById("mail-c-phone").value || "").trim(),
      tags: tags,
      source: (document.getElementById("mail-c-source").value || "").trim() || "manual",
      notes: (document.getElementById("mail-c-notes").value || "").trim(),
      unsubscribed: !!(document.getElementById("mail-c-unsub") || {}).checked,
      verify_status: (document.getElementById("mail-c-verify") || {}).value || "",
      lifecycle: (document.getElementById("mail-c-lifecycle") || {}).value || "lead",
      crm_owner: (document.getElementById("mail-c-owner") || {}).value || ""
    };
  }

  function mailFillContactForm(c) {
    if (!c) return;
    document.getElementById("mail-c-id").value = c.id || "";
    document.getElementById("mail-c-email").value = c.email || "";
    document.getElementById("mail-c-name").value = c.name || "";
    document.getElementById("mail-c-phone").value = c.phone || "";
    document.getElementById("mail-c-tags-text").value = (c.tags || []).join(", ");
    document.getElementById("mail-c-tags").value = "";
    document.getElementById("mail-c-source").value = c.source || "manual";
    document.getElementById("mail-c-notes").value = c.notes || "";
    document.getElementById("mail-c-unsub").checked = !!c.unsubscribed;
    var verify = document.getElementById("mail-c-verify");
    if (verify) verify.value = c.verify_status || "";
    var life = document.getElementById("mail-c-lifecycle");
    if (life) life.value = c.lifecycle || "lead";
    var owner = document.getElementById("mail-c-owner");
    if (owner) owner.value = c.crm_owner || "";
    setText("mail-contact-form-title", "Kontak düzenle #" + c.id);
    var sub = document.getElementById("mail-contact-form-sub");
    if (sub) sub.textContent = "Düzenleme modu — kaydetince güncellenir";
    mailOpenContactModal();
  }

  function mailEditContact(id) {
    mailApi("/api/mailing/contacts/" + id).then(function (res) {
      if (!res || !res.ok) {
        mailToast((res && res.data && res.data.error) || "Kontak yüklenemedi");
        return;
      }
      mailFillContactForm(res.data.contact);
    });
  }

  function mailScrubStatusText(j) {
    if (!j) return "—";
    var parts = [
      (j.processed || 0) + "/" + (j.total || "?"),
      "valid " + (j.valid_count || 0),
      "invalid " + (j.invalid_count || 0),
      "unknown " + (j.unknown_count || 0),
      "catch-all " + (j.catch_all_count || 0),
      "disp " + (j.disposable_count || 0),
      "role " + (j.role_count || 0),
      "suppressed " + (j.suppressed_count || 0)
    ];
    if (j.skipped_count) parts.push("skip " + j.skipped_count);
    var line = (j.status || "") + " · " + parts.join(" · ");
    if (j.status === "pending") line += " · başlıyor…";
    if (j.error) line += " · " + String(j.error).slice(0, 180);
    return line;
  }

  function mailScrubIsActive(j) {
    if (!j) return false;
    var st = j.status || "";
    return st === "pending" || st === "running" || st === "cancelling";
  }

  function mailApplyScrubUi(j) {
    var prog = document.getElementById("mail-scrub-progress");
    var bar = document.getElementById("mail-scrub-progress-bar");
    var statusEl = document.getElementById("mail-scrub-status");
    var cancelBtn = document.getElementById("mail-scrub-cancel");
    var resumeBtn = document.getElementById("mail-scrub-resume");
    var banner = document.getElementById("mm-scrub-banner");
    var bannerText = document.getElementById("mm-scrub-banner-text");
    var active = mailScrubIsActive(j);
    var resumable = !!(j && (j.status === "cancelled" || j.status === "error") && Number(j.processed || 0) > 0 && Number(j.processed || 0) < Number(j.total || 0));
    if (cancelBtn) cancelBtn.hidden = !active;
    if (resumeBtn) {
      resumeBtn.hidden = !resumable;
      if (resumable) resumeBtn.setAttribute("data-id", String(j.id));
    }
    if (banner) banner.hidden = !active;
    if (!j) {
      if (prog) prog.hidden = true;
      if (bar) bar.style.width = "0%";
      if (statusEl) statusEl.textContent = "Hazır — SMTP kapalıysa daha hızlı biter. Listeyi temizle’ye bas.";
      try { localStorage.removeItem("mm_scrub_job_id"); } catch (e) { /* ignore */ }
      return;
    }
    // Bitmiş / iptal — paneli GİZLEME; operatör ne olduğunu görsün
    if (!active) {
      if (prog) prog.hidden = false;
      var pctDone = j.total ? Math.min(100, Math.round(100 * (j.processed || 0) / j.total)) : 0;
      if (bar) {
        bar.style.width = pctDone + "%";
        bar.style.background = j.status === "done" ? "var(--green,#22c55e)" : "var(--rose,#f43f5e)";
      }
      if (statusEl) {
        var stLabel = j.status === "cancelled" ? "İPTAL" : (j.status === "error" ? "HATA" : (j.status || ""));
        statusEl.textContent = stLabel + " · #" + j.id + " · " + mailScrubStatusText(j) +
          (resumable ? " — «Kaldığı yerden devam» ile sürdürebilirsin." : " — Yeniden başlatmak için Listeyi temizle.");
      }
      if (banner && (j.status === "cancelled" || j.status === "error")) {
        banner.hidden = false;
        if (bannerText) {
          bannerText.textContent = "Son temizlik #" + j.id + " " +
            (j.status === "cancelled" ? "iptal edildi" : "hata verdi") +
            " · " + (j.processed || 0) + "/" + (j.total || "?") +
            (resumable ? " · devam ettirilebilir" : "");
        }
      }
      try { localStorage.removeItem("mm_scrub_job_id"); } catch (e) { /* ignore */ }
      return;
    }
    if (prog) prog.hidden = false;
    if (bar) bar.style.background = "var(--green,#22c55e)";
    var pct = j.total ? Math.min(100, Math.round(100 * (j.processed || 0) / j.total)) : 0;
    if (bar) bar.style.width = pct + "%";
    var line = mailScrubStatusText(j);
    if (j.status === "cancelling") line = "İptal ediliyor… · " + line;
    if (statusEl) statusEl.textContent = "#" + j.id + " · " + line;
    if (bannerText) bannerText.textContent = "Liste temizliği çalışıyor #" + j.id + " · " + (j.processed || 0) + "/" + (j.total || "?");
    try { localStorage.setItem("mm_scrub_job_id", String(j.id)); } catch (e) { /* ignore */ }
  }

  function mailPollScrubJob(jobId) {
    mailScrubJobId = jobId;
    if (mailScrubPollTimer) { clearTimeout(mailScrubPollTimer); mailScrubPollTimer = null; }
    function poll() {
      mailApi("/api/mailing/contacts/scrub/status/" + jobId, { timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok || !res.data.job) {
          mailScrubPollTimer = setTimeout(poll, 2500);
          return;
        }
        var j = res.data.job;
        mailApplyScrubUi(j);
        if (j.status === "done" || j.status === "error" || j.status === "cancelled") {
          mailScrubJobId = null;
          if (j.status === "done") mailToast("Liste temizliği bitti");
          else if (j.status === "error") mailToast(j.error || "Temizlik hatası");
          else if (j.status === "cancelled") mailToast("Liste temizliği iptal edildi");
          // Son durumu 8 sn panoda bırak, banner kapanır (active değil)
          setTimeout(function () {
            var ban = document.getElementById("mm-scrub-banner");
            if (ban) ban.hidden = true;
          }, 50);
          if (mailActiveTab === "crm") {
            mailLoadContacts();
            mailLoadTags();
          }
          return;
        }
        mailScrubPollTimer = setTimeout(poll, 1500);
      });
    }
    poll();
  }

  function mailResumeScrubIfActive() {
    return mailApi("/api/mailing/contacts/scrub/latest", { timeoutMs: 30000 }).then(function (res) {
      var j = res && res.ok ? res.data.job : null;
      if (!j) {
        // localStorage'daki id ile dene
        var saved = null;
        try { saved = localStorage.getItem("mm_scrub_job_id"); } catch (e) { /* ignore */ }
        if (!saved) {
          mailApplyScrubUi(null);
          return;
        }
        return mailApi("/api/mailing/contacts/scrub/status/" + saved, { timeoutMs: 30000 }).then(function (r2) {
          var j2 = r2 && r2.ok ? r2.data.job : null;
          if (mailScrubIsActive(j2)) {
            mailApplyScrubUi(j2);
            if (!mailScrubJobId || Number(mailScrubJobId) !== Number(j2.id)) mailPollScrubJob(j2.id);
          } else {
            mailApplyScrubUi(j2 || null);
          }
        });
      }
      mailApplyScrubUi(j);
      if (mailScrubIsActive(j)) {
        if (!mailScrubJobId || Number(mailScrubJobId) !== Number(j.id)) {
          mailPollScrubJob(j.id);
        }
      }
    });
  }

  function mailStartScrub(opts) {
    opts = opts || {};
    var body = {};
    var scopeLabel = "tüm kontaklar";
    if (opts.contact_ids && opts.contact_ids.length) {
      body.contact_ids = opts.contact_ids;
      scopeLabel = opts.contact_ids.length + " seçili kontak";
    } else {
      var tags = mailScrubSelectedTags();
      body.tag_filter = tags.join(", ");
      body.tag_filters = tags;
      if (tags.length === 1) scopeLabel = "etiket: " + tags[0];
      else if (tags.length > 1) scopeLabel = tags.length + " etiket birleşimi (" + tags.join(", ") + ")";
    }
    if (!confirm("Liste temizliği başlasın mı?\nKapsam: " + scopeLabel)) return;
    function doStart() {
      return mailApi("/api/mailing/contacts/scrub/start", { method: "POST", body: body, timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok) {
          var err = (res && res.data && res.data.error) || "Başlatılamadı";
          if (res && res.status === 409) {
            if (confirm(err + "\n\nTakılı işi zorla iptal edip yeniden başlatalım mı?")) {
              return mailApi("/api/mailing/contacts/scrub/force-reset", { method: "POST", timeoutMs: 30000 })
                .then(function () { return doStart(); });
            }
          }
          mailToast(err);
          return;
        }
        mailToast("Temizlik başladı #" + res.data.job.id);
        mailPollScrubJob(res.data.job.id);
      });
    }
    doStart();
  }

  function mailPollImportJob(jobId, onSettled, fileLabel) {
    var progBox = document.getElementById("mail-bulk-progress");
    var progBar = document.getElementById("mail-bulk-progress-bar");
    var progText = document.getElementById("mail-bulk-progress-text");
    var cancelBtn = document.getElementById("mail-bulk-cancel");
    var prefix = fileLabel ? (fileLabel + " — ") : "";
    var failedPolls = 0;
    if (mailImportPollTimer) { clearTimeout(mailImportPollTimer); mailImportPollTimer = null; }
    function settle() {
      if (cancelBtn) cancelBtn.hidden = true;
      if (typeof onSettled === "function") onSettled();
      mailFetchImportHistoryOnly();
    }
    function poll() {
      mailApi("/api/mailing/contacts/import/status/" + jobId, { timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok || !res.data.job) {
          failedPolls++;
          if (failedPolls >= 10) {
            mailBulkSetError("Durum bilgisi alınamıyor (bağlantı sorunu). Sayfayı yenileyip tekrar dene.", fileLabel, jobId);
            settle();
            return;
          }
          if (progText) progText.textContent = prefix + "Durum alınamadı, tekrar deneniyor… (" + failedPolls + "/10)";
          mailSetImportDashboard({
            phase: "processing",
            title: fileLabel || "İçe aktarma",
            sub: "Sunucudan durum alınamadı, tekrar deneniyor…",
            showProgress: true
          });
          mailImportPollTimer = setTimeout(poll, 3000);
          return;
        }
        failedPolls = 0;
        var j = res.data.job;
        var hasTotal = j.total_rows > 0;
        var pct = hasTotal ? Math.min(100, Math.round((j.processed_rows / j.total_rows) * 100)) : 0;
        mailShowImportDashboard(true);
        if (progBox) progBox.hidden = false;
        if (progBar) {
          mailBulkResetBar();
          if (hasTotal) progBar.style.width = pct + "%";
          else if (j.processed_rows > 0) progBar.style.width = "35%";
          else progBar.style.width = "12%";
        }
        if (j.status === "cancelling") {
          if (progText) progText.textContent = prefix + "İptal ediliyor…";
          mailSetImportDashboard({
            phase: "processing",
            title: fileLabel || j.filename || "İçe aktarma",
            sub: "İptal isteği işleniyor…",
            showProgress: true
          });
          mailImportPollTimer = setTimeout(poll, 1500);
          return;
        }
        if (progText) {
          var progressLine = hasTotal
            ? "%" + pct + " · " + fmtNum(j.processed_rows) + " / " + fmtNum(j.total_rows) + " satır"
            : fmtNum(j.processed_rows) + " satır işlendi (devam ediyor…)";
          var statsLine = (j.inserted_count != null && j.updated_count != null)
            ? fmtNum(j.inserted_count) + " yeni + " + fmtNum(j.updated_count) + " güncellendi"
            : fmtNum(j.upserted_count) + " eklenen/güncellenen";
          progText.textContent = prefix + (j.status === "pending" ? "Başlıyor… " : "İşleniyor: ") +
            progressLine + " · " + statsLine +
            " · geçersiz: " + fmtNum(j.skipped_count);
        }
        mailSetImportDashboard({
          phase: j.status === "pending" ? "pending" : "processing",
          title: fileLabel || j.filename || "İçe aktarma",
          sub: (j.status === "pending" ? "Sunucu işleme hazırlığı… " : "Satırlar işleniyor… ") +
            (hasTotal
              ? (fmtNum(j.processed_rows) + " / " + fmtNum(j.total_rows) + " satır (%" + pct + ")")
              : (fmtNum(j.processed_rows) + " satır işlendi")) +
            " · " + ((j.inserted_count != null && j.updated_count != null)
              ? (fmtNum(j.inserted_count) + " yeni + " + fmtNum(j.updated_count) + " güncellendi")
              : (fmtNum(j.upserted_count) + " eklenen/güncellenen")) +
            " · geçersiz: " + fmtNum(j.skipped_count),
          showProgress: true
        });
        if (j.status === "done") {
          var doneStats = (j.inserted_count != null && j.updated_count != null)
            ? (fmtNum(j.inserted_count) + " yeni + " + fmtNum(j.updated_count) + " güncellendi")
            : (fmtNum(j.upserted_count) + " kontak işlendi");
          var jobErr = (j.error || "").trim();
          mailToast(prefix + "içe aktarma tamam · " + doneStats + " · " + j.skipped_count + " geçersiz/atlanan" +
            (jobErr ? (" — " + jobErr) : ""));
          mailSetImportDashboard({
            phase: (Number(j.upserted_count || 0) === 0 && Number(j.skipped_count || 0) > 0) ? "error" : "done",
            title: (fileLabel || j.filename || "Dosya") +
              ((Number(j.upserted_count || 0) === 0 && Number(j.skipped_count || 0) > 0) ? " — kayıt yok" : " tamamlandı"),
            sub: doneStats + " · " + fmtNum(j.skipped_count) + " atlanan" +
              (jobErr ? (" · " + jobErr) : ""),
            showProgress: true,
            showDismiss: true,
            showError: !!(jobErr && Number(j.upserted_count || 0) === 0),
            errorText: jobErr || ""
          });
          var summaryBox = document.getElementById("mail-import-summary");
          var summaryText = document.getElementById("mail-import-summary-text");
          if (summaryBox && summaryText) {
            var rejTotal = Number(j.rejected_count || 0);
            var msg = fmtNum(j.processed_rows || 0) + " satır işlendi: " +
              fmtNum(j.upserted_count || 0) + " başarıyla eklendi/güncellendi";
            if (rejTotal > 0) {
              var parts = [];
              if (j.rejected_invalid) parts.push(fmtNum(j.rejected_invalid) + " geçersiz syntax");
              if (j.rejected_disposable) parts.push(fmtNum(j.rejected_disposable) + " tek-kullanımlık");
              if (j.rejected_role) parts.push(fmtNum(j.rejected_role) + " role-adres");
              if (j.rejected_no_mx) parts.push(fmtNum(j.rejected_no_mx) + " MX kaydı yok");
              msg += ", " + fmtNum(rejTotal) + " geçersiz filtrelendi (" + parts.join(" · ") + ")";
            }
            summaryText.textContent = msg;
            summaryBox.hidden = false;
          }
          if (progBar) { progBar.style.width = "100%"; mailBulkResetBar(); }
          mailClearImportSession();
          mailLoadContactStats();
          mailLoadContacts();
          mailLoadTags();
          settle();
          return;
        }
        if (j.status === "cancelled") {
          mailToast(prefix + "iptal edildi · " + fmtNum(j.processed_rows) + " satır işlenmişti");
          mailSetImportDashboard({
            phase: "cancelled",
            title: (fileLabel || j.filename || "Dosya") + " iptal edildi",
            sub: fmtNum(j.processed_rows) + " satır işlenmişti.",
            showProgress: true,
            showDismiss: true
          });
          mailClearImportSession();
          mailLoadContactStats();
          mailLoadContacts();
          mailLoadTags();
          settle();
          return;
        }
        if (j.status === "error") {
          if (!mailWasImportJobHandled(jobId)) {
            mailBulkSetError(j.error || "bilinmeyen hata", fileLabel || j.filename, jobId);
            mailToast(prefix + "içe aktarma hata verdi: " + (j.error || "bilinmeyen hata"));
          }
          settle();
          return;
        }
        mailImportPollTimer = setTimeout(poll, 2000);
      });
    }
    poll();
  }

  var mailTplListFilter = "all";

  function mailTplIsHtml(t) {
    var h = ((t && t.html_body) || "").trim();
    if (!h) return false;
    if (/<!DOCTYPE/i.test(h) || /<html[\s>]/i.test(h) || /<table[\s>]/i.test(h)) return true;
    if (h.indexOf("<") >= 0 && h.length > 80) return true;
    return false;
  }

  function mailRenderTemplateTable() {
    var tbody = document.getElementById("mail-tpl-table");
    if (!tbody) return;
    var list = mailTemplates || [];
    if (mailTplListFilter === "html") list = list.filter(mailTplIsHtml);
    else if (mailTplListFilter === "text") list = list.filter(function (t) { return !mailTplIsHtml(t); });
    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty">' +
        (mailTemplates.length ? "Bu filtrede şablon yok" : "Şablon yok") + "</td></tr>";
      return;
    }
    tbody.innerHTML = list.map(function (t) {
      var isHtml = mailTplIsHtml(t);
      var badge = isHtml
        ? '<span class="mail-tpl-badge is-html">HTML</span>'
        : '<span class="mail-tpl-badge is-text">Yazı</span>';
      var owner = t.owner_label || t.owner_username || "Çatı";
      return "<tr>" +
        "<td>" + badge + "</td>" +
        "<td><strong>" + esc(t.name) + "</strong></td>" +
        "<td>" + esc(t.subject) + "</td>" +
        "<td>" + esc(owner) + "</td>" +
        "<td>" + esc(fmtTime(t.updated_at)) + "</td>" +
        '<td style="white-space:nowrap;">' +
        mmIconBtn("mail-view-tpl", "Görüntüle", "eye", 'data-id="' + t.id + '"') + " " +
        mmIconBtn("mail-edit-tpl", "Düzenle", "edit", 'data-id="' + t.id + '"') + " " +
        mmIconBtn("mail-del-tpl btn-danger", "Sil", "trash", 'data-id="' + t.id + '"') +
        "</td></tr>";
    }).join("");
  }

  var mailTeamMembers = null;
  var mailTeamMembersTenant = null;
  var mailTplOwnerWanted = "";

  function mailFillTplOwnerSelect(selectedId) {
    var wrap = document.getElementById("mail-tpl-owner-wrap");
    var sel = document.getElementById("mail-tpl-owner");
    if (!wrap || !sel) return;
    if (!mailCanManageMembers()) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    if (selectedId != null) mailTplOwnerWanted = String(selectedId);
    var current = mailTplOwnerWanted || sel.value || "";
    var html = '<option value="">Çatıda kalsın — üye görmez</option>';
    (mailTeamMembers || []).forEach(function (u) {
      if ((u.role || "") !== "member" || !u.active) return;
      var who = (u.display_name || u.username || "") + (u.username ? " (" + u.username + ")" : "");
      html += '<option value="' + u.id + '">' + esc(who) + "</option>";
    });
    sel.innerHTML = html;
    if (current && sel.querySelector('option[value="' + current + '"]')) sel.value = current;
  }

  function mailRenderTeamTable(res) {
    var tbody = document.getElementById("mail-team-table");
    var hint = document.getElementById("mail-team-hint");
    if (!tbody) return;
    if (!res || !res.ok) {
      var err = (res && res.data && res.data.error) || "Üyeler alınamadı";
      tbody.innerHTML = '<tr><td colspan="5" class="empty">' + esc(err) + "</td></tr>";
      if (hint && res && res.data && res.data.error) hint.textContent = res.data.error;
      return;
    }
    var rows = res.data.users || [];
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">Henüz üye yok</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(function (u) {
      var who = esc(u.username);
      var accessBtn = u.active
        ? '<button type="button" class="btn btn-sm mail-team-close" data-id="' + u.id +
          '" data-username="' + who + '">Girişi kapat</button>'
        : '<button type="button" class="btn btn-sm mail-team-open" data-id="' + u.id +
          '" data-username="' + who + '">Girişi aç</button>';
      return "<tr><td><strong>" + who + "</strong></td><td>" +
        esc(u.display_name || "—") + "</td><td>" + esc(u.role_label || "Üye") +
        "</td><td>" + (u.active ? "Aktif" : "Kapalı") + "</td>" +
        '<td style="white-space:nowrap;">' +
        '<button type="button" class="btn btn-sm mail-team-password" data-id="' + u.id +
        '" data-username="' + who + '">Şifre değiştir</button> ' +
        accessBtn + " " +
        '<button type="button" class="btn btn-sm btn-danger mail-team-delete" data-id="' + u.id +
        '" data-username="' + who + '">Hesabı sil</button>' +
        "</td></tr>";
    }).join("");
  }

  function mailTeamFinish(res, okMsg, failMsg) {
    if (!res || !res.ok) {
      mailToast((res && res.data && res.data.error) || failMsg);
      return;
    }
    mailToast(okMsg);
    mailTeamMembers = null;
    mailTeamMembersTenant = null;
    mailLoadTeamMembers();
  }

  function mailLoadTeamMembers() {
    if (!mailCanManageMembers()) {
      mailTeamMembers = [];
      mailFillTplOwnerSelect();
      return Promise.resolve([]);
    }
    var tid = String(window.MAIL_TENANT_ID || "");
    if (mailTeamMembers && mailTeamMembersTenant === tid) {
      mailFillTplOwnerSelect();
      return Promise.resolve(mailTeamMembers);
    }
    return mailApi("/api/mailing/team/members").then(function (res) {
      mailTeamMembers = (res && res.ok && res.data.users) || [];
      mailTeamMembersTenant = tid;
      mailFillTplOwnerSelect();
      mailRenderTeamTable(res);
      return mailTeamMembers;
    });
  }

  function mailLoadTemplates() {
    return mailApi("/api/mailing/templates").then(function (res) {
      mailTemplates = (res && res.ok && res.data.templates) || [];
      mailRenderTemplateTable();
      var nHtml = mailTemplates.filter(mailTplIsHtml).length;
      var nText = mailTemplates.length - nHtml;
      var hint = document.getElementById("mail-tpl-list-hint");
      var scopeNote = "";
      if (res && res.data && res.data.scope === "member") scopeNote = " · yalnız senin şablonların";
      else if (res && res.data && res.data.scope === "roof") scopeNote = " · tüm ekip";
      if (hint) hint.textContent = mailTemplates.length + " şablon · " + nHtml + " HTML · " + nText + " yazı" + scopeNote;
    });
  }

  function setTplMode(mode) {
    mailTplMode = mode === "html" ? "html" : "simple";
    var simplePane = document.getElementById("mail-tpl-pane-simple");
    var htmlPane = document.getElementById("mail-tpl-pane-html");
    var btnS = document.getElementById("mail-tpl-mode-simple");
    var btnH = document.getElementById("mail-tpl-mode-html");
    if (simplePane) simplePane.hidden = mailTplMode !== "simple";
    if (htmlPane) htmlPane.hidden = mailTplMode !== "html";
    if (btnS) btnS.classList.toggle("active", mailTplMode === "simple");
    if (btnH) btnH.classList.toggle("active", mailTplMode === "html");
    if (mailTplMode === "html") refreshTplPreview();
  }

  function textToPreviewHtml(text) {
    if (!text || !text.trim()) return "";
    return text
      .replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim()
      .split(/\n\n+/).map(function (block) {
        return "<p>" + block.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\n/g, "<br>\n") + "</p>";
      }).join("\n")
      .replace(/\{\{link:([^}]+)\}\}/g, function (_m, url) {
        return "{{link:" + url.replace(/&amp;/g, "&") + "}}";
      });
  }

  function mailLogoPreviewUrl() {
    try {
      return (window.location.origin || "") + "/m/assets/makrobet-logo-mail.jpg?v=20260907a";
    } catch (e) {
      return "/m/assets/makrobet-logo-mail.jpg?v=20260907a";
    }
  }

  function mailSpamTipBannerHtml() {
    var dest = "/m/ok/spam-degil";
    try { dest = (window.location.origin || "") + "/m/ok/spam-degil"; } catch (e) { /* ignore */ }
    return '<table role="presentation" width="100%" cellpadding="0" cellspacing="0">' +
      '<tr><td align="center" style="padding:0 12px 12px;">' +
      '<table role="presentation" width="600" cellpadding="0" cellspacing="0" bgcolor="#1a1608" ' +
      'style="width:100%;max-width:600px;background-color:#1a1608;border:1px solid #5a4208;border-radius:12px;">' +
      '<tr><td align="center" style="padding:12px 16px;font-family:Arial,Helvetica,sans-serif;' +
      'font-size:12px;line-height:1.5;color:#ffcc00;background-color:#1a1608;">' +
      "Gelen kutusuna almak için Gmail/Outlook’ta önce " +
      '<strong style="color:#ffcc00;">Spam değil</strong> deyin, sonra ' +
      '<a href="' + dest + '" data-mm-not-spam="1" target="_blank" rel="noopener" ' +
      'style="color:#050505;background:#ffcc00;font-weight:700;text-decoration:none;' +
      'padding:6px 12px;border-radius:8px;display:inline-block;margin-top:6px;">' +
      "Spam değil olarak işaretledim</a>" +
      "</td></tr></table></td></tr></table>";
  }

  function ensureMailSpamTip(html) {
    var s = html || "";
    if (s.indexOf('data-mm-not-spam="1"') >= 0) return s;
    var banner = mailSpamTipBannerHtml();
    var m = s.match(/<body[^>]*>/i);
    if (m) {
      var idx = s.indexOf(m[0]) + m[0].length;
      return s.slice(0, idx) + banner + s.slice(idx);
    }
    return banner + s;
  }

  function substituteTplPlaceholders(html) {
    var s = html || "<p class='muted'>Önizleme boş</p>";
    function linkUrl(raw) {
      return String(raw || "").trim().replace(/^sc\s*:\s*/i, "").trim();
    }
    // Panelde barındırılan logolar / promo görselleri
    var origin = "";
    try { origin = window.location.origin || ""; } catch (e0) { origin = ""; }
    s = s.replace(/__MAIL_LOGO__/g, mailLogoPreviewUrl());
    s = s.replace(/__BIZZO_LOGO__/g, ""); // Bizzo kaldırıldı
    s = s.replace(/__NOT_SPAM_URL__/g, (function () {
      try { return (window.location.origin || "") + "/m/ok/spam-degil"; } catch (e1) { return "/m/ok/spam-degil"; }
    })());
    s = s.replace(/__MB_IMG_KASA__/g, origin + "/m/assets/promos/kasa.jpg");
    s = s.replace(/__MB_IMG_KAYIP__/g, origin + "/m/assets/promos/kayip.jpg");
    s = s.replace(/__MB_IMG_ARKADAS__/g, origin + "/m/assets/promos/arkadas.jpg");
    s = s.replace(/__MB_IMG_RACE__/g, origin + "/m/assets/promos/race.jpg");
    s = ensureMailSpamTip(s);
    // href="{{link:...}}" → sadece URL; aksi halde butonlar patlıyor
    s = s.replace(/href\s*=\s*(["'])\s*\{\{\s*link\s*:\s*([^}]+)\s*\}\}\s*\1/gi, function (_m, q, raw) {
      return "href=" + q + linkUrl(raw) + q + " target=_blank rel=noopener";
    });
    s = s.replace(/\{\{name\}\}/g, "Ali")
      .replace(/\{\{email\}\}/g, "ali@ornek.com")
      .replace(/\{\{phone\}\}/g, "+90555…")
      .replace(/\{\{\s*link\s*:\s*([^}]+)\s*\}\}/gi, function (_m, raw) {
        var u = linkUrl(raw);
        return '<a href="' + u + '" style="color:#ffd400;">' + u + "</a>";
      });
    return s;
  }

  function previewHtmlFromEditors() {
    var html = (document.getElementById("mail-tpl-html") || {}).value || "";
    var text = (document.getElementById("mail-tpl-text") || {}).value || "";
    if (!html.trim() && text.trim()) html = textToPreviewHtml(text);
    return substituteTplPlaceholders(html);
  }

  function previewHtmlFromTemplate(tpl) {
    if (!tpl) return "<p class='muted'>Şablon bulunamadı</p>";
    var html = (tpl.html_body || "").trim();
    var text = (tpl.text_body || "").trim();
    if (!html && text) html = textToPreviewHtml(text);
    return substituteTplPlaceholders(html);
  }

  function buildTplPreviewDoc(bodyHtml) {
    var raw = (bodyHtml || "").trim();
    if (!raw) {
      return "<!DOCTYPE html><html><head><meta charset='utf-8'></head>" +
        "<body style='margin:0;padding:40px;background:#f1f5f9;color:#64748b;font-family:system-ui,sans-serif;text-align:center;'>" +
        "Önizleme boş — şablonda içerik yok.</body></html>";
    }
    // Tam HTML e-posta dokümanını tekrar sarmalama — nested <html> bozuluyor / görünmüyor
    if (/<!DOCTYPE/i.test(raw) || /<html[\s>]/i.test(raw)) {
      return raw;
    }
    // Yazı / fragment: okunaklı açık kart (koyu zeminde siyah yazı sorunu)
    return "<!DOCTYPE html><html><head><meta charset='utf-8'>" +
      "<meta name='viewport' content='width=device-width, initial-scale=1.0'>" +
      "<style>" +
      "html,body{margin:0;padding:0;background:#e2e8f0;}" +
      "body{padding:28px 16px;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;}" +
      ".mail-preview-shell{max-width:560px;margin:0 auto;background:#ffffff;color:#0f172a;" +
      "border-radius:12px;padding:28px 24px;box-shadow:0 8px 28px rgba(15,23,42,0.12);" +
      "font-size:15px;line-height:1.65;}" +
      ".mail-preview-shell p{margin:0 0 1em;color:#0f172a;}" +
      ".mail-preview-shell a{color:#2563eb;word-break:break-all;}" +
      "img{max-width:100%;height:auto;display:block;}" +
      "</style></head><body>" +
      "<div class='mail-preview-shell'>" + raw + "</div></body></html>";
  }

  function refreshTplPreview() {
    var frame = document.getElementById("mail-tpl-preview");
    if (!frame) return;
    frame.srcdoc = buildTplPreviewDoc(previewHtmlFromEditors());
  }

  function openTplViewModal(tpl) {
    if (!tpl) return;
    var modal = document.getElementById("mail-tpl-view-modal");
    var frame = document.getElementById("mail-tpl-view-frame");
    var title = document.getElementById("mail-tpl-view-title");
    if (!modal || !frame) return;
    if (title) title.textContent = "Önizleme — " + (tpl.name || "Şablon");
    frame.srcdoc = buildTplPreviewDoc(previewHtmlFromTemplate(tpl));
    modal.classList.add("open");
  }

  function closeTplViewModal() {
    var modal = document.getElementById("mail-tpl-view-modal");
    if (modal) modal.classList.remove("open");
  }

  function insertAtCursor(textarea, snippet) {
    if (!textarea) return;
    var start = textarea.selectionStart || 0;
    var end = textarea.selectionEnd || 0;
    var val = textarea.value || "";
    textarea.value = val.slice(0, start) + snippet + val.slice(end);
    var pos = start + snippet.length;
    textarea.focus();
    try { textarea.setSelectionRange(pos, pos); } catch (e) {}
  }

  function activeTplEditor() {
    return mailTplMode === "html"
      ? document.getElementById("mail-tpl-html")
      : document.getElementById("mail-tpl-text");
  }

  function fillSelect(sel, items, valueKey, labelFn, placeholder) {
    if (!sel) return;
    var cur = sel.value;
    var html = placeholder ? '<option value="">' + esc(placeholder) + "</option>" : "";
    html += (items || []).map(function (it) {
      return '<option value="' + esc(it[valueKey]) + '">' + esc(labelFn(it)) + "</option>";
    }).join("");
    sel.innerHTML = html;
    if (cur) sel.value = cur;
  }

  function fillDomainSelectGrouped(sel, domains) {
    if (!sel) return;
    var cur = sel.value;
    var legacy = [];
    var neu = [];
    (domains || []).forEach(function (d) {
      if ((d.purpose || "bulk") === "tx") return;
      if ((d.warmup_cohort || "new") === "legacy") legacy.push(d);
      else neu.push(d);
    });
    function opts(list) {
      return list.map(function (d) {
        var label = d.domain + " (" + (d.from_local || "noreply") + "@…)";
        if (d.warm_status) label += " · " + d.warm_status;
        return '<option value="' + esc(d.id) + '">' + esc(label) + "</option>";
      }).join("");
    }
    // Firma: sadece otomatik. Superadmin: otomatik + sabit domain zorlama.
    var html = '<option value="auto">Otomatik (önerilen) — sağlık + günlük cap</option>';
    if (window.MAIL_IS_SUPERADMIN) {
      if (legacy.length) html += '<optgroup label="Sabit — Eski domainler">' + opts(legacy) + "</optgroup>";
      if (neu.length) html += '<optgroup label="Sabit — Yeni domainler">' + opts(neu) + "</optgroup>";
      if (!legacy.length && !neu.length && (domains || []).length) {
        html += '<optgroup label="Sabit domain">' + opts(domains || []) + "</optgroup>";
      }
    }
    sel.innerHTML = html;
    if (cur && cur !== "auto" && window.MAIL_IS_SUPERADMIN) sel.value = cur;
    else sel.value = "auto";
  }

  function renderDomainCapacity(cap) {
    if (!cap) return;
    var rem = document.getElementById("mail-domain-cap-remaining");
    var doms = document.getElementById("mail-domain-cap-domains");
    var fill = document.getElementById("mail-domain-cap-fill");
    var note = document.getElementById("mail-domain-cap-note");
    var hint = document.getElementById("mail-domain-cap-hint");
    var remaining = Number(cap.remaining_today) || 0;
    var sendable = Number(cap.sendable_count) || 0;
    var allocated = Number(cap.allocated_count) || 0;
    var sentN = Number(cap.sent_today) || 0;
    var okN = Number(cap.success_today) || 0;
    var failN = Number(cap.fail_today) || 0;
    if (rem) rem.textContent = "Bugün kalan " + fmtNum(remaining);
    var statsEl = document.getElementById("mail-domain-cap-stats");
    if (statsEl) {
      var line = "atıldı " + fmtNum(sentN) +
        " · başarılı " + fmtNum(okN) +
        " · fail " + fmtNum(failN);
      var queuedN = Number(cap.queued_today) || 0;
      if (queuedN > 0) line += " · kuyruk " + fmtNum(queuedN);
      statsEl.textContent = line;
    }
    if (doms) {
      doms.textContent = sendable + " / " + allocated + " domain gönderilebilir";
    }
    if (fill) {
      // "Bugün kalan / gönderilebilir domainlerin toplam günlük cap'i" —
      // önceden sabit 5000 tavana göre ölçekleniyordu, bu yüzden 6.000 kalan
      // ile 600.000 kalan görsel olarak aynı (~%100 dolu) görünüyordu.
      var totalCap = 0;
      (cap.domains || []).forEach(function (d) {
        if (d && d.sendable) totalCap += Number(d.daily_cap) || 0;
      });
      var fuel;
      if (totalCap > 0) {
        fuel = Math.min(100, Math.max(0, Math.round((remaining / totalCap) * 100)));
      } else {
        fuel = remaining > 0 ? 100 : 0;
      }
      if (remaining > 0 && fuel < 8) fuel = 8;
      fill.style.width = fuel + "%";
      fill.classList.toggle("is-warn", remaining > 0 && remaining < 1000);
      fill.classList.toggle("is-danger", remaining <= 0 || sendable <= 0);
    }
    if (note) {
      note.textContent = remaining <= 0
        ? "Bugün domain kapasitesi yok — kampanya başlamaz / otomatik durur."
        : ("Bugün gönderilebilir toplam slot (tahsisli domainler). Atılan = SMTP’ye giden; kalan = cap − atılan.");
    }
    if (hint) {
      hint.textContent = sendable > 0
        ? ("Otomatik: " + sendable + " domain · bugün ~" + fmtNum(remaining) + " mail kapasitesi")
        : "Gönderilebilir domain yok — Platform/ısıtma kontrol et.";
    }
    window._mailDomainCapacity = cap;
    renderDomainTodayCards(cap);
  }

  function refreshDomainCapacity() {
    return mailApi("/api/mailing/domain-capacity").then(function (res) {
      if (res.ok) renderDomainCapacity(res.data);
    }).catch(function () {});
  }

  function renderAccountQuota(q) {
    if (!q) return;
    var rem = document.getElementById("mail-quota-remaining");
    var used = document.getElementById("mail-quota-used");
    var renew = document.getElementById("mail-quota-renew");
    var fill = document.getElementById("mail-quota-fill");
    var hint = document.getElementById("mail-quota-hint");
    if (rem) rem.textContent = "Kalan " + fmtNum(q.remaining);
    if (used) used.textContent = "kullanılan " + fmtNum(q.used) + " / " + fmtNum(q.limit);
    var qStats = document.getElementById("mail-quota-stats");
    if (qStats) {
      var qLine = "atıldı " + fmtNum(q.used) +
        " · başarılı " + fmtNum(q.success) +
        " · fail " + fmtNum(q.fail);
      if (Number(q.queued) > 0) qLine += " · kuyruk " + fmtNum(q.queued);
      qStats.textContent = qLine;
    }
    if (renew) {
      renew.textContent = "yenilenme: " + (q.renews_at_label || "—") +
        (q.tz ? (" · gün " + q.tz) : "");
    }
    if (fill) {
      var pct = Math.min(100, Math.max(0, Number(q.pct_used) || 0));
      fill.style.width = pct + "%";
      fill.classList.toggle("is-warn", pct >= 70 && pct < 90);
      fill.classList.toggle("is-danger", pct >= 90 || !!q.exhausted);
    }
    if (hint) {
      var lastBit = "";
      if (q.last_send_label) {
        lastBit = " Son kayıt: " + q.last_send_label +
          (q.last_send_status ? (" (" + q.last_send_status + ")") : "") + ".";
      } else if (q.last_send_at) {
        lastBit = " Son SMTP: " + String(q.last_send_at).replace("T", " ").slice(0, 16) +
          (q.last_send_status ? (" (" + q.last_send_status + ")") : "") + ".";
      }
      if (q.recent_sends && q.recent_sends.length) {
        lastBit += " " + q.recent_sends.slice(0, 3).map(function (s) {
          return "#" + s.id + " " + (s.status || "") + " " + (s.when || "");
        }).join(" · ") + ".";
      }
      hint.textContent = q.exhausted
        ? ("Kota dolu — kampanya başlatılmaz. " + (q.renews_at_label || "") + lastBit)
        : ("Bugün (TR) SMTP + kuyruk sayılıyor. Kampanya kalan kotayı (" +
          fmtNum(q.remaining) + ") aşarsa başlamaz." + lastBit);
    }
    window._mailAccountQuota = q;
  }

  function renderMailCredit(credit, tenantCredit) {
    var rem = document.getElementById("mail-credit-remaining");
    var used = document.getElementById("mail-credit-used");
    var ten = document.getElementById("mail-credit-tenant");
    var fill = document.getElementById("mail-credit-fill");
    var hint = document.getElementById("mail-credit-hint");
    if (!credit) return;
    if (rem) rem.textContent = "Kredi kalan " + fmtNum(credit.remaining);
    if (used) used.textContent = "paket " + fmtNum(credit.used) + " / " + fmtNum(credit.total);
    if (ten) {
      if (tenantCredit && tenantCredit.allocated > 0) {
        ten.textContent = "firma kalan " + fmtNum(tenantCredit.remaining) +
          " / " + fmtNum(tenantCredit.allocated);
      } else if (tenantCredit && tenantCredit.requires_allocation) {
        ten.textContent = "firma: tahsis yok";
      } else {
        ten.textContent = "tahsis " + fmtNum(credit.allocated_to_tenants) +
          " · serbest " + fmtNum(credit.unallocated);
      }
    }
    if (fill) {
      var pct = Math.min(100, Math.max(0, Number(credit.pct_used) || 0));
      fill.style.width = pct + "%";
      fill.classList.toggle("is-warn", pct >= 70 && pct < 90);
      fill.classList.toggle("is-danger", pct >= 90 || !!credit.exhausted ||
        !!(tenantCredit && tenantCredit.exhausted));
    }
    if (hint) {
      if (tenantCredit && tenantCredit.requires_allocation) {
        hint.textContent = "Bu firmaya kredi tahsis edilmedi — Platform’dan bölüştür.";
      } else if (tenantCredit && tenantCredit.exhausted) {
        hint.textContent = "Firma kredisi bitti — gönderim başlamaz.";
      } else if (credit.exhausted) {
        hint.textContent = "Paket kredisi bitti — top-up yap.";
      } else {
        hint.textContent = "Prepaid mail kredisi; her başarılı gönderimde düşer.";
      }
    }
    window._mailCredit = credit;
    window._mailTenantCredit = tenantCredit || null;
  }

  function refreshAccountQuota() {
    return mailApi("/api/mailing/account-quota").then(function (res) {
      if (res.ok && res.data.quota) renderAccountQuota(res.data.quota);
      if (res.ok) renderMailCredit(res.data.credit, res.data.tenant_credit);
    }).catch(function () {});
  }

  function mailLoadSelects() {
    return Promise.all([
      mailApi("/api/mailing/templates"),
      mailApi("/api/mailing/domains")
    ]).then(function (results) {
      var tplRes = results[0];
      var domRes = results[1];
      mailTemplates = (tplRes && tplRes.ok && tplRes.data.templates) || [];
      mailDomains = (domRes && domRes.ok && domRes.data.domains) || [];
      var labelTpl = function (t) { return t.name; };
      var labelDom = function (d) { return d.domain + " (" + (d.from_local || "noreply") + "@…)"; };
      fillSelect(document.getElementById("mail-camp-tpl"), mailTemplates, "id", labelTpl, "Şablon seç");
      fillDomainSelectGrouped(document.getElementById("mail-camp-domain"), mailDomains);
      fillSelect(document.getElementById("mail-ivr-tpl"), mailTemplates, "id", labelTpl, "Şablon seç");
      var bulkOnly = (mailDomains || []).filter(function (d) { return (d.purpose || "bulk") !== "tx"; });
      fillSelect(document.getElementById("mail-ivr-domain"), bulkOnly, "id", labelDom, "Domain seç");
      refreshAccountQuota();
      refreshDomainCapacity();
    });
  }

  function mailCampSelectedTags() {
    var box = document.getElementById("mail-camp-tag-list");
    if (!box) return [];
    return Array.prototype.map.call(
      box.querySelectorAll('input[type="checkbox"]:checked'),
      function (el) { return el.value; }
    ).filter(Boolean);
  }

  function mailCampTagCountMap() {
    return mailTagCountMap();
  }

  function mailFormatTagBreakdown(tags, countMap, opts) {
    opts = opts || {};
    var parts = (tags || []).map(function (t) {
      var c = countMap && countMap[t];
      if (c == null && opts.allowMissing === false) return esc(t);
      if (c == null) return esc(t) + ": ?";
      return esc(t) + ": " + fmtNum(c);
    });
    return parts.join(" · ");
  }

  function mailSyncCampTagHidden() {
    var tags = mailCampSelectedTags();
    var hidden = document.getElementById("mail-camp-tag");
    if (hidden) hidden.value = tags.join(", ");
    var countMap = mailCampTagCountMap();
    var picked = document.getElementById("mail-camp-tag-picked");
    if (picked) {
      if (!tags.length) picked.textContent = "Seçim yok = tüm aktif kontaklar";
      else if (tags.length === 1) {
        var one = countMap[tags[0]];
        picked.textContent = "1 etiket: " + tags[0] + (one == null ? "" : (" (" + fmtNum(one) + ")"));
      } else {
        picked.textContent = tags.length + " etiket (birleşim)";
      }
    }
    var breakdown = document.getElementById("mail-camp-tag-breakdown");
    if (breakdown) {
      if (!tags.length) {
        breakdown.textContent = "";
      } else if (tags.length === 1) {
        var n1 = countMap[tags[0]];
        breakdown.textContent = n1 == null
          ? "Seçili etiket: " + tags[0]
          : ("Bu etiketten ≈ " + fmtNum(n1) + " mail (registry; filtreler «Kaç kişi?» ile uygulanır)");
      } else {
        var sum = 0;
        var known = 0;
        tags.forEach(function (t) {
          if (countMap[t] != null) { sum += Number(countMap[t]) || 0; known += 1; }
        });
        breakdown.innerHTML =
          "<strong>Etiket başına:</strong> " + mailFormatTagBreakdown(tags, countMap) +
          (known === tags.length
            ? (" <span class=\"muted\">· satır toplamı " + fmtNum(sum) + " (örtüşme olabilir; birleşim «Kaç kişi?»)</span>")
            : "");
      }
    }
    var box = document.getElementById("mail-camp-tag-list");
    if (box) {
      box.querySelectorAll(".mail-camp-tag-item").forEach(function (lab) {
        var inp = lab.querySelector('input[type="checkbox"]');
        lab.classList.toggle("is-checked", !!(inp && inp.checked));
      });
    }
  }

  function mailFillCampTagSelect() {
    var box = document.getElementById("mail-camp-tag-list");
    if (!box) return;
    var prev = {};
    mailCampSelectedTags().forEach(function (t) { prev[t] = true; });
    var countMap = mailTagCountMap();
    var names = {};
    (mailTags || []).forEach(function (t) { if (t && t.name) names[t.name] = true; });
    (mailTagCounts || []).forEach(function (t) { if (t && t.name) names[t.name] = true; });
    var list = Object.keys(names).sort(function (a, b) { return a.localeCompare(b, "tr"); });
    if (!list.length) {
      box.innerHTML = '<span class="muted">Önce etiket oluştur</span>';
      mailSyncCampTagHidden();
      return;
    }
    box.innerHTML = list.map(function (name) {
      var c = countMap[name];
      var label = c == null ? name : (name + " (" + fmtNum(c) + ")");
      var checked = prev[name] ? " checked" : "";
      return '<label class="mail-camp-tag-item' + (prev[name] ? " is-checked" : "") + '">' +
        '<input type="checkbox" value="' + esc(name) + '"' + checked + "> " +
        "<span>" + esc(label) + "</span></label>";
    }).join("");
    mailSyncCampTagHidden();
  }

  function mailCampStatusLabel(status, errText) {
    if (status === "stopped" && String(errText || "").indexOf("[quota_stop]") === 0) {
      return "Kota bekliyor (otomatik devam edecek)";
    }
    var map = {
      draft: "Taslak",
      scheduled: "Zamanlandı",
      queued: "Kuyrukta",
      sending: "Gönderiliyor",
      done: "Tamam",
      cancelling: "İptal…",
      cancelled: "İptal",
      paused: "Duraklatıldı",
      stopped: "Durduruldu (kapasite doldu)",
      error: "Hata"
    };
    return map[status] || status || "—";
  }

  function mailCampProgressHtml(c) {
    var total = Number(c.total_count || c.recipient_count || 0);
    var sent = Number(c.sent_count || 0);
    var failed = Number(c.failed_count || 0);
    var skipped = Number(c.skipped_count || 0);
    var pending = Number(c.pending_count || 0);
    var done = sent + failed + skipped;
    // Biten / pending yoksa barı gerçek işlenen orana kilitle (eski sayaç bug’ına karşı)
    if ((c.status === "done" || c.status === "cancelled") && pending <= 0 && total > 0 && done < total) {
      done = total;
    }
    var pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : (c.status === "done" ? 100 : 0);
    // 'stopped' — kapasite dolunca kalıcı durmuş; kalan pending, ayrı raporlanan
    // "gönderilmeden havuza döndü" sayısıdır (yeni bir kampanyada tekrar seçilebilir).
    var poolReturnedLine = (c.status === "stopped" && pending > 0)
      ? ('<div class="muted" style="font-size:0.68rem;color:var(--amber,#f59e0b);">' +
          fmtNum(pending) + " kişi gönderilmeden havuza geri döndü</div>")
      : "";
    return '<div class="mail-camp-progress">' +
      '<div class="mail-camp-progress-bar"><div class="mail-camp-progress-fill" style="width:' + pct + '%"></div></div>' +
      '<div class="mail-camp-progress-meta">' + fmtNum(sent) + " gönderildi" +
        (failed ? (" · " + fmtNum(failed) + " başarısız") : "") +
        (skipped ? (" · " + fmtNum(skipped) + " atlandı") : "") +
        (total ? (" / " + fmtNum(total)) : "") +
        " · %" + pct +
      "</div>" + poolReturnedLine + "</div>";
  }

  function mailEnsureCampPoll(rows) {
    var need = (rows || []).some(function (c) {
      return c.status === "sending" || c.status === "queued" || c.status === "scheduled" || c.status === "cancelling";
    });
    if (need && !mailCampPollTimer) {
      mailCampPollTimer = setInterval(function () {
        if (document.hidden) return;
        var modulePane = document.getElementById("module-mailing-panel");
        if (modulePane && modulePane.hidden) return;
        var pane = document.getElementById("mail-pane-campaigns");
        if (!pane || pane.hidden) return;
        mailLoadCampaigns();
        // Kota/kredi widget'ları eskiden SADECE sekmeye ilk giriş / queue-resume-
        // retry tıklamasında yenileniyordu — saatlerce süren aktif bir gönderim
        // boyunca (kullanıcı sekmeden ayrılmadan) donmuş görünüyorlardı, sanki
        // gönderilen mailler hiçbir sayaçtan düşmüyormuş gibi. Artık kampanya
        // "sending/queued" olduğu her poll turunda da tazeleniyor.
        refreshAccountQuota();
      }, 15000);
    }
    if (!need && mailCampPollTimer) {
      clearInterval(mailCampPollTimer);
      mailCampPollTimer = null;
    }
  }

  function mailLoadCampaigns() {
    return mailApi("/api/mailing/campaigns").then(function (res) {
      var tbody = document.getElementById("mail-camp-table");
      if (!tbody) return;
      if (!res || !res.ok) {
        tbody.innerHTML = '<tr><td colspan="7" class="empty">Yüklenemedi</td></tr>';
        return;
      }
      var rows = res.data.campaigns || [];
      mailEnsureCampPoll(rows);
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="7" class="empty">Kampanya yok</td></tr>';
        return;
      }
      tbody.innerHTML = rows.map(function (c) {
        var actions = "";
        if (c.status === "draft" || c.status === "scheduled") {
          actions += mmIconBtn("btn-primary mail-queue-camp", "Şimdi gönder", "send", 'data-id="' + c.id + '" data-now="1"') + " ";
        }
        if (c.status === "draft" && c.scheduled_at) {
          actions += mmIconBtn("mail-queue-camp", "Zamanla", "play", 'data-id="' + c.id + '"') + " ";
        }
        if (c.status === "scheduled" || c.status === "queued" || c.status === "sending") {
          actions += mmIconBtn("mail-pause-camp", "Duraklat", "pause", 'data-id="' + c.id + '"') + " ";
          actions += mmIconBtn("mail-cancel-camp btn-danger", "İptal", "trash", 'data-id="' + c.id + '"') + " ";
        }
        if (c.status === "paused") {
          actions += mmIconBtn("btn-primary mail-resume-camp", "Devam", "play", 'data-id="' + c.id + '"') + " ";
          actions += mmIconBtn("mail-cancel-camp btn-danger", "İptal", "trash", 'data-id="' + c.id + '"') + " ";
        }
        if (c.status === "done" || c.status === "error" || c.status === "cancelled" || c.status === "paused") {
          // 'stopped' burada YOK — retry-failed campaign'i 'queued' yaparak TÜM
          // pending'i (kapasite dolunca havuza dönenler dahil) tekrar işler; bu
          // "tekrar başlatılamaz" kuralını bozar. Yeni kampanya kurup havuzdan
          // (hiç gönderilmeyen / etiketli) seçim yapmaları gerekir.
          if (Number(c.failed_count || 0) > 0) {
            actions += mmIconBtn("mail-retry-camp", "Fail retry", "retry", 'data-id="' + c.id + '"') + " ";
          }
        }
        if (c.status === "draft" || c.status === "scheduled" || c.status === "done" || c.status === "cancelled" || c.status === "error" || c.status === "stopped" || c.status === "paused") {
          // 'paused' burada da VAR — backend (delete_campaign) zaten paused'u
          // engellemiyordu, ama bu buton hiç gösterilmiyordu; domain
          // auto-pause ile duraklamış "çöp" kampanyaları silmek için önce
          // iptal etmeye gerek yok, direkt silinebilsin.
          actions += mmIconBtn("mail-del-camp btn-danger", "Sil", "trash", 'data-id="' + c.id + '"');
        }
        var tagLine = esc(c.tag_filter || "tümü");
        var rate = c.rate_per_minute != null ? (fmtNum(c.rate_per_minute) + "/dk") : "—";
        var when = c.scheduled_at
          ? ("⏱ " + esc(fmtTime(c.scheduled_at)))
          : esc(fmtTime(c.created_at));
        return "<tr>" +
          "<td><strong>" + esc(c.name) + "</strong>" +
            (c.error ? ('<div class="muted" style="font-size:0.68rem;color:var(--rose);">' +
              esc(String(c.error).replace(/^\[quota_stop\]\s*/, "")) + "</div>") : "") +
          "</td>" +
          "<td>" + esc(c.actor_label || "—") + "</td>" +
          "<td>" + mmStatusBadge(mailCampStatusLabel(c.status, c.error)) + "</td>" +
          "<td>" + mailCampProgressHtml(c) + "</td>" +
          "<td>" + tagLine + '<div class="muted" style="font-size:0.68rem;">' + esc(rate) + "</div></td>" +
          "<td>" + when + "</td>" +
          '<td style="white-space:nowrap;">' + actions + "</td></tr>";
      }).join("");
    });
  }

  function mailLoadIvr() {
    return Promise.all([
      mailApi("/api/mailing/ivr/rules"),
      mailApi("/api/mailing/ivr/events?limit=100")
    ]).then(function (results) {
      var rulesRes = results[0];
      var evRes = results[1];
      if (rulesRes && rulesRes.ok) {
        var rules = rulesRes.data.rules || [];
        var rule = rules[0];
        if (rule) {
          document.getElementById("mail-ivr-rule-id").value = rule.id;
          document.getElementById("mail-ivr-name").value = rule.name || "";
          document.getElementById("mail-ivr-tpl").value = rule.template_id || "";
          document.getElementById("mail-ivr-domain").value = rule.domain_id || "";
          document.getElementById("mail-ivr-delay").value = rule.delay_seconds || 0;
          document.getElementById("mail-ivr-active").checked = !!rule.active;
        }
      }
      var urlEl = document.getElementById("mail-ivr-webhook-url");
      if (urlEl) urlEl.textContent = "POST " + location.origin + "/api/mailing/webhooks/ivr";

      var tbody = document.getElementById("mail-ivr-table");
      if (!tbody) return;
      var events = (evRes && evRes.ok && evRes.data.events) || [];
      if (!events.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty">Olay yok</td></tr>';
        return;
      }
      tbody.innerHTML = events.map(function (e) {
        return "<tr>" +
          "<td>" + esc(fmtTime(e.created_at)) + "</td>" +
          "<td>" + esc(e.phone) + "</td>" +
          "<td>" + esc(e.email) + "</td>" +
          "<td>" + esc(e.status) + "</td>" +
          "<td>" + esc(e.error) + "</td></tr>";
      }).join("");
    });
  }

  var _mailCampDetailRows = [];
  var _mailCampDetailEng = "all";

  function mailCampDetailVisibleRows() {
    var eng = _mailCampDetailEng || "all";
    return (_mailCampDetailRows || []).filter(function (r) {
      if (eng === "clicked") return !!r.clicked_at;
      if (eng === "opened") return !!r.opened_at;
      if (eng === "not_spam") return !!r.not_spam;
      if (eng === "spam") return String(r.real_status || "").toLowerCase() === "spam";
      return true;
    });
  }

  function mailRenderCampDetailTable() {
    var tbody = document.getElementById("mail-camp-detail-table");
    if (!tbody) return;
    var rows = mailCampDetailVisibleRows();
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty">Bu filtrede alıcı yok</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(function (r) {
      var tags = (r.tags || []).map(function (t) {
        return '<span class="tag">' + esc(t) + "</span>";
      }).join(" ") || '<span class="muted">—</span>';
      var stRaw = String(r.recipient_status || r.send_status || "").toLowerCase();
      var stMap = {
        failed: "Başarısız",
        sent: "Gönderildi",
        simulated: "Simüle",
        pending: "Kuyrukta",
        sending: "Gidiyor",
        skipped: "Atlandı",
        queued: "Kuyrukta",
        bounced: "Bounce"
      };
      var st = stMap[stRaw] || r.send_status || r.recipient_status || "—";
      var sendErr = (r.send_error || "").trim();
      if (sendErr.indexOf("Temizlik: ") === 0) sendErr = sendErr.slice(10);
      var eng = [];
      if (r.opened_at) eng.push("açıldı");
      if (r.clicked_at) eng.push("tıkladı");
      if (r.not_spam) eng.push("spam değil");
      if (String(r.real_status || "").toLowerCase() === "spam") eng.push("spam şikayeti");
      return "<tr>" +
        "<td>" + esc(r.email || "") + "</td>" +
        "<td>" + esc(r.name || "") + "</td>" +
        "<td>" + tags + "</td>" +
        "<td>" + mmStatusBadge(st) + "</td>" +
        "<td style=\"max-width:320px;font-size:0.78rem;color:#fca5a5;word-break:break-word;\">" +
          (sendErr ? esc(sendErr) : '<span class="muted">—</span>') + "</td>" +
        "<td>" + (eng.length ? esc(eng.join(" · ")) : '<span class="muted">—</span>') + "</td>" +
        "</tr>";
    }).join("");
  }

  function mailCloseCampDetailModal() {
    var modal = document.getElementById("mail-camp-detail-modal");
    if (modal) modal.classList.remove("open");
  }

  function mailOpenCampDetail(campaignId, campaignName) {
    var modal = document.getElementById("mail-camp-detail-modal");
    var title = document.getElementById("mail-camp-detail-title");
    var meta = document.getElementById("mail-camp-detail-meta");
    var tbody = document.getElementById("mail-camp-detail-table");
    if (!modal || !tbody) return;
    if (title) title.textContent = "Alıcılar — " + (campaignName || ("#" + campaignId));
    if (meta) meta.textContent = "Yükleniyor…";
    tbody.innerHTML = '<tr><td colspan="6" class="empty">Yükleniyor…</td></tr>';
    modal.classList.add("open");
    mailApi("/api/mailing/campaigns/" + campaignId + "/recipients?limit=5000", { timeoutMs: 60000 })
      .then(function (res) {
        if (!res || !res.ok) {
          var err = (res && res.data && res.data.error) || "Alıcılar alınamadı";
          if (meta) meta.textContent = err;
          tbody.innerHTML = '<tr><td colspan="6" class="empty">' + esc(err) + "</td></tr>";
          return;
        }
        var camp = res.data.campaign || {};
        var rows = res.data.recipients || [];
        _mailCampDetailRows = rows;
        _mailCampDetailEng = "all";
        var total = res.data.total != null ? res.data.total : rows.length;
        var tagFilter = (camp.tag_filter || "").trim();
        var clickedN = res.data.clicked_total != null ? res.data.clicked_total : rows.filter(function (x) { return x.clicked_at; }).length;
        var openedN = res.data.opened_total != null ? res.data.opened_total : rows.filter(function (x) { return x.opened_at; }).length;
        var spamN = res.data.spam_total != null ? res.data.spam_total : 0;
        var notSpamN = res.data.not_spam_total != null ? res.data.not_spam_total : rows.filter(function (x) { return x.not_spam; }).length;
        if (meta) {
          meta.textContent = fmtNum(total) + " alıcı · tıkladı " + fmtNum(clickedN) +
            " · açıldı " + fmtNum(openedN) +
            " · spam değil " + fmtNum(notSpamN) +
            " · spam şikayeti " + fmtNum(spamN) +
            (res.data.truncated ? " (ilk " + rows.length + " gösteriliyor)" : "") +
            (tagFilter ? (" · etiket: " + tagFilter) : "");
        }
        mailRenderCampDetailTable();
      });
  }

  function mailRenderEngagementChart(payload) {
    var canvas = document.getElementById("mail-rep-engagement-chart");
    if (!canvas || typeof Chart === "undefined") return;
    var labels = (payload && payload.labels) || [];
    var opens = (payload && payload.opens) || [];
    var clicks = (payload && payload.clicks) || [];
    if (mailEngagementChart) {
      try { mailEngagementChart.destroy(); } catch (e) { /* ignore */ }
      mailEngagementChart = null;
    }
    mailEngagementChart = new Chart(canvas.getContext("2d"), {
      type: "line",
      data: {
        labels: labels.map(function (d) { return String(d).slice(5); }),
        datasets: [
          {
            label: "Açılma",
            data: opens,
            borderColor: "#38bdf8",
            backgroundColor: "rgba(56,189,248,0.15)",
            tension: 0.35,
            fill: true,
            pointRadius: 2
          },
          {
            label: "Tıklama",
            data: clicks,
            borderColor: "#34d399",
            backgroundColor: "rgba(52,211,153,0.12)",
            tension: 0.35,
            fill: true,
            pointRadius: 2
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { labels: { color: "#9CA3AF", boxWidth: 12 } }
        },
        scales: {
          x: { ticks: { color: "#9CA3AF", maxRotation: 0 }, grid: { color: "rgba(31,41,55,0.8)" } },
          y: { beginAtZero: true, ticks: { color: "#9CA3AF", precision: 0 }, grid: { color: "rgba(31,41,55,0.8)" } }
        }
      }
    });
  }

  // —— Raporlar: tarih aralığı state'i (varsayılan: son 7 gün) ——
  // NOT: toISOString() UTC'ye çevirir — UTC+3 (TR) gibi dilimlerde gece
  // yarısına yakın anlarda tarihi 1 gün geriye kaydırabilir. Yerel takvim
  // bileşenleriyle (getFullYear/getMonth/getDate) string oluşturuyoruz.
  function mailLocalDateStr(x) {
    var mm = String(x.getMonth() + 1).padStart(2, "0");
    var dd = String(x.getDate()).padStart(2, "0");
    return x.getFullYear() + "-" + mm + "-" + dd;
  }
  var mailRepRange = (function () {
    var to = new Date();
    var from = new Date(); from.setDate(from.getDate() - 6);
    return { from: mailLocalDateStr(from), to: mailLocalDateStr(to), preset: "7d" };
  })();
  var mailRepFlatpickr = null;

  function mailRepDateParams() {
    return "&date_from=" + encodeURIComponent(mailRepRange.from) + "&date_to=" + encodeURIComponent(mailRepRange.to);
  }

  function mailRepFmtChange(pct) {
    if (pct === null || pct === undefined) return '<span class="muted">—</span>';
    var arrow = pct > 0 ? "▲" : (pct < 0 ? "▼" : "—");
    var cls = pct > 0 ? "mm-kpi-up" : (pct < 0 ? "mm-kpi-down" : "mm-kpi-flat");
    return '<span class="' + cls + '">' + arrow + " %" + Math.abs(pct).toFixed(1) + "</span> <span class=\"muted\">önceki döneme göre</span>";
  }

  function mailInitRepDateRangeUI() {
    var input = document.getElementById("mail-rep-daterange");
    if (input && typeof flatpickr !== "undefined" && !mailRepFlatpickr) {
      mailRepFlatpickr = flatpickr(input, {
        mode: "range",
        dateFormat: "Y-m-d",
        altInput: true,
        altFormat: "d.m.Y",
        defaultDate: [mailRepRange.from, mailRepRange.to],
        onChange: function (selectedDates) {
          if (selectedDates.length !== 2) return;
          mailRepRange = { from: mailLocalDateStr(selectedDates[0]), to: mailLocalDateStr(selectedDates[1]), preset: "custom" };
          document.querySelectorAll("[data-mail-rep-preset]").forEach(function (b) { b.classList.remove("is-active"); });
          mailLoadReports();
        }
      });
    }
    var presetBar = document.getElementById("mail-pane-reports");
    if (presetBar && !presetBar._mailRepPresetBound) {
      presetBar._mailRepPresetBound = true;
      presetBar.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-mail-rep-preset]");
        if (!btn) return;
        var preset = btn.getAttribute("data-mail-rep-preset");
        var to = new Date();
        var from = new Date();
        if (preset === "today") { /* from = to */ }
        else if (preset === "7d") { from.setDate(from.getDate() - 6); }
        else if (preset === "month") { from = new Date(to.getFullYear(), to.getMonth(), 1); }
        mailRepRange = { from: mailLocalDateStr(from), to: mailLocalDateStr(to), preset: preset };
        document.querySelectorAll("[data-mail-rep-preset]").forEach(function (b) {
          b.classList.toggle("is-active", b === btn);
        });
        if (mailRepFlatpickr) mailRepFlatpickr.setDate([mailRepRange.from, mailRepRange.to], false);
        mailLoadReports();
      });
    }
  }

  function mailRenderTeamUsage(res) {
    var card = document.getElementById("mail-team-usage-card");
    var body = document.getElementById("mail-team-usage-body");
    var head = document.getElementById("mail-team-usage-head");
    var note = document.getElementById("mail-team-usage-note");
    if (!card || !body) return;
    if (!mailCanManageMembers()) {
      card.hidden = true;
      return;
    }
    card.hidden = false;
    if (!res || !res.ok) {
      if (note) note.textContent = "";
      body.innerHTML = '<tr><td colspan="6" class="empty">' +
        esc((res && res.data && res.data.error) || "Ekip raporu alınamadı") + "</td></tr>";
      return;
    }
    var data = res.data || {};
    if (note) note.textContent = data.note || "";
    var showFirm = !!data.show_firm;
    if (head) {
      head.innerHTML = (showFirm ? "<th>Firma</th>" : "") +
        "<th>Kişi</th><th>Rol</th><th>Gönderilen mail</th><th>Giriş</th><th>Panel işlemi</th>";
    }
    var rows = data.rows || [];
    var cols = showFirm ? 6 : 5;
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="' + cols + '" class="empty">Bu ekipte listelenecek üye yok</td></tr>';
      return;
    }
    body.innerHTML = rows.map(function (r) {
      var name = r.display_name || r.username || "—";
      if (r.username && r.display_name && r.display_name !== r.username) {
        name += " (" + r.username + ")";
      }
      if (!r.active) name += " · pasif";
      return "<tr>" +
        (showFirm ? ("<td>" + esc(r.tenant_name || "—") + "</td>") : "") +
        "<td>" + esc(name) + "</td>" +
        "<td>" + esc(r.role_label || r.role || "—") + "</td>" +
        "<td>" + fmtNum(r.sent) + "</td>" +
        "<td>" + fmtNum(r.logins) + "</td>" +
        "<td>" + fmtNum(r.actions) + "</td></tr>";
    }).join("");
  }

  function mailLoadTeamUsage() {
    var card = document.getElementById("mail-team-usage-card");
    if (!card || !mailCanManageMembers()) {
      if (card) card.hidden = true;
      return Promise.resolve();
    }
    var url = "/api/mailing/reports/team-usage?date_from=" +
      encodeURIComponent(mailRepRange.from) + "&date_to=" + encodeURIComponent(mailRepRange.to);
    return mailApi(url).then(mailRenderTeamUsage);
  }

  function mailLoadReports() {
    mailInitRepDateRangeUI();
    mailLoadTeamUsage();
    var channel = (document.getElementById("mail-rep-channel") || {}).value || "";
    var status = (document.getElementById("mail-rep-status") || {}).value || "";
    var dateParams = mailRepDateParams();
    var url = "/api/mailing/sends?limit=300" + dateParams;
    if (channel) url += "&channel=" + encodeURIComponent(channel);
    if (status) url += "&status=" + encodeURIComponent(status);
    setText("mail-rep-range-label", mailRepRange.from === mailRepRange.to
      ? mailRepRange.from : (mailRepRange.from + " → " + mailRepRange.to));
    return Promise.all([
      mailApi("/api/mailing/reports/kpi?date_from=" + mailRepRange.from + "&date_to=" + mailRepRange.to),
      mailApi(url),
      mailApi("/api/mailing/reports/campaigns?" + dateParams.slice(1)),
      mailApi("/api/mailing/reports/engagement-timeline?" + dateParams.slice(1)),
      mailApi("/api/mailing/reports/summary?" + dateParams.slice(1))
    ]).then(function (results) {
      var kpiRes = results[0];
      var sendsRes = results[1];
      var analyticsRes = results[2];
      var timelineRes = results[3];
      var summaryRes = results[4];
      if (kpiRes && kpiRes.ok) {
        var cur = kpiRes.data.current || {};
        var chg = kpiRes.data.change_pct || {};
        setText("mail-kpi-gonderilen", fmtNum(cur.gonderilen));
        setText("mail-kpi-iletilen", fmtNum(cur.iletilen));
        setText("mail-kpi-acilan", fmtNum(cur.acilan));
        setText("mail-kpi-tiklanan", fmtNum(cur.tiklanan));
        var chgEl;
        chgEl = document.getElementById("mail-kpi-gonderilen-chg"); if (chgEl) chgEl.innerHTML = mailRepFmtChange(chg.gonderilen);
        chgEl = document.getElementById("mail-kpi-iletilen-chg"); if (chgEl) chgEl.innerHTML = mailRepFmtChange(chg.iletilen);
        chgEl = document.getElementById("mail-kpi-acilan-chg"); if (chgEl) chgEl.innerHTML = mailRepFmtChange(chg.acilan);
        chgEl = document.getElementById("mail-kpi-tiklanan-chg"); if (chgEl) chgEl.innerHTML = mailRepFmtChange(chg.tiklanan);
      }
      if (summaryRes && summaryRes.ok) {
        var byStatus = summaryRes.data.by_status || [];
        var realN = 0, simN = 0;
        byStatus.forEach(function (s) {
          if (s.status === "sent") realN = Number(s.cnt || 0);
          if (s.status === "simulated") simN = Number(s.cnt || 0);
        });
        setText("mail-kpi-iletilen-sub", "gerçek SMTP " + fmtNum(realN) + " · simüle " + fmtNum(simN));
      }
      if (timelineRes && timelineRes.ok) mailRenderEngagementChart(timelineRes.data);
      var atbody = document.getElementById("mail-rep-analytics");
      if (atbody) {
        var camps = (analyticsRes && analyticsRes.ok && analyticsRes.data.campaigns) || [];
        if (!camps.length) {
          atbody.innerHTML = '<tr><td colspan="17" class="empty">Kampanya yok</td></tr>';
        } else {
          atbody.innerHTML = camps.map(function (c) {
            var warn = "";
            if (c.oversend || c.dup_sends) {
              warn += ' <span title="Aynı kişiye birden fazla iletim kaydı (eski çift worker). Yeni kampanyalarda engellendi." style="color:#f87171;font-size:0.72rem;">çift gönderim +' +
                fmtNum(c.dup_sends || 0) + "</span>";
            }
            var errLine = (c.error || "").trim();
            var errHtml = errLine
              ? '<div class="muted" style="font-size:0.68rem;color:#fca5a5;max-width:220px;">' +
                esc(errLine.slice(0, 180)) + "</div>"
              : "";
            if (c.delivery_kind === "simulated") {
              warn += ' <span style="color:#fbbf24;font-size:0.72rem;" title="SMTP yok — kutu boş kalır">sadece simüle</span>';
            } else if (c.delivery_kind === "mixed") {
              warn += ' <span style="color:#fbbf24;font-size:0.72rem;">kısmen simüle</span>';
            }
            var delivCell = fmtNum(c.delivered_real != null ? c.delivered_real : c.delivered);
            if (c.delivered_simulated) {
              delivCell += ' <span class="muted" style="font-size:0.72rem;">+sim ' + fmtNum(c.delivered_simulated) + "</span>";
            }
            if (c.unique_delivered != null && c.unique_delivered !== c.delivered) {
              delivCell += ' <span class="muted">(' + fmtNum(c.unique_delivered) + " tekil)</span>";
            }
            return "<tr>" +
              "<td>" + esc(c.name) + warn + errHtml + "</td>" +
              "<td>" + esc(c.actor_label || "—") + "</td>" +
              "<td>" + mmStatusBadge(mailCampStatusLabel(c.status)) + "</td>" +
              "<td>" + fmtNum(c.recipient_count != null ? c.recipient_count : c.total_count) + "</td>" +
              "<td>" + delivCell + "</td>" +
              "<td>" + fmtNum(c.opened) + "</td>" +
              "<td>" + fmtNum(c.clicked) + "</td>" +
              "<td>" + esc(String(c.open_rate)) + "%</td>" +
              "<td>" + esc(String(c.click_rate)) + "%</td>" +
              "<td>" + fmtNum(c.sc_register) + "</td>" +
              "<td>" + mailFmtMoney(c.sc_deposit_total) + "</td>" +
              "<td>" + fmtNum(c.sc_ftd_count) + "</td>" +
              "<td>" + mailFmtMoney(c.sc_ftd_total) + "</td>" +
              "<td>" + mailFmtMoney(c.sc_withdraw_total) + "</td>" +
              "<td>" + mailFmtMoney(c.sc_bonus_total) + "</td>" +
              "<td>" + fmtNum(c.failed_count) + "</td>" +
              "<td>" + fmtNum(c.skipped_count) + "</td>" +
              '<td>' + mmIconBtn("mail-camp-detail-btn", "Detay", "eye",
                'data-id="' + esc(String(c.id)) + '" data-name="' + esc(c.name || "") + '"') + "</td></tr>";
          }).join("");
        }
      }
      var tbody = document.getElementById("mail-rep-table");
      if (!tbody) return;
      var rows = (sendsRes && sendsRes.ok && sendsRes.data.sends) || [];
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="8" class="empty">Gönderim yok</td></tr>';
        return;
      }
      tbody.innerHTML = rows.map(function (s) {
        var err = (s.error || "").trim();
        return "<tr>" +
          "<td>" + esc(fmtTime(s.created_at)) + "</td>" +
          "<td>" + esc(s.actor_label || "—") + "</td>" +
          "<td>" + esc(s.channel) + "</td>" +
          "<td>" + esc(s.to_email) + "</td>" +
          "<td>" + esc(s.subject) + "</td>" +
          "<td>" + mmStatusBadge(s.status) + "</td>" +
          "<td style=\"max-width:280px;font-size:0.78rem;color:#fca5a5;\">" +
            (err ? esc(err) : '<span class="muted">—</span>') + "</td>" +
          "<td>" + mmMsgIdCell(s.provider_msg_id) + "</td></tr>";
      }).join("");
    });
  }

  function mailLoadSettings() {
    // Domains listesini de çek (settings ile paralel)
    mailApi("/api/mailing/domains").then(function (res) {
      if (!res || !res.ok) return;
      mailDomains = res.data.domains || [];
      renderDomainsTable(mailDomains);
      renderSmtpConfigsTable(res.data.smtp_configs || []);
    });
    return mailApi("/api/mailing/settings").then(function (res) {
      if (!res || !res.ok) return;
      var s = res.data.settings || {};
      document.getElementById("mail-set-mode").value = s.provider_mode || "stub";
      document.getElementById("mail-set-host").value = s.smtp_host || "";
      document.getElementById("mail-set-port").value = s.smtp_port || "465";
      document.getElementById("mail-set-user").value = s.smtp_user || "";
      document.getElementById("mail-set-pass").value = "";
      document.getElementById("mail-set-default-domain").value = s.default_domain_id || "";
      var scAff = document.getElementById("mail-set-sc-affid");
      var scSub = document.getElementById("mail-set-sc-subid");
      if (scAff) scAff.value = s.smartico_affiliate_id || "";
      if (scSub) scSub.value = s.smartico_subid_param || "afp1";
      var scApiHost = document.getElementById("mail-set-sc-api-host");
      if (scApiHost) scApiHost.value = s.smartico_api_host || "";
      var scApiKeyInput = document.getElementById("mail-set-sc-api-key");
      if (scApiKeyInput) scApiKeyInput.value = "";
      setText("mail-set-sc-api-masked", s.smartico_api_key_masked || "—");
      setText(
        "mail-set-sc-api-status",
        s.smartico_api_configured
          ? "bağlı"
          : (s.smartico_api_error ? "hata: " + s.smartico_api_error : "yapılandırılmadı — kayıt/FTD verisi çekilemez")
      );
      setText("mail-set-webhook-masked", s.webhook_secret_masked || "—");
      setText("mail-set-pass-hint", s.smtp_password_set ? "Şifre kayıtlı (değiştirmek için yaz)" : "Şifre yok");
      updateProviderPill(s.provider_mode);
      var scrub = s.scrub || {};
      var elSmtp = document.getElementById("mail-scrub-smtp");
      if (elSmtp) elSmtp.checked = scrub.scrub_smtp_verify !== false && s.scrub_smtp_verify !== "0";
      var elRate = document.getElementById("mail-scrub-rate");
      if (elRate) elRate.value = scrub.scrub_rate_per_minute || s.scrub_rate_per_minute || 30;
      var elSkip = document.getElementById("mail-scrub-skip");
      if (elSkip) elSkip.value = scrub.scrub_skip_hours != null ? scrub.scrub_skip_hours : (s.scrub_skip_hours || 168);
      var elFrom = document.getElementById("mail-scrub-from");
      if (elFrom) elFrom.value = scrub.scrub_mail_from || s.scrub_mail_from || "";
      var elInv = document.getElementById("mail-scrub-suppress-invalid");
      if (elInv) elInv.checked = scrub.scrub_auto_suppress_invalid !== false && s.scrub_auto_suppress_invalid !== "0";
      var elDisp = document.getElementById("mail-scrub-suppress-disposable");
      if (elDisp) elDisp.checked = scrub.scrub_suppress_disposable !== false && s.scrub_suppress_disposable !== "0";
      var elRole = document.getElementById("mail-scrub-suppress-role");
      if (elRole) elRole.checked = !!(scrub.scrub_suppress_role || s.scrub_suppress_role === "1");
      var elCamp = document.getElementById("mail-scrub-camp-only");
      if (elCamp) elCamp.checked = !!(scrub.scrub_campaign_only_valid || s.scrub_campaign_only_valid === "1");
      var campOnly = document.getElementById("mail-camp-only-verified");
      if (campOnly && (scrub.scrub_campaign_only_valid || s.scrub_campaign_only_valid === "1")) {
        campOnly.checked = true;
      }
      var aliAkid = document.getElementById("mail-set-ali-akid");
      if (aliAkid) aliAkid.value = "";
      var aliSecret = document.getElementById("mail-set-ali-aksecret");
      if (aliSecret) aliSecret.value = "";
      var aliRegion = document.getElementById("mail-set-ali-region");
      if (aliRegion) aliRegion.value = s.alibaba_report_region || "ap-southeast-1";
      var aliEnabled = document.getElementById("mail-set-ali-enabled");
      if (aliEnabled) aliEnabled.checked = !!s.alibaba_report_enabled;
      setText("mail-set-ali-akid-masked", s.alibaba_report_ak_id_masked || "—");
      setText("mail-set-ali-last-sync", s.alibaba_report_last_sync ? fmtTime(s.alibaba_report_last_sync) : "henüz senkronlanmadı");
      var aliStatusTxt = "yapılandırılmadı";
      if (s.alibaba_report_configured) {
        aliStatusTxt = s.alibaba_report_verified
          ? (s.alibaba_report_enabled ? "doğrulandı · aktif" : "doğrulandı · pasif (senkron kapalı)")
          : "anahtar kayıtlı ama henüz test edilmedi — 'Bağlantıyı test et'e bas";
      } else if (s.alibaba_report_error) {
        aliStatusTxt = "hata: " + s.alibaba_report_error;
      }
      setText("mail-set-ali-status", aliStatusTxt);
    });
  }

  function mailDnsStatusBadges(d) {
    var parts = [];
    parts.push(d.spf_ok   ? '<span class="mm-badge mm-badge-ok" title="SPF kaydı doğrulandı">SPF ✓</span>'   : '<span class="mm-badge mm-badge-warn" title="SPF kaydı yok/doğrulanmadı">SPF —</span>');
    parts.push(d.dkim_ok  ? '<span class="mm-badge mm-badge-ok" title="DKIM kaydı doğrulandı">DKIM ✓</span>' : '<span class="mm-badge mm-badge-warn" title="DKIM kaydı yok/doğrulanmadı">DKIM —</span>');
    parts.push(d.dmarc_ok ? '<span class="mm-badge mm-badge-ok" title="DMARC kaydı doğrulandı">DMARC ✓</span>' : '<span class="mm-badge mm-badge-warn" title="DMARC kaydı yok/doğrulanmadı">DMARC —</span>');
    return parts.join(" ");
  }

  function mailHealthBar(score) {
    var pct = Math.max(0, Math.min(100, score || 0));
    var color = pct >= 80 ? "#22c55e" : pct >= 50 ? "#f59e0b" : "#ef4444";
    return '<div title="Sağlık skoru: ' + pct + '/100" style="display:flex;align-items:center;gap:6px;">' +
      '<div style="width:60px;height:6px;background:#2a2a2a;border-radius:3px;overflow:hidden;">' +
      '<div style="width:' + pct + '%;height:100%;background:' + color + ';"></div>' +
      '</div><span style="font-size:11px;color:' + color + ';">' + pct + '</span></div>';
  }

  function renderDomainsTable(domains) {
    var tbody = document.getElementById("mail-domains-table");
    if (!tbody) return;
    if (!domains || !domains.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty">Domain yok — sağ üstten ekle</td></tr>';
      return;
    }
    tbody.innerHTML = domains.map(function (d) {
      var from = (d.from_local || "noreply") + "@" + d.domain;
      var purposeBadge = (d.purpose || "bulk") === "tx"
        ? ' <span class="mm-badge mm-badge-info">OTP</span>'
        : "";
      var st = mmStatusBadge(d.status || "pending") + purposeBadge;
      var smtpBadge = d.smtp_config_id
        ? '<span class="mm-badge mm-badge-ok" title="SMTP config atandı">SMTP ✓</span>'
        : '<span class="mm-badge mm-badge-warn" title="SMTP config atanmadı">SMTP —</span>';
      var bounce = parseFloat(d.bounce_rate_7d || 0).toFixed(1);
      var bounceCls = bounce >= 5 ? "color:#ef4444;" : bounce >= 2 ? "color:#f59e0b;" : "color:#22c55e;";
      var checkedAt = d.dns_checked_at ? fmtTime(d.dns_checked_at) : "Hiç kontrol edilmedi";
      return "<tr>" +
        "<td><strong>" + esc(d.domain) + "</strong><br><small style='color:#888'>" + esc(from) + "</small></td>" +
        "<td>" + st + "</td>" +
        "<td>" + mailDnsStatusBadges(d) + " " + smtpBadge + "<br><small style='color:#666;font-size:10px'>" + esc(checkedAt) + "</small></td>" +
        "<td>" + mailHealthBar(d.health_score) + "</td>" +
        "<td style='" + bounceCls + "'>" + bounce + "%</td>" +
        "<td>" + esc(d.notes || "") + "</td>" +
        '<td class="mm-actions-cell">' +
          '<button type="button" class="btn btn-sm mail-check-domain-dns" data-id="' + d.id + '" title="DNS kontrol et" style="margin-right:4px">DNS</button>' +
          mmIconBtn("mail-edit-domain", "Domain düzenle", "edit", 'data-id="' + d.id + '"') +
          ' <button type="button" class="btn btn-sm mail-del-domain" data-id="' + d.id + '" data-name="' + esc(d.domain) + '" title="Domain sil" style="margin-left:4px">Sil</button>' +
        "</td></tr>";
    }).join("");
  }

  function renderSmtpConfigsTable(configs) {
    var tbody = document.getElementById("mail-smtp-configs-table");
    if (!tbody) return;
    if (!configs || !configs.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty">SMTP config yok — aşağıdan ekle</td></tr>';
      return;
    }
    tbody.innerHTML = configs.map(function (c) {
      var activeBadge = c.active ? '<span class="mm-badge mm-badge-ok">Aktif</span>' : '<span class="mm-badge mm-badge-off">Pasif</span>';
      var providerLabel = { generic: "Generic SMTP", alibaba: "Alibaba DirectMail", ses: "Amazon SES" }[c.provider] || c.provider;
      return "<tr>" +
        "<td><strong>" + esc(c.name) + "</strong></td>" +
        "<td>" + esc(providerLabel) + "</td>" +
        "<td>" + esc(c.host || "") + ":" + (c.port || 465) + "<br><small style='color:#888'>" + esc(c.username || "") + "</small></td>" +
        "<td>" + activeBadge + (c.password_set ? ' <span class="mm-badge mm-badge-ok">Şifre ✓</span>' : ' <span class="mm-badge mm-badge-warn">Şifre —</span>') + "</td>" +
        '<td class="mm-actions-cell">' +
          '<button type="button" class="btn btn-sm mail-test-smtp-config" data-id="' + c.id + '" style="margin-right:4px">Test</button>' +
          mmIconBtn("mail-edit-smtp-config", "SMTP config düzenle", "edit", 'data-id="' + c.id + '"') +
          ' <button type="button" class="btn btn-sm mail-del-smtp-config" data-id="' + c.id + '" data-name="' + esc(c.name) + '" style="margin-left:4px">Sil</button>' +
        "</td></tr>";
    }).join("");
  }

  function mailCheckDomainDns(domainId) {
    mailToast("DNS kontrol ediliyor…");
    mailApi("/api/mailing/domains/" + domainId + "/check-dns", { method: "POST" })
      .then(function (res) {
        if (!res || !res.ok) { mailToast((res && res.data && res.data.error) || "DNS kontrol başarısız"); return; }
        var d = res.data;
        var spf   = d.spf_ok   ? "✅ SPF"   : "❌ SPF (" + (d.spf_detail   || "bulunamadı") + ")";
        var dkim  = d.dkim_ok  ? "✅ DKIM"  : "❌ DKIM (" + (d.dkim_detail  || "bulunamadı") + ")";
        var dmarc = d.dmarc_ok ? "✅ DMARC" : "❌ DMARC (" + (d.dmarc_detail || "bulunamadı") + ")";
        mailToast(spf + " · " + dkim + " · " + dmarc, 6000);
        mailLoadSettings();
      });
  }

  function mailDeleteDomain(domainId, domainName) {
    if (!confirm("'" + domainName + "' adlı domain silinsin mi? Bu işlem geri alınamaz.")) return;
    mailApi("/api/mailing/domains/" + domainId, { method: "DELETE" })
      .then(function (res) {
        if (!res || !res.ok) { mailToast((res && res.data && res.data.error) || "Silinemedi"); return; }
        mailToast("Domain silindi: " + domainName);
        mailLoadSettings();
      });
  }

  function mailTestSmtpConfig(configId) {
    var testTo = prompt("Test maili gönderilsin mi? (Alıcı adresi girin, boş bırakın sadece bağlantı test edilsin)");
    if (testTo === null) return;
    mailToast("SMTP test ediliyor…");
    mailApi("/api/mailing/smtp-configs/" + configId + "/test", { method: "POST", body: { to: testTo } })
      .then(function (res) {
        if (!res) { mailToast("Test başarısız"); return; }
        if (res.data && res.data.ok) mailToast(res.data.message || "✅ Bağlantı başarılı");
        else mailToast("❌ " + ((res.data && res.data.error) || "Bağlantı başarısız"), 7000);
      });
  }

  function mailDeleteSmtpConfig(configId, name) {
    if (!confirm("'" + name + "' SMTP config silinsin mi?")) return;
    mailApi("/api/mailing/smtp-configs/" + configId, { method: "DELETE" })
      .then(function (res) {
        if (!res || !res.ok) { mailToast((res && res.data && res.data.error) || "Silinemedi"); return; }
        mailToast("SMTP config silindi: " + name);
        mailLoadSettings();
      });
  }

  function bindEvents() {
    window.addEventListener("beforeunload", function (e) {
      var sess = mailReadImportSession();
      if (mailImportBusy && sess && sess.phase === "upload") {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    var tabs = document.getElementById("mail-tabs");
    if (tabs) {
      tabs.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-mail-tab]");
        if (!btn) return;
        switchMailTab(btn.getAttribute("data-mail-tab"));
      });
    }

    bindClick("mail-rel-refresh", mailLoadRelations);
    bindClick("mail-rel-search", mailLoadRelationsPipeline);
    bindClick("mail-rel-recompute", function () {
      mailToast("Skorlar hesaplanıyor…");
      mailApi("/api/mailing/relations/recompute", { method: "POST", body: { limit: 400 }, timeoutMs: 120000 })
        .then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Hesaplanamadı");
            return;
          }
          mailToast(res.data.message || "Tamam");
          mailLoadRelations();
        });
    });
    bindClick("mail-rel-profile-close", function () {
      mailRelContactId = null;
      var card = document.getElementById("mail-rel-profile-card");
      if (card) card.hidden = true;
    });
    bindClick("mail-rel-save-life", function () {
      if (!mailRelContactId) return;
      mailApi("/api/mailing/relations/contacts/" + mailRelContactId + "/lifecycle", {
        method: "PATCH",
        body: {
          lifecycle: (document.getElementById("mail-rel-lifecycle") || {}).value,
          crm_owner: (document.getElementById("mail-rel-owner") || {}).value || ""
        }
      }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Kaydedilemedi");
          return;
        }
        mailToast("CRM kaydı güncellendi");
        mailRenderRelProfile(res.data.contact);
        mailLoadRelationsPipeline();
      });
    });
    bindClick("mail-rel-note-btn", function () {
      if (!mailRelContactId) return;
      var body = ((document.getElementById("mail-rel-note") || {}).value || "").trim();
      if (!body) { mailToast("Not yaz"); return; }
      mailApi("/api/mailing/relations/contacts/" + mailRelContactId + "/notes", {
        method: "POST",
        body: { body: body }
      }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Not eklenemedi");
          return;
        }
        document.getElementById("mail-rel-note").value = "";
        mailToast("Not kaydedildi");
        mailRenderRelProfile(res.data.contact);
      });
    });
    bindClick("mail-rel-task-btn", function () {
      if (!mailRelContactId) return;
      var title = ((document.getElementById("mail-rel-task-title") || {}).value || "").trim();
      if (!title) { mailToast("Görev başlığı yaz"); return; }
      var due = ((document.getElementById("mail-rel-task-due") || {}).value || "").trim();
      if (due && due.length === 16) due += ":00";
      mailApi("/api/mailing/relations/contacts/" + mailRelContactId + "/tasks", {
        method: "POST",
        body: { title: title, due_at: due || null }
      }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Görev eklenemedi");
          return;
        }
        document.getElementById("mail-rel-task-title").value = "";
        mailToast("Görev eklendi");
        mailRenderRelProfile(res.data.contact);
        mailLoadRelations();
      });
    });
    document.addEventListener("click", function (e) {
      var chip = e.target.closest(".mail-rel-life-chip");
      if (chip) {
        var life = chip.getAttribute("data-life") || "";
        var filter = document.getElementById("mail-rel-life-filter");
        if (filter) filter.value = life;
        mailLoadRelationsPipeline();
        return;
      }
      var openBtn = e.target.closest(".mail-rel-open");
      if (openBtn) {
        mailOpenRelProfile(Number(openBtn.getAttribute("data-id")));
        return;
      }
      var doneBtn = e.target.closest(".mail-rel-task-done");
      if (doneBtn) {
        var tid = doneBtn.getAttribute("data-id");
        mailApi("/api/mailing/relations/tasks/" + tid, { method: "PATCH", body: { status: "done" } })
          .then(function (res) {
            if (!res || !res.ok) {
              mailToast((res && res.data && res.data.error) || "Güncellenemedi");
              return;
            }
            if (mailRelContactId) mailOpenRelProfile(mailRelContactId);
            mailLoadRelations();
          });
      }
    });
    var relQ = document.getElementById("mail-rel-q");
    if (relQ) {
      relQ.addEventListener("keydown", function (e) {
        if (e.key === "Enter") mailLoadRelationsPipeline();
      });
    }

    var cForm = document.getElementById("mail-contact-form");
    if (cForm) {
      cForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var body = mailCollectContactFormBody();
        if (!body.email) { mailToast("E-posta gerekli"); return; }
        var editId = (document.getElementById("mail-c-id").value || "").trim();
        // Modal artık SADECE mevcut kontak düzenlemek için açılır (yeni kontak
        // ekleme sürükle-bırak dosya yükleme üzerinden yapılır) — editId her
        // zaman set olmalı, ama savunmacı olarak POST fallback'i bırakıldı.
        var req = editId
          ? mailApi("/api/mailing/contacts/" + editId, { method: "PATCH", body: body })
          : mailApi("/api/mailing/contacts", { method: "POST", body: body });
        req.then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || (editId ? "Güncellenemedi" : "Eklenemedi"));
            return;
          }
          mailResetContactForm();
          mailToast(editId ? "Kontak güncellendi" : "Kontak eklendi");
          mailLoadContactStats();
          mailLoadContacts();
          mailLoadTags();
        });
      });
    }
    bindClick("mail-c-cancel", mailResetContactForm);
    bindClick("mail-c-close-x", mailResetContactForm);
    var contactOverlay = document.getElementById("mail-contact-edit-overlay");
    if (contactOverlay) {
      contactOverlay.addEventListener("click", function (e) {
        if (e.target === contactOverlay) mailResetContactForm();
      });
    }
    bindClick("mail-tpl-download-btn", function () {
      window.open("/api/mailing/contacts/import/template", "_blank");
    });
    var bulkForm = document.getElementById("mail-bulk-import-form");
    var dropzone = document.getElementById("mail-bulk-dropzone");
    var fileInput = document.getElementById("mail-bulk-file");
    var fileList = document.getElementById("mail-bulk-file-list");
    var mailBulkPickedFiles = [];
    function mailRenderDropFiles() {
      if (!fileList) return;
      var files = mailBulkPickedFiles.length
        ? mailBulkPickedFiles
        : (fileInput && fileInput.files ? Array.prototype.slice.call(fileInput.files) : []);
      mailBulkPickedFiles = files;
      if (!files.length) {
        fileList.innerHTML = "";
        return;
      }
      fileList.innerHTML = files.map(function (f) {
        return '<div class="mm-dropzone-file"><span>' + esc(f.name) + "</span><span class=\"muted\">" +
          esc(fmtBytes(f.size)) + "</span></div>";
      }).join("");
    }
    if (dropzone && fileInput) {
      dropzone.addEventListener("click", function (e) {
        if (e.target === fileInput) return;
        fileInput.click();
      });
      ["dragenter", "dragover"].forEach(function (ev) {
        dropzone.addEventListener(ev, function (e) {
          e.preventDefault();
          e.stopPropagation();
          dropzone.classList.add("dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (ev) {
        dropzone.addEventListener(ev, function (e) {
          e.preventDefault();
          e.stopPropagation();
          dropzone.classList.remove("dragover");
        });
      });
      dropzone.addEventListener("drop", function (e) {
        var dt = e.dataTransfer;
        if (!dt || !dt.files || !dt.files.length) return;
        mailBulkPickedFiles = Array.prototype.slice.call(dt.files);
        mailRenderDropFiles();
      });
      fileInput.addEventListener("change", function () {
        mailBulkPickedFiles = fileInput.files ? Array.prototype.slice.call(fileInput.files) : [];
        mailRenderDropFiles();
      });
    }
    if (bulkForm) {
      mailUpdateBulkFormState();
      bulkForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var tagInput = document.getElementById("mail-bulk-tag");
        var files = mailBulkPickedFiles.length
          ? mailBulkPickedFiles
          : (fileInput && fileInput.files ? Array.prototype.slice.call(fileInput.files) : []);
        if (!files.length) { mailToast("Önce bir CSV veya XLSX dosyası seç"); return; }
        var tag = (tagInput.value || "").trim();
        var accepted = [];
        files.forEach(function (file) {
          var err = mailValidateImportFile(file);
          if (err) { mailToast(file.name + ": " + err + ", atlandı"); return; }
          accepted.push(file);
        });
        if (!accepted.length) return;
        accepted.forEach(function (file) { mailEnqueueImport(file, tag); });
        if (fileInput) fileInput.value = "";
        mailBulkPickedFiles = [];
        tagInput.value = "";
        mailRenderDropFiles();
      });
    }
    var contactsSub = document.getElementById("mail-contacts-subnav");
    if (contactsSub) {
      contactsSub.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-contacts-tab]");
        if (!btn) return;
        e.preventDefault();
        mailContactsHubTab = btn.getAttribute("data-contacts-tab") || "crm";
        // mailing view açık kalsın; sidebar Kontak'ta kalsın
        var mailingView = document.getElementById("mm-view-mailing");
        var platView = document.getElementById("mm-view-platform");
        if (mailingView) mailingView.hidden = false;
        if (platView) platView.hidden = true;
        switchMailTab(mailContactsHubTab);
      });
    }
    document.addEventListener("click", function (e) {
      var copyBtn = e.target.closest(".mm-copy-msgid");
      if (!copyBtn) return;
      var val = copyBtn.getAttribute("data-copy") || "";
      if (!val) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(val).then(function () { mailToast("Msg ID kopyalandı"); });
      } else {
        mailToast(val);
      }
    });
    bindClick("mail-bulk-cancel", function () {
      if (mailImportActiveXhr) {
        try { mailImportActiveXhr.abort(); } catch (e) { /* ignore */ }
        mailImportActiveXhr = null;
        mailImportBusy = false;
        mailImportCurrentJobId = null;
        mailClearImportSession();
        mailBulkSetError("Yükleme iptal edildi.", "");
        mailUpdateBulkFormState();
        mailStartNextImport();
        mailToast("Yükleme iptal edildi");
        return;
      }
      if (!mailImportCurrentJobId) return;
      mailApi("/api/mailing/contacts/import/cancel/" + mailImportCurrentJobId, { method: "POST" }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "İptal edilemedi");
          return;
        }
        mailToast("İptal isteği gönderildi, kısa süre içinde duracak…");
      });
    });
    bindClick("mail-import-dismiss", function () {
      if (mailImportCurrentJobId) mailDismissImportJob(mailImportCurrentJobId);
      var errBox = document.getElementById("mail-import-error-box");
      if (errBox) errBox.hidden = true;
      var summaryBox = document.getElementById("mail-import-summary");
      if (summaryBox) summaryBox.hidden = true;
      if (!mailImportBusy) {
        mailSetImportDashboard({ phase: "idle" });
        var progBox = document.getElementById("mail-bulk-progress");
        if (progBox) progBox.hidden = true;
        mailBulkResetBar();
        mailFetchImportHistoryOnly();
      } else {
        mailSetImportDashboard({
          phase: mailImportCurrentJobId ? "processing" : "uploading",
          title: "Yükleme sürüyor",
          sub: "Hata kutusu kapatıldı — işlem arka planda devam ediyor.",
          showProgress: true,
          showError: false
        });
      }
    });
    bindClick("mail-contacts-refresh", function (e) {
      var btn = e && e.currentTarget;
      if (btn) btn.disabled = true;
      mailLoadContacts();
      mailLoadTags();
      mailLoadContactStats({ refresh: true }).finally(function () {
        if (btn) btn.disabled = false;
      });
    });
    bindClick("mail-crm-tag-refresh", function (e) {
      var btn = e && e.currentTarget;
      if (btn) btn.disabled = true;
      var hint = document.getElementById("mail-crm-tag-stats-hint");
      if (hint) hint.textContent = "Özet yenileniyor…";
      mailLoadContactStats({ refresh: true }).then(function () {
        if (hint) hint.textContent = "Aynı kontak birden fazla etikette sayılabilir";
      }).finally(function () {
        if (btn) btn.disabled = false;
      });
    });
    bindClick("mail-contacts-select-page", function () {
      document.querySelectorAll(".mail-contact-check").forEach(function (el) { el.checked = true; });
      mailUpdateContactSelectionCount();
      var n = document.querySelectorAll(".mail-contact-check:checked").length;
      mailToast(n ? (n + " kontak seçildi") : "Seçilecek kontak yok");
    });

    var contactsTable = document.getElementById("mail-contacts-table");
    if (contactsTable) {
      contactsTable.addEventListener("change", function (e) {
        if (e.target && e.target.classList && e.target.classList.contains("mail-contact-check")) {
          mailUpdateContactSelectionCount();
        }
      });
    }

    function mailSelectedContactIds() {
      return Array.prototype.map.call(
        document.querySelectorAll(".mail-contact-check:checked"),
        function (el) { return Number(el.value); }
      ).filter(Boolean);
    }

    function mailRunBulkTag(action) {
      var statusEl = document.getElementById("mail-tag-move-status");
      var scopeMode = mailGetMoveScope();
      var fromTag = mailGetMoveFromTag();
      var toTag = mailGetMoveToTag();
      var ids = mailSelectedContactIds();
      var body = { action: action, from_tag: fromTag, to_tag: toTag };
      if (scopeMode === "all") {
        body.match_tag = fromTag || ((document.getElementById("mail-contact-tag-filter") || {}).value || "");
        if (!body.match_tag) {
          mailToast("Soldan kaynak etiket seç");
          return;
        }
        if (action === "add") body.from_tag = body.match_tag;
      } else if (ids.length) {
        body.contact_ids = ids;
      } else {
        mailToast("Alttaki tabloda kişi işaretle — veya «Kaynak etiketteki herkes»i seç");
        return;
      }
      if (action === "add" && !toTag) { mailToast("Sağdan hedef etiket seç"); return; }
      if (action === "remove" && !fromTag) { mailToast("Soldan kaldırılacak kaynak etiket seç"); return; }
      if (action === "move" && (!fromTag || !toTag)) { mailToast("Soldan kaynak, sağdan hedef seç"); return; }

      var scope = scopeMode === "all"
        ? ("«" + (body.match_tag || fromTag) + "» içindeki HERKES")
        : (ids.length + " seçili kişi");
      var label = action === "move" ? ("Taşı: " + fromTag + " → " + toTag)
        : (action === "add" ? ("Kopyala / ekle: " + toTag) : ("Kaldır: " + fromTag));
      if (!confirm(label + "\nKapsam: " + scope + "\nDevam?")) return;
      if (statusEl) statusEl.textContent = "İşleniyor…";
      mailApi("/api/mailing/contacts/tags/bulk", { method: "POST", body: body, timeoutMs: 300000 })
        .then(function (res) {
          if (!res || !res.ok) {
            var err = (res && res.data && res.data.error) || "İşlem başarısız";
            if (statusEl) statusEl.textContent = err;
            mailToast(err);
            return;
          }
          var msg = (res.data && res.data.message) || "Tamam";
          if (statusEl) statusEl.textContent = msg;
          mailToast(msg);
          mailLoadTags();
          mailLoadContactStats();
          mailLoadContacts();
        });
    }

    bindClick("mail-tag-move-btn", function () { mailRunBulkTag("move"); });
    bindClick("mail-tag-add-btn", function () { mailRunBulkTag("add"); });
    bindClick("mail-tag-remove-btn", function () { mailRunBulkTag("remove"); });

    document.querySelectorAll('input[name="mail-tag-scope"]').forEach(function (r) {
      r.addEventListener("change", mailUpdateMoveSummary);
    });
    var moveToNew = document.getElementById("mail-tag-move-to-new");
    if (moveToNew) {
      moveToNew.addEventListener("input", function () {
        var toEl = document.getElementById("mail-tag-move-to");
        if (toEl && moveToNew.value.trim()) toEl.value = "";
        mailRenderTagPickLists();
      });
    }
    document.addEventListener("click", function (e) {
      var fromItem = e.target.closest("#mail-tag-from-list .mail-tag-pick-item");
      if (fromItem) {
        var fromName = fromItem.getAttribute("data-tag") || "";
        var fromEl = document.getElementById("mail-tag-move-from");
        if (fromEl) fromEl.value = fromName;
        mailRenderTagPickLists();
        return;
      }
      var toItem = e.target.closest("#mail-tag-to-list .mail-tag-pick-item");
      if (toItem) {
        var toName = toItem.getAttribute("data-tag") || "";
        var toEl = document.getElementById("mail-tag-move-to");
        var neu = document.getElementById("mail-tag-move-to-new");
        if (toEl) toEl.value = toName;
        if (neu) neu.value = "";
        mailRenderTagPickLists();
      }
    });

    bindClick("mail-tag-cleanup-btn", function () {
      if (!confirm("0 kontaklı tüm etiketler silinsin mi?")) return;
      var st = document.getElementById("mail-tag-manage-status");
      if (st) st.textContent = "Temizleniyor…";
      mailApi("/api/mailing/tags/cleanup", { method: "POST", timeoutMs: 300000 }).then(function (res) {
        var msg = (res && res.data && res.data.message) || ((res && res.ok) ? "Tamam" : "Hata");
        if (st) st.textContent = msg;
        mailToast(msg);
        mailLoadTags();
        mailLoadContactStats();
      });
    });

    document.addEventListener("click", function (e) {
      var openTag = e.target.closest(".mail-tag-open-btn");
      if (openTag) {
        var openName = openTag.getAttribute("data-tag") || "";
        if (openName) mailOpenContactPicker({ mode: "manage", tags: [openName] });
        return;
      }
      var delTag = e.target.closest(".mail-tag-delete-btn");
      if (!delTag) return;
      var name = delTag.getAttribute("data-tag") || "";
      var count = Number(delTag.getAttribute("data-count") || 0);
      if (!name) return;
      var force = false;
      if (count > 0) {
        if (!confirm("«" + name + "» etiketinde " + fmtNum(count) + " kontak var.\nKontaklardan da kaldırıp etiketi tamamen silmek istiyor musun?")) {
          return;
        }
        force = true;
      } else if (!confirm("«" + name + "» silinsin mi?")) {
        return;
      }
      var st = document.getElementById("mail-tag-manage-status");
      if (st) st.textContent = "Siliniyor…";
      mailApi("/api/mailing/tags/delete", {
        method: "POST",
        body: { name: name, force: force },
        timeoutMs: 300000
      }).then(function (res) {
        if (!res || !res.ok) {
          var err = (res && res.data && res.data.error) || "Silinemedi";
          if (st) st.textContent = err;
          mailToast(err);
          return;
        }
        var msg = (res.data && res.data.message) || "Silindi";
        if (st) st.textContent = msg;
        mailToast(msg);
        mailLoadTags();
        mailLoadContactStats();
        mailLoadContacts();
      });
    });

    mailPickerBindUi();

    var tagCreateForm = document.getElementById("mail-tag-create-form");
    if (tagCreateForm) {
      tagCreateForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var name = (document.getElementById("mail-tag-create-name").value || "").trim();
        if (!name) return;
        mailApi("/api/mailing/tags", { method: "POST", body: { name: name } }).then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Etiket oluşturulamadı");
            return;
          }
          mailToast("Etiket oluşturuldu: " + name);
          document.getElementById("mail-tag-create-name").value = "";
          mailLoadTags().then(function () {
            ["mail-bulk-tag", "mail-c-tags", "mail-tag-move-to"].forEach(function (id) {
              var el = document.getElementById(id);
              if (el) el.value = name;
            });
            mailRenderTagPickLists();
          });
          mailLoadContactStats();
        });
      });
    }

    var qEl = document.getElementById("mail-contact-q");
    if (qEl) qEl.addEventListener("input", debounce(mailLoadContacts, 300));
    var tagEl = document.getElementById("mail-contact-tag-filter");
    if (tagEl) tagEl.addEventListener("change", function () {
      var selected = tagEl.value || "";
      var fromEl = document.getElementById("mail-tag-move-from");
      if (fromEl && selected) fromEl.value = selected;
      mailRenderTagPickLists();
      var list = document.getElementById("mail-crm-tag-stats-list");
      if (list) {
        list.querySelectorAll(".mail-tag-stat").forEach(function (btn) {
          var name = btn.getAttribute("data-mail-tag-filter") || "";
          if (selected && name === selected) btn.classList.add("is-active");
          else btn.classList.remove("is-active");
        });
      }
      mailLoadContacts();
    });

    document.addEventListener("click", function (e) {
      var teamPw = e.target.closest(".mail-team-password");
      if (teamPw) {
        var pwName = teamPw.getAttribute("data-username") || "üye";
        var pwId = teamPw.getAttribute("data-id");
        var nextPw = prompt("«" + pwName + "» için yeni şifre (en az 8 karakter):", "");
        if (nextPw == null) return;
        if (String(nextPw).length < 8) {
          mailToast("Şifre en az 8 karakter olmalı.");
          return;
        }
        mailApi("/api/mailing/team/members/" + pwId + "/password", {
          method: "POST",
          body: { password: nextPw }
        }).then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Şifre güncellenemedi");
            return;
          }
          mailToast(pwName + " şifresi güncellendi. İlk girişte yenilemesi istenir.");
        });
        return;
      }
      var teamClose = e.target.closest(".mail-team-close");
      if (teamClose) {
        var closeName = teamClose.getAttribute("data-username") || "üye";
        if (!confirm("«" + closeName + "» girişi kapatılsın mı? Bu hesap panele giremez. Gönderim geçmişi durur.")) return;
        mailApi("/api/mailing/team/members/" + teamClose.getAttribute("data-id") + "/close", {
          method: "POST"
        }).then(function (res) {
          mailTeamFinish(res, closeName + " girişi kapatıldı.", "Giriş kapatılamadı");
        });
        return;
      }
      var teamOpen = e.target.closest(".mail-team-open");
      if (teamOpen) {
        var openName = teamOpen.getAttribute("data-username") || "üye";
        if (!confirm("«" + openName + "» girişi tekrar açılsın mı?")) return;
        mailApi("/api/mailing/team/members/" + teamOpen.getAttribute("data-id") + "/open", {
          method: "POST"
        }).then(function (res) {
          mailTeamFinish(res, openName + " girişi açıldı.", "Giriş açılamadı");
        });
        return;
      }
      var teamDel = e.target.closest(".mail-team-delete");
      if (teamDel) {
        var delName = teamDel.getAttribute("data-username") || "üye";
        if (!confirm("«" + delName + "» hesabı silinsin mi? Giriş kalkar ve bu geri alınamaz. Gönderim geçmişi silinmez.")) return;
        mailApi("/api/mailing/team/members/" + teamDel.getAttribute("data-id"), {
          method: "DELETE"
        }).then(function (res) {
          mailTeamFinish(res, delName + " hesabı silindi. Gönderim geçmişi duruyor.", "Hesap silinemedi");
        });
        return;
      }
      var tagBtn = e.target.closest("[data-mail-tag-filter]");
      if (tagBtn) {
        var tagName = tagBtn.getAttribute("data-mail-tag-filter") || "";
        var filterEl = document.getElementById("mail-contact-tag-filter");
        var next = "";
        if (filterEl) {
          next = (filterEl.value === tagName) ? "" : tagName;
          filterEl.value = next;
        }
        var fromEl = document.getElementById("mail-tag-move-from");
        if (fromEl && next) fromEl.value = next;
        mailRenderTagPickLists();
        var list = document.getElementById("mail-crm-tag-stats-list");
        if (list) {
          list.querySelectorAll(".mail-tag-stat").forEach(function (btn) {
            var name = btn.getAttribute("data-mail-tag-filter") || "";
            if (next && name === next) btn.classList.add("is-active");
            else btn.classList.remove("is-active");
          });
        }
        mailLoadContacts();
        return;
      }
      var editC = e.target.closest(".mail-edit-contact");
      if (editC) {
        mailEditContact(editC.getAttribute("data-id"));
        return;
      }
      var delC = e.target.closest(".mail-del-contact");
      if (delC) {
        if (!confirm("Kontak silinsin mi?")) return;
        mailApi("/api/mailing/contacts/" + delC.getAttribute("data-id"), { method: "DELETE" })
          .then(function (res) {
            if (!res || !res.ok) {
              mailToast((res && res.data && res.data.error) || "Kontak silinemedi.");
              return;
            }
            mailLoadContactStats();
            mailLoadContacts();
          });
        return;
      }
      var viewT = e.target.closest(".mail-view-tpl");
      if (viewT) {
        var vid = Number(viewT.getAttribute("data-id"));
        var vt = mailTemplates.find(function (x) { return x.id === vid; });
        if (vt) openTplViewModal(vt);
        return;
      }
      var editT = e.target.closest(".mail-edit-tpl");
      if (editT) {
        var tid = Number(editT.getAttribute("data-id"));
        var t = mailTemplates.find(function (x) { return x.id === tid; });
        if (!t) return;
        document.getElementById("mail-tpl-id").value = t.id;
        document.getElementById("mail-tpl-name").value = t.name || "";
        document.getElementById("mail-tpl-subject").value = t.subject || "";
        document.getElementById("mail-tpl-html").value = t.html_body || "";
        document.getElementById("mail-tpl-text").value = t.text_body || "";
        mailFillTplOwnerSelect(t.owner_user_id || "");
        setText("mail-tpl-form-title", "Şablon düzenle #" + t.id);
        setTplMode(mailTplIsHtml(t) ? "html" : "simple");
        refreshTplPreview();
        var editorCard = document.querySelector(".mail-tpl-editor-card");
        if (editorCard) try { editorCard.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (e2) {}
        return;
      }
      var delT = e.target.closest(".mail-del-tpl");
      if (delT) {
        if (!confirm("Şablon silinsin mi?")) return;
        mailApi("/api/mailing/templates/" + delT.getAttribute("data-id"), { method: "DELETE" })
          .then(function (res) {
            if (!res || !res.ok) {
              mailToast((res && res.data && res.data.error) || "Şablon silinemedi.");
              return;
            }
            mailToast("Şablon silindi");
            mailLoadTemplates();
          });
        return;
      }
      var queueC = e.target.closest(".mail-queue-camp");
      if (queueC) {
        var sendNow = queueC.getAttribute("data-now") === "1";
        var qMsg = sendNow
          ? "Kampanya şimdi arka planda gönderilsin mi?"
          : "Kampanya zamanlanmış saatte başlasın mı?";
        if (!confirm(qMsg)) return;
        mailApi("/api/mailing/campaigns/" + queueC.getAttribute("data-id") + "/queue", {
          method: "POST",
          body: { send_now: sendNow },
          timeoutMs: 60000
        }).then(function (res) {
          mailToast((res && res.data && res.data.message) || (res && res.ok ? "Kuyruğa alındı" : ((res && res.data && res.data.error) || "Hata")));
          refreshAccountQuota();
          mailLoadCampaigns();
        });
        return;
      }
      var pauseC = e.target.closest(".mail-pause-camp");
      if (pauseC) {
        mailApi("/api/mailing/campaigns/" + pauseC.getAttribute("data-id") + "/pause", { method: "POST" })
          .then(function (res) {
            mailToast((res && res.ok) ? "Duraklatıldı" : ((res && res.data && res.data.error) || "Olmadı"));
            mailLoadCampaigns();
          });
        return;
      }
      var resumeC = e.target.closest(".mail-resume-camp");
      if (resumeC) {
        mailApi("/api/mailing/campaigns/" + resumeC.getAttribute("data-id") + "/resume", { method: "POST" })
          .then(function (res) {
            mailToast((res && res.ok) ? "Devam ediyor" : ((res && res.data && res.data.error) || "Olmadı"));
            refreshAccountQuota();
            mailLoadCampaigns();
          });
        return;
      }
      var retryC = e.target.closest(".mail-retry-camp");
      if (retryC) {
        if (!confirm("Başarısız alıcılar yeniden kuyruğa alınsın mı?")) return;
        mailApi("/api/mailing/campaigns/" + retryC.getAttribute("data-id") + "/retry-failed", { method: "POST" })
          .then(function (res) {
            mailToast((res && res.ok) ? "Retry başladı" : ((res && res.data && res.data.error) || "Olmadı"));
            refreshAccountQuota();
            mailLoadCampaigns();
          });
        return;
      }
      var cancelC = e.target.closest(".mail-cancel-camp");
      if (cancelC) {
        if (!confirm("Kampanya iptal edilsin mi? Devam eden gönderimler durur.")) return;
        mailApi("/api/mailing/campaigns/" + cancelC.getAttribute("data-id") + "/cancel", { method: "POST" })
          .then(function (res) {
            mailToast((res && res.ok) ? "İptal isteği alındı" : ((res && res.data && res.data.error) || "İptal edilemedi"));
            mailLoadCampaigns();
          });
        return;
      }
      var delCamp = e.target.closest(".mail-del-camp");
      if (delCamp) {
        if (!confirm("Kampanya silinsin mi?")) return;
        mailApi("/api/mailing/campaigns/" + delCamp.getAttribute("data-id"), { method: "DELETE" })
          .then(function (res) {
            if (!res || !res.ok) {
              mailToast((res && res.data && res.data.error) || "Kampanya silinemedi.");
              return;
            }
            mailToast("Kampanya silindi");
            mailLoadCampaigns();
          });
        return;
      }
      var testSmtp = e.target.closest(".mail-test-smtp-config");
      if (testSmtp) { mailTestSmtpConfig(Number(testSmtp.getAttribute("data-id"))); return; }
      var delSmtp = e.target.closest(".mail-del-smtp-config");
      if (delSmtp) { mailDeleteSmtpConfig(Number(delSmtp.getAttribute("data-id")), delSmtp.getAttribute("data-name") || ""); return; }
      var checkDns = e.target.closest(".mail-check-domain-dns");
      if (checkDns) { mailCheckDomainDns(Number(checkDns.getAttribute("data-id"))); return; }
      var delDom = e.target.closest(".mail-del-domain");
      if (delDom) { mailDeleteDomain(Number(delDom.getAttribute("data-id")), delDom.getAttribute("data-name") || ""); return; }
      var editD = e.target.closest(".mail-edit-domain");
      if (editD) {
        var did = Number(editD.getAttribute("data-id"));
        var d = (mailDomains || []).find(function (x) { return x.id === did; });
        if (!d) return;
        // SMTP config seçeneklerini doldur
        var smtpSel = document.getElementById("mail-new-domain-smtp");
        if (smtpSel) {
          mailApi("/api/mailing/smtp-configs").then(function (r) {
            if (!r || !r.ok) return;
            var opts = '<option value="">— Seç —</option>';
            (r.data.smtp_configs || []).forEach(function (c) { opts += '<option value="' + c.id + '">' + esc(c.name) + '</option>'; });
            smtpSel.innerHTML = opts;
            if (d.smtp_config_id) smtpSel.value = d.smtp_config_id;
          });
        }
        var fw = document.getElementById("mail-domain-form-wrap");
        if (fw) {
          document.getElementById("mail-new-domain").value = d.domain || "";
          document.getElementById("mail-new-domain").disabled = true;
          document.getElementById("mail-new-domain-from-name").value = d.from_name || "";
          document.getElementById("mail-new-domain-from-local").value = d.from_local || "noreply";
          document.getElementById("mail-new-domain-notes").value = d.notes || "";
          var pur = document.querySelector('input[name="mail-new-domain-purpose"][value="' + ((d.purpose || "bulk") === "tx" ? "tx" : "bulk") + '"]');
          if (pur) pur.checked = true;
          fw.dataset.editId = did;
          fw.style.display = "";
          fw.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        return;
      }

      var editSmtp = e.target.closest(".mail-edit-smtp-config");
      if (editSmtp) {
        var cid = Number(editSmtp.getAttribute("data-id"));
        mailApi("/api/mailing/smtp-configs").then(function (r) {
          if (!r || !r.ok) return;
          var c = (r.data.smtp_configs || []).find(function (x) { return x.id === cid; });
          if (!c) return;
          var fw = document.getElementById("mail-smtp-config-form-wrap");
          if (!fw) return;
          document.getElementById("mail-smtp-config-id").value = c.id;
          document.getElementById("mail-smtp-cfg-name").value = c.name || "";
          document.getElementById("mail-smtp-cfg-provider").value = c.provider || "generic";
          document.getElementById("mail-smtp-cfg-host").value = c.host || "";
          document.getElementById("mail-smtp-cfg-port").value = c.port || 465;
          document.getElementById("mail-smtp-cfg-user").value = c.username || "";
          document.getElementById("mail-smtp-cfg-pass").value = "";
          document.getElementById("mail-smtp-cfg-quota").value = c.daily_quota || 50000;
          document.getElementById("mail-smtp-cfg-tls").checked = !!c.use_tls;
          document.getElementById("mail-smtp-cfg-notes").value = c.notes || "";
          document.getElementById("mail-smtp-config-form-title").textContent = "SMTP Profili Düzenle: " + c.name;
          fw.style.display = "";
          fw.scrollIntoView({ behavior: "smooth", block: "nearest" });
        });
        return;
      }
    });

    bindClick("mail-tpl-mode-simple", function () { setTplMode("simple"); });
    bindClick("mail-tpl-mode-html", function () { setTplMode("html"); });
    bindClick("mail-tpl-insert-name", function () { insertAtCursor(activeTplEditor(), "{{name}}"); refreshTplPreview(); });
    bindClick("mail-tpl-insert-email", function () { insertAtCursor(activeTplEditor(), "{{email}}"); refreshTplPreview(); });
    bindClick("mail-tpl-insert-link", function () {
      var url = (document.getElementById("mail-tpl-link-url").value || "").trim();
      if (!url) { mailToast("Önce hedef URL yaz"); return; }
      if (!/^https?:\/\//i.test(url)) url = "https://" + url;
      var isSc = (document.getElementById("mail-tpl-link-smartico") || {}).checked;
      insertAtCursor(activeTplEditor(), "{{link:" + (isSc ? "sc:" : "") + url + "}}");
      refreshTplPreview();
    });

    var htmlEl = document.getElementById("mail-tpl-html");
    if (htmlEl) htmlEl.addEventListener("input", debounce(refreshTplPreview, 250));
    var tplFile = document.getElementById("mail-tpl-file");
    if (tplFile) {
      tplFile.addEventListener("change", function () {
        var file = tplFile.files && tplFile.files[0];
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function () {
          var text = String(reader.result || "");
          document.getElementById("mail-tpl-html").value = text;
          if (!document.getElementById("mail-tpl-name").value.trim()) {
            document.getElementById("mail-tpl-name").value = (file.name || "sablon").replace(/\.(html?|txt)$/i, "");
          }
          setTplMode("html");
          refreshTplPreview();
          mailToast("HTML dosyası editöre alındı. Üyeyi seçip kaydet.");
        };
        reader.onerror = function () { mailToast("Dosya okunamadı"); };
        reader.readAsText(file);
      });
    }
    var teamForm = document.getElementById("mail-team-add-form");
    if (teamForm) {
      teamForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var hint = document.getElementById("mail-team-hint");
        var username = document.getElementById("mail-team-username").value.trim();
        var password = document.getElementById("mail-team-password").value;
        var display = document.getElementById("mail-team-display").value.trim();
        mailApi("/api/mailing/team/members", {
          method: "POST",
          body: { username: username, password: password, display_name: display, role: "member" }
        }).then(function (res) {
          if (!res || !res.ok) {
            var err = (res && res.data && res.data.error) || "Üye eklenemedi";
            if (hint) hint.textContent = err;
            mailToast(err);
            return;
          }
          if (hint) hint.textContent = username + " eklendi. Giriş: firma-slug/" + username + " (ör. makrocall/" + username + "). İlk girişte şifre yenilenir.";
          teamForm.reset();
          mailTeamMembers = null;
          mailTeamMembersTenant = null;
          mailLoadTeamMembers();
          mailToast("Üye paneli açıldı: " + username);
        });
      });
    }
    bindClick("mail-team-refresh", function () {
      mailTeamMembers = null;
      mailTeamMembersTenant = null;
      mailLoadTeamMembers();
    });
    var textEl = document.getElementById("mail-tpl-text");
    if (textEl) textEl.addEventListener("input", debounce(function () {
      if (mailTplMode === "html") refreshTplPreview();
    }, 250));

    var tplForm = document.getElementById("mail-tpl-form");
    if (tplForm) {
      tplForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var id = document.getElementById("mail-tpl-id").value;
        var body = {
          name: document.getElementById("mail-tpl-name").value.trim(),
          subject: document.getElementById("mail-tpl-subject").value.trim(),
          html_body: document.getElementById("mail-tpl-html").value,
          text_body: document.getElementById("mail-tpl-text").value,
          sync_html_from_text: mailTplMode === "simple"
        };
        if (mailTplMode === "simple") {
          // HTML'i sunucu üretsin
          body.html_body = body.html_body || "";
        }
        var ownerSel = document.getElementById("mail-tpl-owner");
        var ownerWrap = document.getElementById("mail-tpl-owner-wrap");
        if (ownerSel && ownerWrap && !ownerWrap.hidden && ownerSel.value) {
          body.owner_user_id = Number(ownerSel.value);
        }
        var req = id
          ? mailApi("/api/mailing/templates/" + id, { method: "PATCH", body: body })
          : mailApi("/api/mailing/templates", { method: "POST", body: body });
        req.then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Kaydedilemedi");
            return;
          }
          var ownerName = "";
          if (body.owner_user_id && mailTeamMembers) {
            var own = mailTeamMembers.find(function (u) { return Number(u.id) === Number(body.owner_user_id); });
            ownerName = own ? (own.display_name || own.username) : "";
          }
          mailToast(ownerName ? ("Şablon " + ownerName + " paneline yazıldı") : "Şablon kaydedildi");
          if (res.data.template) {
            document.getElementById("mail-tpl-id").value = res.data.template.id;
            document.getElementById("mail-tpl-html").value = res.data.template.html_body || "";
            document.getElementById("mail-tpl-text").value = res.data.template.text_body || "";
            setText("mail-tpl-form-title", "Şablon düzenle #" + res.data.template.id);
          }
          mailLoadTemplates();
          refreshTplPreview();
        });
      });
    }
    bindClick("mail-tpl-reset", function () {
      document.getElementById("mail-tpl-id").value = "";
      document.getElementById("mail-tpl-form").reset();
      mailFillTplOwnerSelect("");
      setText("mail-tpl-form-title", "Yeni şablon");
      setTplMode("simple");
      refreshTplPreview();
    });
    bindClick("mail-tpl-refresh", mailLoadTemplates);
    bindClick("mail-tpl-wipe-all", function () {
      if (!confirm("Tüm mail şablonları silinsin mi? Kampanya/IVR şablon bağlantıları boşalır. Geri alınamaz.")) return;
      mailApi("/api/mailing/templates/wipe-all", { method: "POST", timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Silinemedi");
          return;
        }
        mailToast(res.data.message || "Şablonlar silindi");
        if (typeof mailLoadTemplates === "function") mailLoadTemplates();
      });
    });
    bindClick("mail-tpl-reseed", function () {
      mailToast("Makrobet şablonları güncelleniyor…");
      mailApi("/api/mailing/templates/reseed", { method: "POST", timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Yüklenemedi");
          return;
        }
        mailToast((res.data && res.data.message) || "Tamam");
        mailLoadTemplates();
      });
    });
    document.querySelectorAll(".mail-tpl-filter").forEach(function (btn) {
      btn.addEventListener("click", function () {
        mailTplListFilter = btn.getAttribute("data-tpl-filter") || "all";
        document.querySelectorAll(".mail-tpl-filter").forEach(function (b) {
          b.classList.toggle("is-active", b === btn);
        });
        mailRenderTemplateTable();
      });
    });
    bindClick("mail-tpl-view-close", closeTplViewModal);
    var viewModal = document.getElementById("mail-tpl-view-modal");
    if (viewModal) {
      viewModal.addEventListener("click", function (e) {
        if (e.target === viewModal) closeTplViewModal();
      });
    }
    bindClick("mail-tpl-test-send", function () {
      var id = document.getElementById("mail-tpl-id").value;
      var email = (document.getElementById("mail-tpl-test-email").value || "").trim();
      if (!id) {
        mailToast("Önce şablonu kaydet");
        return;
      }
      if (!email) {
        mailToast("Test e-postası yaz");
        return;
      }
      mailApi("/api/mailing/templates/" + id + "/test-send", {
        method: "POST",
        body: { email: email }
      }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Test gönderilemedi");
          return;
        }
        var n = (res.data.tracked_links || []).length;
        mailToast((res.data.message || "OK") + (n ? " · " + n + " takip linki" : ""));
      });
    });

    function mailCampWhenMode() {
      var el = document.querySelector('input[name="mail-camp-when"]:checked');
      return (el && el.value) || "now";
    }

    function mailSyncCampWhenUI() {
      var when = mailCampWhenMode();
      var wrap = document.getElementById("mail-camp-schedule-wrap");
      var sched = document.getElementById("mail-camp-schedule");
      var btn = document.getElementById("mail-camp-submit");
      if (wrap) wrap.hidden = when !== "schedule";
      if (when !== "schedule" && sched) sched.value = "";
      if (btn) btn.textContent = when === "schedule" ? "Zamanla ve oluştur" : "Oluştur ve gönder";
    }

    function mailCampSelectionPayload() {
      var maxEl = document.getElementById("mail-camp-max");
      var maxVal = maxEl && maxEl.value ? Number(maxEl.value) : null;
      var rateEl = document.getElementById("mail-camp-rate");
      var rateVal = rateEl && rateEl.value ? Number(rateEl.value) : 120;
      var onlyV = document.getElementById("mail-camp-only-verified");
      var mode = mailCampRecipientMode();
      var tags = mode === "tag" ? mailCampSelectedTags() : [];
      var picks = mailReadCampSelectedIds();
      var when = mailCampWhenMode();
      var scheduledLocal = when === "schedule"
        ? ((document.getElementById("mail-camp-schedule") || {}).value || "").trim()
        : "";
      var scheduled = scheduledLocal ? mailScheduleLocalToUtcIso(scheduledLocal) : "";
      var body = {
        recipient_mode: mode,
        tag_filter: tags.join(", "),
        tag_filters: tags,
        max_recipients: maxVal,
        rate_per_minute: rateVal || 120,
        scheduled_at: scheduled,
        send_mode: when,
        exclude_previously_sent: document.getElementById("mail-camp-exclude-sent").checked,
        only_verified: onlyV ? !!onlyV.checked : false
      };
      if (mode === "selected") {
        body.contact_ids = picks;
      } else if (mode === "tag" && picks.length) {
        // Karışık: tam etiketler ∪ manuel seçimler
        body.contact_ids = picks;
      }
      if (mode === "manual") {
        body.manual_emails = (document.getElementById("mail-camp-manual-emails") || {}).value || "";
      }
      return body;
    }

    document.querySelectorAll('input[name="mail-camp-recipient-mode"]').forEach(function (radio) {
      radio.addEventListener("change", mailSyncCampRecipientModeUI);
    });
    mailSyncCampRecipientModeUI();
    document.querySelectorAll('input[name="mail-camp-when"]').forEach(function (radio) {
      radio.addEventListener("change", mailSyncCampWhenUI);
    });
    mailSyncCampWhenUI();

    var manualBox = document.getElementById("mail-camp-manual-emails");
    if (manualBox) {
      manualBox.addEventListener("input", function () {
        var hint = document.getElementById("mail-manual-count");
        if (!hint) return;
        var uniq = {};
        String(manualBox.value || "").split(/[\s,;]+/).forEach(function (p) {
          p = (p || "").trim().toLowerCase();
          if (p) uniq[p] = true;
        });
        var n = Object.keys(uniq).length;
        hint.textContent = n
          ? (fmtNum(n) + " adres. Gönder’e basınca bozuklar Alibaba’ya gitmez, raporda Başarısız yazar. Temizler gider.")
          : "Adres yapıştır. Gönder’e basınca bozuklar Alibaba’ya gitmez, raporda Başarısız yazar. Temizler gider.";
      });
    }

    var campTagList = document.getElementById("mail-camp-tag-list");
    if (campTagList) {
      campTagList.addEventListener("change", function (e) {
        if (e.target && e.target.matches('input[type="checkbox"]')) {
          mailSyncCampTagHidden();
          mailSyncCampPickHint();
        }
      });
    }
    mailCampPickFromTag = mailReadCampPickSource();
    mailFillCampPickSource();
    mailSyncCampPickHint();
    bindClick("mail-camp-tag-all", function () {
      var box = document.getElementById("mail-camp-tag-list");
      if (!box) return;
      box.querySelectorAll('input[type="checkbox"]').forEach(function (el) { el.checked = true; });
      mailSyncCampTagHidden();
    });
    bindClick("mail-camp-tag-none", function () {
      var box = document.getElementById("mail-camp-tag-list");
      if (!box) return;
      box.querySelectorAll('input[type="checkbox"]').forEach(function (el) { el.checked = false; });
      mailSyncCampTagHidden();
    });

    bindClick("mail-contacts-to-campaign", function () {
      var ids = mailSelectedContactIds();
      if (!ids.length) {
        mailToast("Önce listeden kontak seç");
        return;
      }
      mailWriteCampSelectedIds(ids);
      mailToast(fmtNum(ids.length) + " kontak kampanyaya hazır");
      var modeSel = document.querySelector('input[name="mail-camp-recipient-mode"][value="selected"]');
      if (modeSel) {
        modeSel.checked = true;
        mailSyncCampRecipientModeUI();
      }
      switchMailTab("campaigns");
    });

    var campForm = document.getElementById("mail-camp-form");
    if (campForm) {
      campForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var pill = document.getElementById("mail-provider-pill");
        var pillTxt = pill ? String(pill.textContent || "").toLowerCase() : "";
        if (pillTxt.indexOf("stub") >= 0) {
          if (!confirm(
            "Sağlayıcı STUB modunda — mailler gerçek SMTP’ye çıkmaz, sadece simüle edilir.\n\n" +
            "Yine de kampanyayı oluşturmak istiyor musun? (Gerçek gönderim için Ayarlar → SMTP)"
          )) return;
        }
        var body = mailCampSelectionPayload();
        body.name = document.getElementById("mail-camp-name").value.trim();
        body.template_id = Number(document.getElementById("mail-camp-tpl").value);
        var domSel = document.getElementById("mail-camp-domain");
        var domVal = domSel ? String(domSel.value || "auto") : "auto";
        if (!domVal || domVal === "auto") {
          body.auto_domain = true;
          body.domain_id = null;
        } else {
          body.auto_domain = false;
          body.domain_id = Number(domVal);
        }
        body.notes = document.getElementById("mail-camp-notes").value.trim();
        if (!body.template_id) {
          mailToast("Şablon seçin");
          return;
        }
        if (!body.auto_domain && !body.domain_id) {
          mailToast("Domain seçin veya Otomatik bırakın");
          return;
        }
        var when = mailCampWhenMode();
        if (when === "schedule") {
          if (!body.scheduled_at) {
            mailToast("Zamanla seçili — gönderim zamanı seç");
            return;
          }
          var schedMs = Date.parse(body.scheduled_at);
          if (!schedMs || isNaN(schedMs)) {
            mailToast("Zaman okunamadı — tekrar seç");
            return;
          }
          if (schedMs <= Date.now() + 45000) {
            mailToast("Zamanlama en az ~1 dk sonrası olmalı (şimdi göndermek için «Hemen» seç)");
            return;
          }
        }
        var submitBtn = campForm.querySelector('button[type="submit"]');
        var submitLabel = submitBtn ? submitBtn.textContent : "";
        function mailCampSubmitReset() {
          if (!submitBtn) return;
          submitBtn.disabled = false;
          submitBtn.textContent = submitLabel || (mailCampWhenMode() === "schedule" ? "Zamanla ve oluştur" : "Oluştur ve gönder");
        }
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = when === "schedule" ? "Zamanlanıyor…" : "Oluşturuluyor…";
        }
        mailToast(when === "schedule" ? "Kampanya zamanlanıyor…" : "Kampanya oluşturuluyor — büyük listede 1–2 dk sürebilir");
        mailEnsureTenant().then(function (tid) {
          if (window.MAIL_STANDALONE && window.MAIL_IS_SUPERADMIN && !tid && !window.MAIL_TENANT_ID) {
            mailToast("Üstten Aktif tenant seç (örn. makro), sonra tekrar dene");
            mailCampSubmitReset();
            return null;
          }
          return mailApi("/api/mailing/campaigns", { method: "POST", body: body, timeoutMs: 180000 });
        }).then(function (res) {
          if (!res) {
            mailCampSubmitReset();
            return null;
          }
          if (!res.ok) {
            mailCampSubmitReset();
            mailToast((res.data && res.data.error) || ("Oluşturulamadı (HTTP " + res.status + ")"));
            return null;
          }
          var camp = res.data.campaign || {};
          var campId = camp.id;
          if (!campId) {
            mailCampSubmitReset();
            mailToast("Kampanya oluştu ama id yok");
            return null;
          }
          if (submitBtn) submitBtn.textContent = "Kuyruğa alınıyor…";
          // Hemen / zamanla → kuyruğa al
          return mailApi("/api/mailing/campaigns/" + campId + "/queue", {
            method: "POST",
            body: { send_now: when === "now" },
            timeoutMs: 60000
          }).then(function (qRes) {
            mailCampSubmitReset();
            if (!qRes || !qRes.ok) {
              mailToast(
                "Taslak oluştu (#" + campId + ") ama kuyruk hatası: " +
                ((qRes && qRes.data && qRes.data.error) || "bilinmiyor")
              );
              refreshAccountQuota();
              mailLoadCampaigns();
              return;
            }
            var pre = "";
            if (camp.clean_count != null || camp.rejected_count) {
              pre = fmtNum(camp.clean_count || 0) + " temiz gidecek";
              if (camp.rejected_count) pre += " · " + fmtNum(camp.rejected_count) + " bozuk başarısız";
              if (camp.skipped_precheck) pre += " · " + fmtNum(camp.skipped_precheck) + " atlandı";
              pre += " — ";
            }
            mailToast(pre + (qRes.data.message || ("Kampanya #" + campId + " hazır")));
            refreshAccountQuota();
            mailWriteCampSelectedIds([]);
            mailWriteCampPickSource("");
            campForm.reset();
            document.getElementById("mail-camp-exclude-sent").checked = true;
            document.getElementById("mail-camp-rate").value = "120";
            var modeManual = document.querySelector('input[name="mail-camp-recipient-mode"][value="manual"]');
            if (modeManual) modeManual.checked = true;
            var whenNow = document.querySelector('input[name="mail-camp-when"][value="now"]');
            if (whenNow) whenNow.checked = true;
            mailSyncCampRecipientModeUI();
            mailSyncCampWhenUI();
            mailFillCampTagSelect();
            var hint = document.getElementById("mail-camp-preview-hint");
            if (hint) hint.textContent = "";
            mailLoadCampaigns();
          });
        }).catch(function () {
          mailCampSubmitReset();
          mailToast("Kampanya isteği patladı — tekrar dene");
        });
      });
    }
    bindClick("mail-camp-preview", function () {
      var hint = document.getElementById("mail-camp-preview-hint");
      var btn = document.getElementById("mail-camp-preview");
      if (window._mailCampPreviewBusy) return;
      window._mailCampPreviewBusy = true;
      if (btn) btn.disabled = true;
      if (hint) hint.textContent = "Hesaplanıyor…";
      mailEnsureTenant().then(function (tid) {
        if (window.MAIL_STANDALONE && window.MAIL_IS_SUPERADMIN && !tid && !window.MAIL_TENANT_ID) {
          if (hint) hint.textContent = "Üstten tenant (makro) seç — sonra tekrar dene";
          return null;
        }
        return mailApi("/api/mailing/campaigns/select-preview", {
          method: "POST",
          body: mailCampSelectionPayload(),
          timeoutMs: 90000,
          retries: 2
        });
      }).then(function (res) {
          window._mailCampPreviewBusy = false;
          if (btn) btn.disabled = false;
          if (!hint) return;
          if (!res) return;
          if (!res.ok) {
            hint.textContent = (res.data && res.data.error) || "Hesaplanamadı — tekrar dene (tenant seçili mi?)";
            return;
          }
          var total = res.data.matching_count;
          var totalUnknown = total == null;
          var willAttach = res.data.will_attach != null ? res.data.will_attach : total;
          var tags = res.data.tag_filters || [];
          var breakdown = res.data.tag_breakdown || [];
          var manualN = res.data.manual_selected || 0;
          var approxBit = res.data.approx ? " (yaklaşık)" : "";
          if (res.data.manual_rejected != null) {
            hint.innerHTML = "Temiz: <strong>" + fmtNum(total || 0) + "</strong> gidecek · bozuk: <strong>" +
              fmtNum(res.data.manual_rejected || 0) + "</strong> raporda Başarısız, gönderilmez";
            return;
          }
          var html = totalUnknown
            ? "Filtreye uyan: <strong>?</strong> (sayı zaman aşımı — gönderimde daha önce gidenler yine düşer)"
            : ("Filtreye uyan: <strong>" + fmtNum(total) + "</strong>" + approxBit + " kişi");
          if (willAttach != null) {
            html += " · eklenecek: <strong>" + fmtNum(willAttach) + "</strong> kişi";
          }
          if (res.data.remaining_unknown) {
            html += ' <span class="muted">· kalan havuz tam sayılamadı; oluşturunca hariç tutma uygulanır</span>';
          }
          if (manualN && tags.length) {
            html += ' <span class="muted">· karışık: ' + fmtNum(manualN) + " manuel + etiket birleşimi</span>";
          } else if (manualN && !tags.length) {
            html += ' <span class="muted">· yalnız manuel seçim</span>';
          }
          if (breakdown.length) {
            var remainMap = {};
            var totalMap = {};
            var takeMap = {};
            var hasTake = false;
            var anyApprox = false;
            breakdown.forEach(function (x) {
              remainMap[x.tag] = x.count;
              if (x.tag_total != null) totalMap[x.tag] = x.tag_total;
              if (x.will_take != null) {
                takeMap[x.tag] = x.will_take;
                hasTake = true;
              }
              if (x.approx) anyApprox = true;
            });
            var tagNames = breakdown.map(function (x) { return x.tag; });
            if (hasTake && (tags.length > 1 || (res.data.max_recipients && willAttach !== total))) {
              html += "<br><strong>Bu gönderimde:</strong> " + mailFormatTagBreakdown(tagNames, takeMap) +
                ' <span class="muted">kişi eklenecek' +
                (res.data.max_recipients ? (" (maks " + fmtNum(res.data.max_recipients) + ")") : "") +
                "</span>";
            }
            html += "<br><span class=\"muted\"><strong>Kalan (filtreli):</strong> " +
              mailFormatTagBreakdown(tagNames, remainMap);
            if (Object.keys(totalMap).length) {
              html += "<br><strong>Etikette (ham):</strong> " + mailFormatTagBreakdown(tagNames, totalMap) +
                " — bu sayı düşmez; daha önce gönderilenler yukarıdaki kalandan çıkar";
            }
            if (tags.length > 1) {
              html += " · birleşim (OR)" +
                (anyApprox ? ", sayılar yaklaşık olabilir" : "") +
                "; aynı kişi iki etikette olabilir";
            }
            html += "</span>";
          }
          var exemptTags = res.data.exclude_sent_exempt_tags || [];
          if (!exemptTags.length && breakdown.length) {
            exemptTags = breakdown.filter(function (x) { return x.exclude_sent_exempt; })
              .map(function (x) { return x.tag; });
          }
          if (exemptTags.length) {
            html += '<br><span class="muted">Önceden gönderilmiş filtresinden muaf: ' +
              exemptTags.map(function (t) { return esc(t); }).join(", ") +
              " · limit dolsa bile bu etiketler önce eklenir</span>";
            if (res.data.priority_guaranteed) {
              html += ' <span class="muted">(~' + fmtNum(res.data.priority_guaranteed) + " kişi öncelikli)</span>";
            }
            if (res.data.priority_truncated) {
              html += '<br><span style="color:var(--amber,#d97706)">Uyarı: max alıcı, test etiketinden küçük — test adresleri de kısılacak.</span>';
            }
          } else if (!breakdown.length && tags.length) {
            html += " · etiket: " + esc(tags.join(", "));
          }
          hint.innerHTML = html;
        }).catch(function () {
          window._mailCampPreviewBusy = false;
          if (btn) btn.disabled = false;
          if (hint) hint.textContent = "Hesaplama hatası — tekrar dene";
        });
    });
    bindClick("mail-quota-refresh", function () {
      refreshAccountQuota();
      refreshDomainCapacity();
    });
    bindClick("mail-camp-refresh", mailLoadCampaigns);

    var ivrForm = document.getElementById("mail-ivr-form");
    if (ivrForm) {
      ivrForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var id = document.getElementById("mail-ivr-rule-id").value;
        if (!id) { mailToast("Kural bulunamadı"); return; }
        mailApi("/api/mailing/ivr/rules/" + id, {
          method: "PATCH",
          body: {
            name: document.getElementById("mail-ivr-name").value.trim(),
            template_id: Number(document.getElementById("mail-ivr-tpl").value) || null,
            domain_id: Number(document.getElementById("mail-ivr-domain").value) || null,
            delay_seconds: Number(document.getElementById("mail-ivr-delay").value) || 0,
            active: document.getElementById("mail-ivr-active").checked
          }
        }).then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Kaydedilemedi");
            return;
          }
          mailToast("IVR kuralı kaydedildi");
          mailLoadIvr();
        });
      });
    }
    bindClick("mail-ivr-refresh", mailLoadIvr);
    bindClick("mail-rep-refresh", mailLoadReports);
    bindClick("mail-rep-analytics-refresh", mailLoadReports);
    bindClick("mail-delivery-alert-go", function () {
      switchMailTab("settings");
    });
    bindClick("mail-camp-detail-close", mailCloseCampDetailModal);
    bindClick("mail-camp-detail-copy", function () {
      var emails = mailCampDetailVisibleRows().map(function (r) { return r.email; }).filter(Boolean);
      if (!emails.length) { mailToast("Kopyalanacak e-posta yok"); return; }
      var text = emails.join("\n");
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () {
          mailToast(fmtNum(emails.length) + " e-posta kopyalandı");
        }).catch(function () { mailToast("Kopyalanamadı"); });
      } else {
        mailToast("Kopyala desteklenmiyor");
      }
    });
    var campFilt = document.getElementById("mail-camp-detail-filters");
    if (campFilt) {
      campFilt.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-camp-eng]");
        if (!btn) return;
        _mailCampDetailEng = btn.getAttribute("data-camp-eng") || "all";
        mailRenderCampDetailTable();
      });
    }
    var campDetailModal = document.getElementById("mail-camp-detail-modal");
    if (campDetailModal) {
      campDetailModal.addEventListener("click", function (e) {
        if (e.target === campDetailModal) mailCloseCampDetailModal();
      });
    }
    document.addEventListener("click", function (e) {
      var btn = e.target.closest(".mail-camp-detail-btn");
      if (!btn) return;
      var id = Number(btn.getAttribute("data-id"));
      if (!id) return;
      mailOpenCampDetail(id, btn.getAttribute("data-name") || "");
    });
    bindClick("mail-contacts-export", function () {
      var tag = (document.getElementById("mail-contact-tag-filter") || {}).value || "";
      var url = "/api/mailing/contacts/export?limit=50000";
      if (tag) url += "&tag=" + encodeURIComponent(tag);
      window.open(url, "_blank");
    });
    bindClick("mail-scrub-start", function () { mailStartScrub({}); });
    bindClick("mail-scrub-tag-all", function () {
      var box = document.getElementById("mail-scrub-tag-list");
      if (!box) return;
      box.querySelectorAll('input[type="checkbox"]').forEach(function (el) { el.checked = true; });
      mailSyncScrubTagHidden();
    });
    bindClick("mail-scrub-tag-none", function () {
      var box = document.getElementById("mail-scrub-tag-list");
      if (!box) return;
      box.querySelectorAll('input[type="checkbox"]').forEach(function (el) { el.checked = false; });
      mailSyncScrubTagHidden();
    });
    var scrubTagList = document.getElementById("mail-scrub-tag-list");
    if (scrubTagList && !scrubTagList._mailBound) {
      scrubTagList._mailBound = true;
      scrubTagList.addEventListener("change", function (e) {
        if (e.target && e.target.matches && e.target.matches('input[type="checkbox"]')) {
          mailSyncScrubTagHidden();
        }
      });
    }
    bindClick("mail-scrub-force-reset", function () {
      if (!confirm("Takılı / yarım kalmış tüm temizlik işlerini iptal et?")) return;
      mailApi("/api/mailing/contacts/scrub/force-reset", { method: "POST", timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Sıfırlanamadı");
          return;
        }
        if (mailScrubPollTimer) { clearTimeout(mailScrubPollTimer); mailScrubPollTimer = null; }
        mailScrubJobId = null;
        mailToast("Sıfırlandı (" + ((res.data && res.data.cancelled) || 0) + " iş) — şimdi Listeyi temizle");
        mailApplyScrubUi(null);
      });
    });
    bindClick("mm-scrub-banner-go", function () {
      if (window.mmNavigate) window.mmNavigate("contacts");
      else mailNavigate("contacts");
      setTimeout(function () {
        var el = document.getElementById("mail-scrub-progress");
        if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
      }, 200);
    });
    bindClick("mm-scrub-banner-cancel", function () {
      if (!mailScrubJobId) {
        mailResumeScrubIfActive();
        return;
      }
      if (!confirm("Liste temizliğini iptal et?")) return;
      mailApi("/api/mailing/contacts/scrub/cancel/" + mailScrubJobId, { method: "POST" }).then(function (res) {
        if (!res || !res.ok) mailToast((res && res.data && res.data.error) || "İptal edilemedi");
        else mailToast("İptal isteniyor…");
      });
    });
    bindClick("mail-scrub-selected", function () {
      var ids = Array.prototype.map.call(
        document.querySelectorAll(".mail-contact-check:checked"),
        function (el) { return Number(el.value); }
      ).filter(Boolean);
      if (!ids.length) { mailToast("Önce kontak seç"); return; }
      mailStartScrub({ contact_ids: ids });
    });
    bindClick("mail-scrub-cancel", function () {
      if (!mailScrubJobId) return;
      mailApi("/api/mailing/contacts/scrub/cancel/" + mailScrubJobId, { method: "POST" }).then(function (res) {
        if (!res || !res.ok) mailToast((res && res.data && res.data.error) || "İptal edilemedi");
        else mailToast("İptal isteniyor…");
      });
    });
    bindClick("mail-scrub-resume", function () {
      var btn = document.getElementById("mail-scrub-resume");
      var id = btn && btn.getAttribute("data-id");
      if (!id) {
        mailToast("Devam edilecek iş yok");
        return;
      }
      if (!confirm("Temizlik #" + id + " kaldığı yerden devam etsin mi?")) return;
      if (btn) btn.disabled = true;
      mailApi("/api/mailing/contacts/scrub/resume/" + id, { method: "POST", timeoutMs: 30000 }).then(function (res) {
        if (btn) btn.disabled = false;
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Devam ettirilemedi");
          return;
        }
        mailToast(res.data.message || ("#" + id + " devam ediyor"));
        mailPollScrubJob(Number(id));
      });
    });
    var scrubForm = document.getElementById("mail-scrub-settings-form");
    if (scrubForm) {
      scrubForm.addEventListener("submit", function (e) {
        e.preventDefault();
        mailApi("/api/mailing/settings", {
          method: "PATCH",
          body: {
            scrub_smtp_verify: document.getElementById("mail-scrub-smtp").checked,
            scrub_rate_per_minute: String(document.getElementById("mail-scrub-rate").value || 30),
            scrub_skip_hours: String(document.getElementById("mail-scrub-skip").value || 168),
            scrub_mail_from: (document.getElementById("mail-scrub-from").value || "").trim(),
            scrub_auto_suppress_invalid: document.getElementById("mail-scrub-suppress-invalid").checked,
            scrub_suppress_disposable: document.getElementById("mail-scrub-suppress-disposable").checked,
            scrub_suppress_role: document.getElementById("mail-scrub-suppress-role").checked,
            scrub_campaign_only_valid: document.getElementById("mail-scrub-camp-only").checked
          }
        }).then(function (res) {
          if (!res || !res.ok) { mailToast("Kaydedilemedi"); return; }
          mailToast("Temizleme ayarları kaydedildi");
          mailLoadSettings();
        });
      });
    }
    var ch = document.getElementById("mail-rep-channel");
    if (ch) ch.addEventListener("change", mailLoadReports);
    var st = document.getElementById("mail-rep-status");
    if (st) st.addEventListener("change", mailLoadReports);

    var setForm = document.getElementById("mail-settings-form");
    if (setForm) {
      setForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var body = {
          provider_mode: document.getElementById("mail-set-mode").value,
          smtp_host: document.getElementById("mail-set-host").value.trim(),
          smtp_port: document.getElementById("mail-set-port").value.trim(),
          smtp_user: document.getElementById("mail-set-user").value.trim(),
          default_domain_id: document.getElementById("mail-set-default-domain").value.trim()
        };
        var pw = document.getElementById("mail-set-pass").value;
        if (pw) body.smtp_password = pw;
        mailApi("/api/mailing/settings", { method: "PATCH", body: body }).then(function (res) {
          if (!res || !res.ok) {
            mailToast("Kaydedilemedi");
            return;
          }
          mailToast("Ayarlar kaydedildi");
          mailLoadSettings();
        });
      });
    }
    bindClick("mail-set-test-smtp", function () {
      var hint = document.getElementById("mail-set-test-hint");
      if (hint) {
        hint.textContent = "SMTP login deneniyor (birkaç host/user)…";
        hint.style.color = "";
      }
      var domId = Number((document.getElementById("mail-set-default-domain") || {}).value || 0) || null;
      var body = {
        domain_id: domId,
        smtp_host: (document.getElementById("mail-set-host") || {}).value || "",
        smtp_port: (document.getElementById("mail-set-port") || {}).value || "465",
        smtp_user: (document.getElementById("mail-set-user") || {}).value || "",
        probe_hosts: true,
        save_working: true
      };
      var typedPw = (document.getElementById("mail-set-pass") || {}).value || "";
      if (typedPw) body.smtp_password = typedPw;
      mailApi("/api/mailing/settings/test-smtp", {
        method: "POST",
        body: body,
        timeoutMs: 90000
      }).then(function (res) {
        var d = (res && res.data) || {};
        var msg;
        if (d.ok) {
          msg = d.message || "SMTP OK";
          if (d.hint) msg += " — " + d.hint;
          if (d.host) document.getElementById("mail-set-host").value = d.host;
          if (d.user) document.getElementById("mail-set-user").value = d.user;
        } else {
          msg = (d.error || "Login başarısız");
          if (d.password_len != null) msg += " · şifre uzunluk=" + d.password_len;
          if (d.hint) msg += " — " + d.hint;
          if (d.attempts && d.attempts.length) {
            msg += " | denenen: " + d.attempts.slice(0, 3).map(function (a) {
              return a.user + "@" + a.host;
            }).join(", ");
          }
        }
        if (hint) {
          hint.textContent = msg;
          hint.style.color = d.ok ? "#86efac" : "#fca5a5";
        }
        mailToast(d.ok ? "SMTP login OK" : "SMTP login FAIL — aşağıdaki kırmızı yazıyı oku");
      });
    });
    var scForm = document.getElementById("mail-smartico-form");
    if (scForm) {
      scForm.addEventListener("submit", function (e) {
        e.preventDefault();
        mailApi("/api/mailing/settings", {
          method: "PATCH",
          body: {
            smartico_affiliate_id: document.getElementById("mail-set-sc-affid").value.trim(),
            smartico_subid_param: document.getElementById("mail-set-sc-subid").value.trim() || "afp1"
          }
        }).then(function (res) {
          if (!res || !res.ok) { mailToast("Kaydedilemedi"); return; }
          mailToast("Smartico ayarları kaydedildi");
          mailLoadSettings();
        });
      });
    }
    var aliForm = document.getElementById("mail-alibaba-report-form");
    if (aliForm) {
      aliForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var akid = (document.getElementById("mail-set-ali-akid") || {}).value || "";
        var secret = (document.getElementById("mail-set-ali-aksecret") || {}).value || "";
        var region = (document.getElementById("mail-set-ali-region") || {}).value || "ap-southeast-1";
        var enabled = !!(document.getElementById("mail-set-ali-enabled") || {}).checked;
        var body = {
          alibaba_report_region: region.trim() || "ap-southeast-1",
          alibaba_report_enabled: enabled
        };
        if (akid.trim()) body.alibaba_report_ak_id = akid.trim();
        if (secret.trim()) body.alibaba_report_ak_secret = secret.trim();
        mailApi("/api/mailing/settings", { method: "PATCH", body: body }).then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Alibaba ayarı kaydedilemedi");
            return;
          }
          mailToast("Alibaba teslimat raporu ayarları kaydedildi");
          mailLoadSettings();
        });
      });
    }
    bindClick("mail-set-ali-test", function () {
      var hint = document.getElementById("mail-set-ali-hint");
      if (hint) hint.textContent = "Test ediliyor…";
      var body = {};
      var akid = ((document.getElementById("mail-set-ali-akid") || {}).value || "").trim();
      var secret = ((document.getElementById("mail-set-ali-aksecret") || {}).value || "").trim();
      var region = ((document.getElementById("mail-set-ali-region") || {}).value || "").trim();
      if (akid) body.alibaba_report_ak_id = akid;
      if (secret) body.alibaba_report_ak_secret = secret;
      if (region) body.alibaba_report_region = region;
      mailApi("/api/mailing/settings/test-alibaba-report", { method: "POST", body: body, timeoutMs: 25000 }).then(function (res) {
        if (!res || !res.ok) {
          var err = (res && res.data && (res.data.error || res.data.message)) || "Bağlantı testi başarısız";
          if (hint) hint.textContent = err;
          mailToast(err);
          return;
        }
        if (hint) hint.textContent = "Bağlantı OK — senkronu açıp kaydet.";
        mailToast("Alibaba API bağlantısı doğrulandı");
        mailLoadSettings();
      });
    });
    bindClick("mail-set-ali-sync-now", function () {
      var hint = document.getElementById("mail-set-ali-hint");
      if (hint) hint.textContent = "Senkronlanıyor…";
      mailApi("/api/mailing/settings/sync-alibaba-report", { method: "POST", timeoutMs: 60000 }).then(function (res) {
        if (!res || !res.ok) {
          var err = (res && res.data && (res.data.error || res.data.reason)) || "Senkron başarısız";
          if (hint) hint.textContent = err;
          mailToast(err);
          return;
        }
        var d = res.data || {};
        if (d.skipped) {
          if (hint) hint.textContent = "Atlandı: " + (d.reason || "anahtar yok / test edilmedi");
          mailToast("Senkron atlandı — önce kaydet + test et");
          return;
        }
        if (hint) hint.textContent = "Görülen " + (d.seen || 0) + " · eşleşen " + (d.matched || 0);
        mailToast("Alibaba teslimat raporu senkronlandı");
        mailLoadSettings();
      });
    });
    var scApiForm = document.getElementById("mail-smartico-api-form");
    if (scApiForm) {
      scApiForm.addEventListener("submit", function (e) {
        e.preventDefault();
        var key = document.getElementById("mail-set-sc-api-key").value.trim();
        var host = document.getElementById("mail-set-sc-api-host").value.trim();
        if (!key) {
          mailToast("Değiştirmek için yeni bir API key yaz (host tek başına kaydedilmez).");
          return;
        }
        mailApi("/api/mailing/settings", {
          method: "PATCH",
          body: { smartico_api_key: key, smartico_api_host: host }
        }).then(function (res) {
          if (!res || !res.ok) {
            mailToast((res && res.data && res.data.error) || "Kaydedilemedi");
            return;
          }
          mailToast("Smartico API anahtarı kaydedildi");
          mailLoadSettings();
        });
      });
    }
    bindClick("mail-btn-sync-smartico", function () {
      mailToast("Smartico segmentleri güncelleniyor…");
      mailApi("/api/mailing/crm/sync-smartico", { method: "POST", timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Güncellenemedi");
          return;
        }
        mailToast(res.data.message || "Segmentler güncellendi");
        mailLoadContacts();
        mailLoadTags();
        if (mailActiveTab === "smartico") mailLoadSmarticoPlayers(true);
      });
    });
    bindClick("mail-sc-refresh", function () { mailLoadSmarticoPlayers(true); });
    bindClick("mail-sc-sync", function () {
      mailToast("Smartico segmentleri güncelleniyor…");
      mailApi("/api/mailing/crm/sync-smartico", { method: "POST", timeoutMs: 30000 }).then(function (res) {
        if (!res || !res.ok) {
          mailToast((res && res.data && res.data.error) || "Güncellenemedi");
          return;
        }
        mailToast(res.data.message || "Segmentler güncellendi");
        mailLoadSmarticoPlayers(true);
      });
    });
    var scPeriod = document.getElementById("mail-sc-period");
    if (scPeriod) scPeriod.addEventListener("change", function () { mailLoadSmarticoPlayers(false); });
    ["mail-sc-matched", "mail-sc-ftd"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.addEventListener("change", function () { mailLoadSmarticoPlayers(false); });
    });
    var scQ = document.getElementById("mail-sc-q");
    if (scQ) {
      scQ.addEventListener("input", function () {
        clearTimeout(mailScSearchTimer);
        mailScSearchTimer = setTimeout(function () { mailLoadSmarticoPlayers(false); }, 350);
      });
    }
    bindClick("mail-btn-rotate-secret", function () {
      if (!confirm("Webhook secret yenilensin mi? IVR tarafını da güncellemen gerekir.")) return;
      mailApi("/api/mailing/settings", {
        method: "PATCH",
        body: { rotate_webhook_secret: true }
      }).then(function (res) {
        if (!res || !res.ok) { mailToast("Yenilenemedi"); return; }
        mailToast("Secret yenilendi");
        mailLoadSettings();
      });
    });

    // ── SMTP Config Form ──────────────────────────────────────────────────
    bindClick("mail-btn-add-smtp-config", function () {
      var fw = document.getElementById("mail-smtp-config-form-wrap");
      if (!fw) return;
      document.getElementById("mail-smtp-config-id").value = "";
      document.getElementById("mail-smtp-cfg-name").value = "";
      document.getElementById("mail-smtp-cfg-provider").value = "generic";
      document.getElementById("mail-smtp-cfg-host").value = "";
      document.getElementById("mail-smtp-cfg-port").value = "465";
      document.getElementById("mail-smtp-cfg-user").value = "";
      document.getElementById("mail-smtp-cfg-pass").value = "";
      document.getElementById("mail-smtp-cfg-quota").value = "50000";
      document.getElementById("mail-smtp-cfg-tls").checked = true;
      document.getElementById("mail-smtp-cfg-notes").value = "";
      document.getElementById("mail-smtp-config-form-title").textContent = "Yeni SMTP Profili";
      fw.style.display = "";
      fw.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });

    bindClick("mail-btn-cancel-smtp-config", function () {
      var fw = document.getElementById("mail-smtp-config-form-wrap");
      if (fw) fw.style.display = "none";
    });

    bindClick("mail-btn-save-smtp-config", function () {
      var configId = (document.getElementById("mail-smtp-config-id") || {}).value || "";
      var body = {
        name:        ((document.getElementById("mail-smtp-cfg-name")  || {}).value || "").trim(),
        provider:    ((document.getElementById("mail-smtp-cfg-provider") || {}).value || "generic"),
        host:        ((document.getElementById("mail-smtp-cfg-host")  || {}).value || "").trim(),
        port:        parseInt(((document.getElementById("mail-smtp-cfg-port") || {}).value || "") || "465"),
        username:    ((document.getElementById("mail-smtp-cfg-user")  || {}).value || "").trim(),
        use_tls:     !!(document.getElementById("mail-smtp-cfg-tls") || {}).checked,
        daily_quota: parseInt(((document.getElementById("mail-smtp-cfg-quota") || {}).value || "") || "50000"),
        notes:       ((document.getElementById("mail-smtp-cfg-notes") || {}).value || "").trim(),
      };
      var pw = ((document.getElementById("mail-smtp-cfg-pass") || {}).value || "").trim();
      if (pw) body.password = pw;
      if (!body.name) { mailToast("Profil adı gerekli"); return; }
      if (!body.host) { mailToast("SMTP host gerekli"); return; }
      if (!body.username) { mailToast("Kullanıcı adı gerekli"); return; }
      var method = configId ? "PATCH" : "POST";
      var url = "/api/mailing/smtp-configs" + (configId ? "/" + configId : "");
      mailToast("Kaydediliyor…");
      mailApi(url, { method: method, body: body }).then(function (res) {
        if (!res || !res.ok) { mailToast((res && res.data && res.data.error) || "Kaydedilemedi"); return; }
        mailToast("SMTP profili kaydedildi ✅");
        var fw = document.getElementById("mail-smtp-config-form-wrap");
        if (fw) fw.style.display = "none";
        mailLoadSettings();
      });
    });

    // ── Domain Form ───────────────────────────────────────────────────────
    bindClick("mail-btn-add-domain", function () {
      var fw = document.getElementById("mail-domain-form-wrap");
      if (!fw) return;
      delete fw.dataset.editId;
      var inp = document.getElementById("mail-new-domain");
      if (inp) { inp.value = ""; inp.disabled = false; }
      document.getElementById("mail-new-domain-from-name").value = "VIP Özel İleti";
      document.getElementById("mail-new-domain-from-local").value = "noreply";
      document.getElementById("mail-new-domain-notes").value = "";
      var purBulk = document.querySelector('input[name="mail-new-domain-purpose"][value="bulk"]');
      if (purBulk) purBulk.checked = true;
      // SMTP config seçeneklerini doldur
      var smtpSel = document.getElementById("mail-new-domain-smtp");
      if (smtpSel) {
        mailApi("/api/mailing/smtp-configs").then(function (r) {
          if (!r || !r.ok) return;
          var opts = '<option value="">— Seç —</option>';
          (r.data.smtp_configs || []).forEach(function (c) { opts += '<option value="' + c.id + '">' + esc(c.name) + '</option>'; });
          smtpSel.innerHTML = opts;
        });
      }
      fw.style.display = "";
      fw.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });

    bindClick("mail-btn-cancel-domain", function () {
      var fw = document.getElementById("mail-domain-form-wrap");
      if (fw) { fw.style.display = "none"; delete fw.dataset.editId; }
      var inp = document.getElementById("mail-new-domain");
      if (inp) inp.disabled = false;
    });

    bindClick("mail-btn-save-domain", function () {
      var fw = document.getElementById("mail-domain-form-wrap");
      var editId = fw && fw.dataset.editId ? Number(fw.dataset.editId) : null;
      var body = {
        domain:       ((document.getElementById("mail-new-domain") || {}).value || "").trim().toLowerCase(),
        from_name:    ((document.getElementById("mail-new-domain-from-name") || {}).value || "VIP Özel İleti").trim(),
        from_local:   ((document.getElementById("mail-new-domain-from-local") || {}).value || "noreply").trim(),
        notes:        ((document.getElementById("mail-new-domain-notes") || {}).value || "").trim(),
        smtp_config_id: parseInt(((document.getElementById("mail-new-domain-smtp") || {}).value || "") || "") || null,
        purpose: ((document.querySelector('input[name="mail-new-domain-purpose"]:checked') || {}).value) || "bulk",
      };
      if (!editId && (!body.domain || body.domain.indexOf(".") < 0)) {
        mailToast("Geçerli domain giriniz (örn: makrobet.com)"); return;
      }
      var method = editId ? "PATCH" : "POST";
      var url = "/api/mailing/domains" + (editId ? "/" + editId : "");
      if (editId) { delete body.domain; body.status = "active"; }
      mailToast("Kaydediliyor…");
      mailApi(url, { method: method, body: body }).then(function (res) {
        if (!res || !res.ok) { mailToast((res && res.data && res.data.error) || "Kaydedilemedi"); return; }
        mailToast(editId ? "Domain güncellendi ✅" : "Domain eklendi ✅ — DNS Kontrol Et butonuna bas");
        if (fw) { fw.style.display = "none"; delete fw.dataset.editId; }
        var inp = document.getElementById("mail-new-domain");
        if (inp) inp.disabled = false;
        mailLoadSettings();
      });
    });
  }

  function bindClick(id, fn) {
    var el = document.getElementById(id);
    if (el) el.addEventListener("click", fn);
  }

  function mailLoadTx() {
    var box = document.getElementById("mail-tx-cards");
    if (!box) return;
    mailApi("/api/mailing/tx").then(function (res) {
      if (!res || !res.ok) {
        mailToast((res && res.data && res.data.error) || "İşlem mailleri alınamadı");
        return;
      }
      var keyEl = document.getElementById("mail-tx-key");
      if (keyEl) keyEl.value = res.data.api_key || "";
      var sample = document.getElementById("mail-tx-sample");
      if (sample) {
        sample.textContent = 'Örnek gövde: {"type":"verify","to":"uye@gmail.com","name":"Ahmet","code":"483921","link":"https://site.com/onay"}';
      }
      var rows = res.data.templates || [];
      box.innerHTML = rows.map(function (t) {
        return '<section class="card" style="margin-bottom:1rem;" data-tx-key="' + esc(t.key) + '">' +
          '<div class="card-head"><span>' + esc(t.title) + '</span><span class="muted">' + esc(t.needs) + '</span></div>' +
          '<div class="card-body">' +
          '<label>Konu</label><input type="text" class="mail-tx-subject" value="' + esc(t.subject || "") + '">' +
          '<label style="margin-top:0.45rem;">HTML</label>' +
          '<textarea class="mail-tx-html" rows="8">' + esc(t.html_body || "") + '</textarea>' +
          '<label class="mm-switch" style="margin-top:0.55rem;">' +
          '<input type="checkbox" class="mail-tx-active"' + (t.active ? " checked" : "") + '>' +
          '<span class="mm-switch-track"></span><span>Açık</span></label>' +
          '<div style="display:flex;gap:0.45rem;margin-top:0.6rem;">' +
          '<button type="button" class="btn btn-sm btn-primary mail-tx-save">Kaydet</button>' +
          '<button type="button" class="btn btn-sm mail-tx-test">Test gönder</button>' +
          '</div></div></section>';
      }).join("");
      var sends = res.data.sends || [];
      var tbody = document.getElementById("mail-tx-sends");
      if (!tbody) return;
      if (!sends.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="empty">Henüz yok</td></tr>';
        return;
      }
      tbody.innerHTML = sends.map(function (s) {
        return "<tr><td>" + esc(fmtTime(s.created_at)) + "</td><td>" + esc(s.to_email || "") +
          "</td><td>" + esc(s.subject || "") + "</td><td>" + mmStatusBadge(s.status) +
          "</td><td>" + esc(s.error || "") + "</td></tr>";
      }).join("");
    });
  }

  bindClick("mail-tx-copy", function () {
    var val = (document.getElementById("mail-tx-key") || {}).value || "";
    if (!val) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(val).then(function () { mailToast("Anahtar kopyalandı"); });
    }
  });
  bindClick("mail-tx-rotate", function () {
    if (!confirm("Eski anahtar ölür. Siteye yeni anahtarı yazman gerekir.")) return;
    mailApi("/api/mailing/tx/key", { method: "POST", body: {} }).then(function (res) {
      if (!res || !res.ok) {
        mailToast((res && res.data && res.data.error) || "Anahtar yenilenemedi");
        return;
      }
      var keyEl = document.getElementById("mail-tx-key");
      if (keyEl) keyEl.value = res.data.api_key || "";
      mailToast("Yeni anahtar hazır");
    });
  });
  var txCards = document.getElementById("mail-tx-cards");
  if (txCards) {
    txCards.addEventListener("click", function (e) {
      var save = e.target.closest(".mail-tx-save");
      var test = e.target.closest(".mail-tx-test");
      if (!save && !test) return;
      var card = e.target.closest("[data-tx-key]");
      if (!card) return;
      var typeKey = card.getAttribute("data-tx-key");
      var subject = (card.querySelector(".mail-tx-subject") || {}).value || "";
      var html = (card.querySelector(".mail-tx-html") || {}).value || "";
      var active = !!(card.querySelector(".mail-tx-active") || {}).checked;
      if (save) {
        mailApi("/api/mailing/tx/templates/" + encodeURIComponent(typeKey), {
          method: "PATCH",
          body: { subject: subject, html_body: html, active: active }
        }).then(function (res) {
          mailToast((res && res.ok) ? "Kaydedildi" : ((res && res.data && res.data.error) || "Kaydedilemedi"));
        });
        return;
      }
      var to = prompt("Test adresi", "");
      if (!to) return;
      mailApi("/api/mailing/tx/test", {
        method: "POST",
        body: { type: typeKey, to: to, name: "Test", code: "123456", link: "https://mikromail.onrender.com" }
      }).then(function (res) {
        if (!res || !res.ok || !(res.data && res.data.ok)) {
          mailToast((res && res.data && (res.data.error || res.data.status)) || "Test gitmedi");
          return;
        }
        mailToast("Test gitti");
        mailLoadTx();
      });
    });
  }

  function debounce(fn, ms) {
    var t;
    return function () {
      var args = arguments;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(null, args); }, ms);
    };
  }

  // Sayfa yenilendiğinde sunucuda süren işleri panelde gösterir.
  function mailFetchImportHistoryOnly() {
    return mailApi("/api/mailing/contacts/import/jobs", { timeoutMs: 30000 }).then(function (res) {
      if (!res || !res.ok) return;
      var jobs = res.data.jobs || [];
      var hasHistory = mailRenderImportHistory(jobs);
      if (hasHistory) mailShowImportDashboard(true);
    });
  }

  function mailAttachToImportJob(job, fromResume) {
    if (!job || !job.id) return false;
    if (mailImportBusy && mailImportCurrentJobId) {
      if (mailImportCurrentJobId === job.id) return true;
      return false;
    }
    if (job.status === "error" || job.status === "cancelled" || job.status === "done") return false;
    mailImportBusy = true;
    mailImportCurrentJobId = job.id;
    var progBox = document.getElementById("mail-bulk-progress");
    var cancelBtn = document.getElementById("mail-bulk-cancel");
    mailShowImportDashboard(true);
    if (progBox) progBox.hidden = false;
    if (cancelBtn) cancelBtn.hidden = !(job.status === "pending" || job.status === "running" || job.status === "cancelling");
    mailUpdateBulkFormState();
    mailSaveImportSession({
      phase: "process",
      fileName: job.filename || "",
      jobId: job.id,
      tag: job.tag || ""
    });
    if (fromResume) {
      mailToast((job.filename || "Dosya") + ": devam eden yükleme bulundu, takip ediliyor…");
    }
    mailSetImportDashboard({
      phase: job.status === "running" ? "processing" : "pending",
      title: job.filename || "İçe aktarma",
      sub: "Sunucuda devam eden iş takip ediliyor — sayfa yenilense de burada kalır.",
      showProgress: true
    });
    mailPollImportJob(job.id, function () {
      mailImportBusy = false;
      mailImportCurrentJobId = null;
      mailUpdateBulkFormState();
      mailStartNextImport();
    }, job.filename || "");
    return true;
  }

  function mailRefreshImportStatus(opts) {
    opts = opts || {};
    if (mailImportBusy && !opts.force) return Promise.resolve(false);
    if (mailImportRefreshTimer) {
      clearTimeout(mailImportRefreshTimer);
      mailImportRefreshTimer = null;
    }
    return mailApi("/api/mailing/contacts/import/jobs", { timeoutMs: 30000 }).then(function (res) {
      if (!res || !res.ok) {
        var sess = mailReadImportSession();
        if (sess && sess.jobId && !mailImportBusy) {
          mailShowImportDashboard(true);
          switchMailTab("crm");
          mailAttachToImportJob({ id: sess.jobId, filename: sess.fileName, status: "running" }, true);
          return true;
        }
        if (sess && sess.phase === "upload" && !mailImportBusy) {
          mailShowImportDashboard(true);
          switchMailTab("crm");
          var progHint = sess.pct ? ("Son ilerleme: %" + sess.pct + " · ") : "";
          mailSetImportDashboard({
            phase: "error",
            title: sess.fileName || "Yarım kalan yükleme",
            sub: progHint + "Tarayıcı yenilendi — aktarım kesildi.",
            showError: true,
            errorText: "Aynı dosyayı tekrar seç. 20MB üstü CSV otomatik ~10MB parçalara bölünerek yüklenir.",
            showDismiss: true
          });
        }
        return false;
      }
      var jobs = res.data.jobs || [];
      var hasHistory = mailRenderImportHistory(jobs);
      var active = jobs.filter(function (j) {
        return j.status === "pending" || j.status === "running" || j.status === "cancelling";
      });
      if (active.length && !mailImportBusy) {
        active.sort(function (a, b) { return (b.id || 0) - (a.id || 0); });
        var job = active[0];
        switchMailTab("crm");
        mailShowImportDashboard(true);
        mailAttachToImportJob(job, true);
        return true;
      }
      if (hasHistory) {
        mailShowImportDashboard(true);
        if (!mailImportBusy) {
          var sessUp = mailReadImportSession();
          if (sessUp && sessUp.phase === "upload") {
            var progHint = sessUp.pct ? ("Son ilerleme: %" + sessUp.pct + " · ") : "";
            mailSetImportDashboard({
              phase: "error",
              title: sessUp.fileName || "Yarım kalan yükleme",
              sub: progHint + "Dosyayı tekrar seç — büyük CSV parçalı yüklenecek.",
              showError: true,
              errorText: "Yükleme tamamlanmadan sayfa kapatıldı veya bağlantı kesildi.",
              showDismiss: true
            });
          } else {
            mailSetImportDashboard({
              phase: "idle",
              title: "Yükleme geçmişi",
              sub: "Aktif iş yok. Devam eden veya bitmiş yüklemeler aşağıda listelenir.",
              showProgress: false,
              showDismiss: true
            });
          }
        }
      }
      return false;
    });
  }

  function mailResumePendingImports() {
    return mailRefreshImportStatus({ force: true });
  }

  /** .mm-tip / .mm-tip-btn öğeleri tabindex="0" ile klavye ile focus alabiliyor
   * ama data-tip ekran okuyucuya hiç ulaşmıyordu (custom attribute, aria değil)
   * ve tooltip sadece mouseover'da açılıyordu — klavye kullanıcısı için görünmez
   * bir "?" düğmesiydi. Burada tüm mevcut/gelecek .mm-tip öğelerine data-tip'ten
   * aria-label türetip focus/blur'da da tooltip'i açıyoruz. */
  function mailEnhanceTipA11y(root) {
    (root || document).querySelectorAll(".mm-tip[data-tip], .mm-tip-btn[data-tip]").forEach(function (el) {
      if (!el.getAttribute("aria-label")) {
        el.setAttribute("aria-label", el.getAttribute("data-tip") || "");
      }
      if (!el.getAttribute("role")) el.setAttribute("role", "button");
    });
  }

  function mailBindFloatingTips() {
    if (window.__mmFloatTipBound) return;
    window.__mmFloatTipBound = true;
    mailEnhanceTipA11y(document);
    var tipObserver = new MutationObserver(function () { mailEnhanceTipA11y(document); });
    try {
      tipObserver.observe(document.body, { childList: true, subtree: true });
    } catch (e) {}
    var tipEl = document.getElementById("mm-float-tip");
    if (!tipEl) {
      tipEl = document.createElement("div");
      tipEl.id = "mm-float-tip";
      tipEl.className = "mm-float-tip";
      tipEl.setAttribute("role", "tooltip");
      document.body.appendChild(tipEl);
    }
    var hideTimer = null;
    function hide() {
      tipEl.classList.remove("open");
    }
    function showFor(el) {
      var text = (el.getAttribute("data-tip") || el.getAttribute("title") || "").trim();
      if (!text) return;
      if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
      tipEl.textContent = text;
      var r = el.getBoundingClientRect();
      var left = r.left + r.width / 2;
      var top = r.top;
      // Üstte yer yoksa alta aç
      var placeBelow = r.top < 48;
      tipEl.style.left = Math.max(12, Math.min(window.innerWidth - 12, left)) + "px";
      if (placeBelow) {
        tipEl.style.top = (r.bottom + 8) + "px";
        tipEl.style.transform = "translate(-50%, 0)";
      } else {
        tipEl.style.top = top + "px";
        tipEl.style.transform = "translate(-50%, calc(-100% - 8px))";
      }
      tipEl.classList.add("open");
    }
    document.addEventListener("mouseover", function (e) {
      var el = e.target.closest(".mm-tip-btn[data-tip], .mm-tip[data-tip], .btn-icon[data-tip]");
      if (!el) return;
      showFor(el);
    }, true);
    document.addEventListener("mouseout", function (e) {
      var el = e.target.closest(".mm-tip-btn[data-tip], .mm-tip[data-tip], .btn-icon[data-tip]");
      if (!el) return;
      var related = e.relatedTarget;
      if (related && el.contains(related)) return;
      hideTimer = setTimeout(hide, 40);
    }, true);
    document.addEventListener("focusin", function (e) {
      var el = e.target.closest(".mm-tip-btn[data-tip], .mm-tip[data-tip], .btn-icon[data-tip]");
      if (!el) return;
      showFor(el);
    }, true);
    document.addEventListener("focusout", function (e) {
      var el = e.target.closest(".mm-tip-btn[data-tip], .mm-tip[data-tip], .btn-icon[data-tip]");
      if (!el) return;
      hideTimer = setTimeout(hide, 40);
    }, true);
    document.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
  }

  window.MakroMailing = {
    init: function () {
      if (mailLoaded) return;
      mailLoaded = true;
      bindEvents();
      mailBindFloatingTips();
      setTplMode("simple");
      mailResumeScrubIfActive();
      // ÖNEMLİ: "Sadece doğrulanmış" (mail-camp-only-verified) checkbox'ı
      // eskiden SADECE "Sistem Ayarları" sekmesi açıldığında (mailLoadSettings)
      // doğru varsayılana (scrub_campaign_only_valid) çekiliyordu. Kullanıcı
      // son açık sekmesi hep "Kampanyalar" olduğu için (localStorage restore)
      // Ayarlar'ı hiç açmadan kampanya kuruyordu ve checkbox HTML'deki çıplak
      // "unchecked" halinde kalıyordu — yani doğrulanmamış/fail adreslere de
      // gönderim yapılıp başarı oranı düşüyordu. Artık panel ilk açılışta bir
      // kez ayarları önceden çekip checkbox'ı doğru varsayılana getiriyor.
      mailLoadSettings();
      // "Smartico" ve "İlişki CRM" sekmeleri eskiden SADECE tab'a ilk girişte
      // veya arama kutusuna elle yazınca tazeleniyordu — kullanıcı sekmede
      // kalırken arka planda gerçekleşen yeni kayıt / FTD / skor güncellemeleri
      // ekrana hiç yansımıyordu ("veri akışında sorun var" izlenimi). Artık bu
      // iki sekme açıkken kendiliğinden periyodik tazeleniyor (aktif kampanya
      // kota/kredi widget'larına eklenen tazeleme ile aynı desen).
      setInterval(function () {
        if (document.hidden) return;
        var modulePane = document.getElementById("module-mailing-panel");
        if (modulePane && modulePane.hidden) return;
        if (mailActiveTab === "smartico") {
          var scPane = document.getElementById("mail-pane-smartico");
          if (!scPane || !scPane.hidden) mailLoadSmarticoPlayers(false);
        } else if (mailActiveTab === "relations") {
          var relPane = document.getElementById("mail-pane-relations");
          if (!relPane || !relPane.hidden) mailLoadRelationsPipeline();
        }
      }, 20000);
    },
    ensureTenant: mailEnsureTenant,
    navigate: mailNavigate,
    switchTab: switchMailTab,
    _bootImports: function () {
      mailRefreshImportStatus({ force: true });
    },
    refreshImports: function () {
      mailRefreshImportStatus({ force: true });
    },
    onShow: function () {
      if (!mailLoaded) this.init();
      // Standalone Mikromail: sekme geçişini sidebar (mmNavigate) yönetir — burada restore etme
      if (window.MAIL_STANDALONE) {
        mailRefreshImportStatus({ force: true });
        mailResumeScrubIfActive();
        return;
      }
      var tab = "dashboard";
      try { tab = localStorage.getItem(MAIL_TAB_STORAGE_KEY) || "dashboard"; } catch (e) { /* ignore */ }
      switchMailTab(tab);
      mailRefreshImportStatus({ force: true });
      mailResumeScrubIfActive();
    },
    onHide: function () {
      if (mailCampPollTimer) {
        clearInterval(mailCampPollTimer);
        mailCampPollTimer = null;
      }
      if (mailImportPollTimer) {
        clearTimeout(mailImportPollTimer);
        mailImportPollTimer = null;
      }
    },
    setPermissions: function (perms) {
      mailPerms = perms || [];
    },
    refresh: function () {
      mailLoadTab(mailActiveTab);
    },
    onTenantChanged: function () {
      mailTeamMembers = null;
      mailTeamMembersTenant = null;
      mailLoadTab(mailActiveTab);
    }
  };
})();
