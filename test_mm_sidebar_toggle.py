"""Sol menü hamburgeri kapanınca tekrar açılabilmeli.

Daraltılmış ray 72px. Marka yazısı butonu rayın dışına iterse overflow:hidden
tıklamayı yutar; ikinci tık menüyü açamaz. Masaüstü ve dar ekran.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHROME = os.environ.get(
    "CHROME_BIN",
    "/usr/bin/google-chrome-stable" if Path("/usr/bin/google-chrome-stable").exists() else "/usr/local/bin/google-chrome",
)


def _handler_source():
    text = (ROOT / "templates" / "mailing_admin.html").read_text(encoding="utf-8")
    start = text.find('var sidebar = document.getElementById("mm-sidebar");')
    end = text.find("function setHeader", start)
    if start < 0 or end < 0:
        raise AssertionError("sidebar toggle handler not found in mailing_admin.html")
    return text[start:end]


def _page(handler, storage):
    css_shell = (ROOT / "static" / "mailing_shell.css").as_uri()
    css_ui = (ROOT / "static" / "mikromail_ui.css").as_uri()
    return f"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="UTF-8">
<link rel="stylesheet" href="{css_shell}">
<link rel="stylesheet" href="{css_ui}">
</head><body>
<div class="app">
  <aside class="sidebar" id="mm-sidebar">
    <div class="sidebar-brand">
      <div><h1>Mikro<span>mail</span></h1><p>tolgakt · süper admin</p></div>
      <button type="button" class="mm-sidebar-toggle" id="mm-sidebar-toggle" aria-label="Menü" aria-expanded="true">☰</button>
    </div>
    <nav class="nav"><div class="nav-label">Mailing</div>
      <button type="button" class="nav-item active"><span class="nav-item-text">Dashboard</span></button>
    </nav>
  </aside>
  <main class="main"><header class="mm-header"><h2>Dashboard</h2></header></main>
</div>
<pre id="out"></pre>
<script>try {{ localStorage.setItem("mm_sidebar_collapsed", "{storage}"); }} catch (e) {{}}</script>
<script>
{handler}
</script>
<script>
  var sidebar = document.getElementById("mm-sidebar");
  var toggle = document.getElementById("mm-sidebar-toggle");
  function hit() {{
    var r = toggle.getBoundingClientRect();
    var sr = sidebar.getBoundingClientRect();
    var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    var el = document.elementFromPoint(cx, cy);
    return {{
      collapsed: sidebar.classList.contains("collapsed"),
      expanded: toggle.getAttribute("aria-expanded"),
      inside: r.width > 0 && cx >= sr.left && cx <= sr.right && cy >= sr.top && cy <= sr.bottom,
      hit: el === toggle,
      sideW: Math.round(sr.width)
    }};
  }}
  function poke() {{
    var r = toggle.getBoundingClientRect();
    var el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (el && el.click) el.click();
  }}
  sidebar.style.transition = "none";
  var main = document.querySelector(".main");
  if (main) main.style.transition = "none";
  var log = [];
  setTimeout(function () {{
    var snap = hit();
    snap.inner = window.innerWidth;
    log.push(JSON.stringify(snap));
    poke();
    log.push(JSON.stringify(hit()));
    poke();
    log.push(JSON.stringify(hit()));
    document.getElementById("out").textContent = log.join("\\n");
  }}, 60);
</script>
</body></html>
"""


def _run_chrome(html, width, height):
    if not Path(CHROME).exists():
        raise unittest.SkipTest("chrome not installed")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sidebar.html"
        path.write_text(html, encoding="utf-8")
        cmd = [
            CHROME,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            "--no-first-run",
            "--disable-extensions",
            f"--user-data-dir={tmp}/profile",
            "--virtual-time-budget=1500",
            f"--window-size={width},{height}",
            "--dump-dom",
            path.as_uri(),
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
            text = proc.stdout.decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            text = (exc.stdout or b"").decode("utf-8", errors="replace")
    match = re.search(r'<pre id="out">(.+?)</pre>', text, re.S)
    if not match:
        raise AssertionError("sidebar probe produced no result:\n" + text[:500])
    rows = []
    for line in match.group(1).splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


class SidebarToggleTests(unittest.TestCase):
    def test_handler_flips_collapsed_class(self):
        src = _handler_source()
        self.assertIn("mmSyncSidebar", src)
        self.assertIn('classList.toggle("collapsed"', src)
        self.assertIn("mm-sidebar-toggle", src)

    def _assert_roundtrip(self, rows):
        self.assertEqual(len(rows), 3, rows)
        opened, closed, reopened = rows
        self.assertFalse(opened["collapsed"], opened)
        self.assertTrue(opened["hit"], opened)
        self.assertGreater(opened["sideW"], 200, opened)
        self.assertTrue(closed["collapsed"], closed)
        self.assertTrue(closed["inside"], closed)
        self.assertTrue(closed["hit"], closed)
        self.assertLess(closed["sideW"], 96, closed)
        self.assertEqual(closed["expanded"], "false", closed)
        self.assertFalse(reopened["collapsed"], reopened)
        self.assertTrue(reopened["hit"], reopened)
        self.assertEqual(reopened["expanded"], "true", reopened)
        self.assertGreater(reopened["sideW"], 200, reopened)

    def test_desktop_toggle_closes_and_reopens(self):
        rows = _run_chrome(_page(_handler_source(), "0"), 1440, 900)
        self.assertGreater(rows[0]["inner"], 1000, rows[0])
        self._assert_roundtrip(rows)

    def test_narrow_toggle_closes_and_reopens(self):
        rows = _run_chrome(_page(_handler_source(), "0"), 390, 844)
        self.assertLessEqual(rows[0]["inner"], 860, rows[0])
        self._assert_roundtrip(rows)

    def test_collapsed_preference_still_reopens(self):
        rows = _run_chrome(_page(_handler_source(), "1"), 1440, 900)
        # First sample is the restored collapsed rail; the click opens it.
        self.assertTrue(rows[0]["collapsed"], rows[0])
        self.assertTrue(rows[0]["hit"], rows[0])
        self.assertTrue(rows[0]["inside"], rows[0])
        self.assertFalse(rows[1]["collapsed"], rows[1])
        self.assertTrue(rows[1]["hit"], rows[1])


if __name__ == "__main__":
    unittest.main()
