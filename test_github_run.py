"""Regression tests for the GitHub Actions → static dashboard adapter."""
import json
import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import github_run as g
import monitor

A = "https://example.test/a"
B = "https://example.test/b"
T = "2026-12-22T18:00:00+00:00"
PAGE = {"in_sitemap": True, "http_status": 200, "title": ["Old"], "h1": ["Heading"],
        "robots_meta": {"all": "index, follow"}, "x_robots_tag": {"all": "index, follow"},
        "canonical": [A], "representation": "html"}
CONFIG = {"site_url": "https://example.test/", "sitemap_path": "/sitemap.xml", "alert_mode": "log"}


class AdapterTests(unittest.TestCase):
    def test_default_and_reconfigured_target(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(g.config_from_env()["site_url"], g.SITE)
            self.assertEqual(g.config_from_env()["alert_mode"], "log")
        with patch.dict(os.environ, {"SEO_SITE_URL": "https://example.test/",
                                    "SEO_SITEMAP_PATH": "/custom.xml"}, clear=True):
            self.assertEqual(g.config_from_env()["sitemap_path"], "/custom.xml")

    def test_requires_email_secrets(self):
        with patch.dict(os.environ, {"SEO_ALERT_MODE": "email"}, clear=True):
            with self.assertRaisesRegex(ValueError, "SEO_ALERT_RECIPIENTS"):
                g.config_from_env()
        with patch.dict(os.environ, {"SEO_ALERT_MODE": "email", "SEO_ALERT_RECIPIENTS": "a@example.test,b@example.test",
                                    "SEO_SMTP_HOST": "smtp.example.test", "SEO_SMTP_FROM": "alerts@example.test",
                                    "SEO_SMTP_USERNAME": "alerts@example.test", "SEO_SMTP_PASSWORD": "fake-secret"}, clear=True):
            cfg = g.config_from_env()
            self.assertEqual(cfg["recipients"], ["a@example.test","b@example.test"])
            self.assertEqual(cfg["smtp"]["port"], 587)
            self.assertNotIn("fake-secret", json.dumps(cfg))
            self.assertNotIn("fake-secret", g.redact("fake-secret a@example.test", cfg))
            self.assertNotIn("a@example.test", g.redact("fake-secret a@example.test", cfg))

    def test_state_separates_sites_and_sitemaps(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self.assertNotEqual(g.state_dir_for(root, g.SITE, "/sitemap.xml"),
                                g.state_dir_for(root, "https://example.test/", "/sitemap.xml"))
            self.assertNotEqual(g.state_dir_for(root, g.SITE, "/sitemap.xml"),
                                g.state_dir_for(root, g.SITE, "/other.xml"))

    def test_export_baseline_then_change_and_delivery(self):
        history = {}
        lines = [f"{T} INFO DISCOVERY unique_urls=1 baseline=True",
                 f"{T} INFO PAGE url={A} html_metadata=current snapshot={{}}",
                 f"{T} INFO SCAN_SUMMARY pages=1 requests=2 changed_fields=0 unobserved=0"]
        with patch.dict(os.environ, {"GITHUB_REPOSITORY":"owner/project","GITHUB_EVENT_NAME":"schedule"}, clear=True):
            result = g.build_dashboard(CONFIG,{A:PAGE},{"baseline":"complete"},history,[],{},0,lines,T,T)
            self.assertEqual(result["workflowUrl"],"https://github.com/owner/project/actions/workflows/seo-monitor.yml")
            self.assertTrue(result["pages"][A]["checked_in_last_run"])
            self.assertEqual(result["runs"][0]["changes"],0)
            self.assertEqual(result["changes"],[])
            body = monitor.alert_body([{"url":A,"field":"title","old":["Old"],"new":["New"],"detected_at":T}])
            lines[-1] = f"{T} INFO SCAN_SUMMARY pages=1 requests=2 changed_fields=1 unobserved=0"
            result = g.build_dashboard(CONFIG,{A:{**PAGE,"title":["New"]}},{"baseline":"complete"},history,
                                       [("evt",body,T)],{},0,lines,T,T)
            self.assertEqual(result["changes"][0]["old"],["Old"])
            self.assertEqual(result["changes"][0]["new"],["New"])
            self.assertEqual(result["changes"][0]["delivery"],"Recorded in log")
            result = g.build_dashboard({**CONFIG,"alert_mode":"email"},{A:PAGE},{"baseline":"complete"},history,
                                       [("evt",body,T)],{},0,lines,T,T)
            self.assertEqual(result["changes"][0]["delivery"],"Recorded in log")

    def test_incomplete_and_previous_observation_preserved(self):
        history={"observations":{A:{"at":T,"html_metadata":"current"}}}
        lines = [f"{T} ERROR SITEMAP_UNOBSERVED url=https://example.test/sitemap.xml; membership unchanged; timeout"]
        result=g.build_dashboard(CONFIG,{A:PAGE},{"baseline":"complete","sitemap_health":"unavailable"},history,[],{},1,lines,T,T)
        p=result["pages"][A]
        self.assertFalse(p["checked_in_last_run"])
        self.assertEqual(p["last_observed_at"],T)
        self.assertEqual(p["title"],["Old"])
        self.assertEqual(result["runs"][-1]["result"],"incomplete")
        self.assertFalse(result["runs"][-1]["discoveryComplete"])

    def test_pending_delivery_retry_and_escape_values(self):
        body=monitor.alert_body([{"url":A,"field":"title","old":["A\nB"],"new":["<script>"],"detected_at":T}])
        pending=g.update_delivery([("evt",body,None)],{},"email")
        self.assertEqual(pending["evt"]["label"],"Pending SMTP delivery")
        accepted=g.update_delivery([("evt",body,T)],pending,"email")
        self.assertEqual(accepted["evt"]["label"],"Accepted by SMTP")
        self.assertEqual(g.parse_changes(body,"evt","Accepted")[0]["old"],["A\nB"])
        self.assertEqual(g.parse_changes(body,"evt","Accepted")[0]["new"],["<script>"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
