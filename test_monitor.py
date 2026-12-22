"""Deterministic tests; never contact the TripAsia site or send real mail."""
import contextlib
import gzip
import io
import json
import sqlite3
import threading
import time
import unittest
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import monitor as m

SITE = "https://example.test/"
ROOT = SITE + "sitemap.xml"
CHILD = SITE + "child.xml.gz"
A, B, C = SITE + "a", SITE + "b", SITE + "c"
CONFIG = {"site_url": SITE, "alert_mode": "log"}


def response(url, status=200, content="", extra=None):
    headers = Message()
    headers.add_header("Content-Type", "text/html; charset=utf-8")
    for key, value in (extra or []):
        headers.add_header(key, value)
    return m.Response(url, status, headers,
                      content.encode() if isinstance(content, str) else content)


def page(url, title="Original", heading="First", canonical=None, meta="index, follow", x=None):
    body = (f'<html><head><title>{title}</title><meta name="robots" content="{meta}">'
            f'<link rel="canonical" href="{canonical or url}"></head>'
            f'<body><h1>{heading}</h1></body></html>')
    return response(url, content=body, extra=[("X-Robots-Tag", x)] if x else [])


def urlset(urls):
    return '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
        f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"


class FakeFetcher:
    def __init__(self, urls, pages, broken_child=False):
        root = '<sitemapindex><sitemap><loc>' + CHILD + '</loc></sitemap></sitemapindex>'
        self.data = {ROOT: response(ROOT, content=root),
                     CHILD: response(CHILD, status=503) if broken_child else
                     response(CHILD, content=gzip.compress(urlset(urls).encode())),
                     **pages}
        self.requests = 0

    def get(self, url, max_bytes=m.MAX_HTML):
        self.requests += 1
        value = self.data[url]
        if isinstance(value, Exception):
            raise value
        return value


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        m.init_db(self.db)

    def tearDown(self):
        self.db.close()

    def scan(self, urls, pages, broken_child=False):
        return m.scan(self.db, CONFIG, FakeFetcher(urls, pages, broken_child))

    def pending(self):
        return self.db.execute("SELECT id,body,sent_at FROM outbox").fetchall()

    def state(self, url):
        row = self.db.execute("SELECT snapshot FROM pages WHERE url=?", (url,)).fetchone()
        return json.loads(row[0]) if row else None

    def test_baseline_sitemap_index_gzip_no_alert(self):
        ok, changes = self.scan([A, B, A], {A: page(A), B: page(B)})
        self.assertTrue(ok)
        self.assertEqual(changes, 0)
        self.assertEqual(len(self.pending()), 0)
        self.assertEqual(self.state(A)["canonical"], [A])

    def test_required_changes_and_membership_and_no_repeat(self):
        self.scan([A, B], {A: page(A), B: page(B)})
        altered = page(A, title="Revised", heading="Second", canonical=B,
                       meta="none", x="googlebot: noindex")
        ok, changes = self.scan([A, C], {A: altered, C: page(C)})
        self.assertTrue(ok)
        self.assertEqual(changes, 7)  # 5 fields plus 2 memberships
        body = self.pending()[0][1]
        for field in ("title", "h1", "canonical", "robots_meta", "x_robots_tag", "in_sitemap"):
            self.assertIn("Field: " + field, body)
        self.assertIn("Old: ", body)
        self.assertIn("New: ", body)
        self.assertIn("Detected (UTC): ", body)
        self.assertFalse(self.state(B)["in_sitemap"])
        self.assertEqual(self.scan([A, C], {A: altered, C: page(C)})[1], 0)
        self.assertEqual(len(self.pending()), 1)
        # Re-adding a removed page is a new important event.
        self.assertEqual(self.scan([A, B, C], {A: altered, B: page(B), C: page(C)})[1], 1)

    def test_redirect_target_and_recovery(self):
        self.scan([A], {A: page(A)})
        redirect = response(A, status=301, extra=[("Location", "/b")])
        self.assertEqual(self.scan([A], {A: redirect})[1], 2)
        self.assertEqual(self.state(A)["redirect_to"], B)
        self.assertEqual(self.state(A)["title"], ["Original"])  # retained, not an error-page title
        redirect2 = response(A, status=301, extra=[("Location", "/c")])
        self.assertEqual(self.scan([A], {A: redirect2})[1], 1)
        self.assertEqual(self.scan([A], {A: page(A)})[1], 2)

    def test_semantically_equal_robots_and_whitespace_not_alerted(self):
        self.scan([A], {A: page(A, title="A &amp; B", heading="Hello world")})
        same = page(A, title="  A &amp;  B ", heading="Hello\nworld",
                    canonical="/a", meta="FOLLOW, INDEX", x="all")
        self.assertEqual(self.scan([A], {A: same})[1], 0)

    def test_scoped_robots_header_meta_and_missing_heading(self):
        r = response(A, content='<meta name="googlebot" content="NOINDEX"><h1>One</h1><h1>Two</h1>',
                     extra=[("X-Robots-Tag", "none"), ("X-Robots-Tag", "bingbot: nofollow")])
        snapshot = m.observe(r, None)
        self.assertEqual(snapshot["robots_meta"], {"all": "index, follow", "googlebot": "noindex, follow"})
        self.assertEqual(snapshot["x_robots_tag"], {"all": "noindex, nofollow", "bingbot": "index, nofollow"})
        self.assertEqual(snapshot["h1"], ["One", "Two"])
        self.assertEqual(snapshot["title"], [])
        self.assertEqual(snapshot["canonical"], [])

    def test_http_canonical_and_duplicate_html_canonicals(self):
        r = response(A, content='<link rel="canonical" href="/b"><link rel="canonical" href="/b">',
                     extra=[("Link", '</c>; rel="canonical"')])
        snap = m.observe(r, None)
        self.assertEqual(snap["canonical"], [B, B])
        self.assertEqual(snap["canonical_http"], [C])

    def test_failed_page_does_not_replace_state(self):
        self.scan([A], {A: page(A)})
        ok, changes = self.scan([A], {A: m.Unobserved("timeout")})
        self.assertFalse(ok)
        self.assertEqual(changes, 0)
        self.assertEqual(self.state(A)["http_status"], 200)
        # Confirmed HTTP errors are changes, unlike transport timeouts.
        self.assertEqual(self.scan([A], {A: response(A, 404)})[1], 1)

    def test_partial_sitemap_no_mass_removal_and_health_alert(self):
        self.scan([A, B], {A: page(A), B: page(B)})
        self.assertEqual(self.scan([], {}, broken_child=True), (False, 0))
        self.assertEqual(self.scan([], {}, broken_child=True), (False, 1))
        self.assertTrue(self.state(A)["in_sitemap"])
        self.assertTrue(self.state(B)["in_sitemap"])
        self.assertEqual(self.scan([A, B], {A: page(A), B: page(B)})[1], 1)

    def test_rate_limit_stops_fetch_but_preserves_new_membership(self):
        self.scan([A], {A: page(A)})
        ok, changes = self.scan([A, B], {A: m.RateLimited("429"), B: page(B)})
        self.assertFalse(ok)
        self.assertEqual(changes, 1)
        self.assertTrue(self.state(B)["in_sitemap"])

    def test_email_failure_keeps_outbox_and_recovery_sends(self):
        self.scan([A], {A: page(A)})
        self.scan([A], {A: page(A, title="Changed")})
        config = {**CONFIG, "alert_mode": "email"}
        with patch("monitor.send_email", side_effect=OSError("SMTP down")):
            self.assertFalse(m.deliver(self.db, config))
        self.assertIsNone(self.pending()[0][2])
        with patch("monitor.send_email") as send:
            self.assertTrue(m.deliver(self.db, config))
            self.assertIn("Changed", send.call_args.args[2])
        self.assertIsNotNone(self.pending()[0][2])
        with patch("monitor.send_email") as send:
            self.assertTrue(m.deliver(self.db, config))
            send.assert_not_called()

    def test_smtp_delivery_uses_configured_recipient_tls_and_old_new(self):
        cfg = {"site_url": SITE, "recipients": ["seo@example.test"],
               "smtp": {"host": "smtp.example.test", "from": "monitor@example.test",
                        "security": "starttls"}}
        with patch("monitor.smtplib.SMTP") as smtp:
            client = smtp.return_value
            client.send_message.return_value = {}
            m.send_email(cfg, "test-event", "Old: 200\nNew: 404")
            client.starttls.assert_called_once()
            mail = client.send_message.call_args.args[0]
            self.assertEqual(mail["To"], "seo@example.test")
            self.assertIn("Old: 200", mail.get_content())
            self.assertIn("New: 404", mail.get_content())

    def test_real_http_fetcher_does_not_follow_redirect_and_rate_limit(self):
        timestamps = []
        agents = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                timestamps.append(time.monotonic())
                agents.append(self.headers.get("User-Agent"))
                if self.path == "/redirect":
                    self.send_response(301)
                    self.send_header("Location", "/target")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<h1>Target</h1>")
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # Avoid any environment-level proxy for this localhost-only test.
            fetcher = m.Fetcher()
            fetcher.opener = m.urllib.request.build_opener(m.urllib.request.ProxyHandler({}), m.NoRedirect())
            base = f"http://127.0.0.1:{server.server_port}"
            r = fetcher.get(base + "/redirect")
            self.assertEqual(r.status, 301)
            self.assertEqual(r.target, base + "/target")
            self.assertEqual(len(timestamps), 1)
            self.assertEqual(fetcher.get(base + "/target").status, 200)
            self.assertGreaterEqual(timestamps[1] - timestamps[0], 0.99)
            self.assertEqual(agents, [m.UA, m.UA])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
