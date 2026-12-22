#!/usr/bin/env python3
"""Run the real Python SEO monitor and export a static dashboard without exposing secrets."""
import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import urljoin

import monitor

ROOT = pathlib.Path(__file__).resolve().parent
SITE = "https://tripasia-test-site-974959403130.asia-southeast1.run.app/"
RUN_LIMIT = 150
CHANGE_LIMIT = 500


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def config_from_env():
    site = os.environ.get("SEO_SITE_URL", "").strip() or SITE
    sitemap = os.environ.get("SEO_SITEMAP_PATH", "").strip() or "/sitemap.xml"
    mode = os.environ.get("SEO_ALERT_MODE", "").strip().lower() or "log"
    result = {"site_url": site, "sitemap_path": sitemap, "alert_mode": mode, "timeout_seconds": 20}
    if mode == "email":
        security = os.environ.get("SEO_SMTP_SECURITY", "").strip().lower() or "starttls"
        if security not in {"ssl", "starttls"}:
            raise ValueError("SEO_SMTP_SECURITY must be ssl or starttls")
        recipients = [v.strip() for v in re.split(r"[,;]", os.environ.get("SEO_ALERT_RECIPIENTS", "")) if v.strip()]
        smtp = {
            "host": os.environ.get("SEO_SMTP_HOST", "").strip(),
            "port": int(os.environ.get("SEO_SMTP_PORT", "").strip() or (465 if security == "ssl" else 587)),
            "security": security,
            "from": os.environ.get("SEO_SMTP_FROM", "").strip(),
            "username": os.environ.get("SEO_SMTP_USERNAME", "").strip(),
            "password_env": "SEO_SMTP_PASSWORD",
        }
        missing = [key for key, value in (("SEO_ALERT_RECIPIENTS", recipients),
                    ("SEO_SMTP_HOST", smtp["host"]), ("SEO_SMTP_FROM", smtp["from"])) if not value]
        if smtp["username"] and not os.environ.get("SEO_SMTP_PASSWORD"):
            missing.append("SEO_SMTP_PASSWORD")
        if missing:
            raise ValueError("Email configuration incomplete. Set: " + ", ".join(missing))
        result.update({"recipients": recipients, "smtp": smtp})
    return monitor.check_config(result)


def state_dir_for(root, site, sitemap_path):
    key = hashlib.sha256((site + "\n" + sitemap_path).encode()).hexdigest()[:20]
    path = root / "sites" / key
    path.mkdir(parents=True, exist_ok=True)
    return path


def redact(text, config):
    # Store only sanitized operational logs. Keep SMTP connection settings and
    # credentials out of dashboard data and the public state branch.
    values = set(config.get("recipients", []))
    values.update(config.get("smtp", {}).get(key, "") for key in ("username", "from", "host"))
    values.add(os.environ.get("SEO_SMTP_PASSWORD", ""))
    for value in sorted((v for v in values if v), key=len, reverse=True):
        text = text.replace(value, "[redacted]")
    return text


def read_database(db_path):
    if not db_path.exists():
        return {}, {}, []
    with sqlite3.connect(db_path) as db:
        return ({url: json.loads(value) for url, value in db.execute("SELECT url,snapshot FROM pages")},
                dict(db.execute("SELECT key,value FROM meta")),
                db.execute("SELECT id,body,sent_at FROM outbox ORDER BY rowid").fetchall())


def parse_changes(body, event_id, delivery):
    changes = []
    for value in body.split("\n\n"):
        m = re.fullmatch(r"URL: (.+)\nField: (.+)\nOld: (.+)\nNew: (.+)\nDetected \(UTC\): (.+)", value)
        if not m:
            raise ValueError("Unexpected alert body format")
        url, field, old_raw, new_raw, at = m.groups()
        changes.append({"eventId": event_id, "url": url, "field": field, "old": json.loads(old_raw),
                        "new": json.loads(new_raw), "at": at, "delivery": delivery})
    return changes


def summarize_run(lines, pages, state, exit_code, started, finished, mode, kind):
    summary = None
    discovered = None
    checked = {}
    errors = []
    for line in lines:
        match = re.search(r"SCAN_SUMMARY pages=(\d+) requests=(\d+) changed_fields=(\d+) unobserved=(\d+)", line)
        if match:
            summary = tuple(map(int, match.groups()))
        match = re.search(r"DISCOVERY unique_urls=(\d+)", line)
        if match:
            discovered = int(match.group(1))
        match = re.search(r"PAGE url=(\S+) html_metadata=(\S+) snapshot=", line)
        if match:
            checked[match.group(1)] = {"at":line.split()[0], "html_metadata": match.group(2)}
        if re.search(r" (?:ERROR|WARNING) (?:PAGE_UNOBSERVED|SITEMAP_UNOBSERVED|SCAN_STOPPED|BASELINE_INCOMPLETE|ALERT_PENDING|MONITOR_ERROR|DATABASE_BUSY_OR_ERROR)\b", line):
            errors.append(line)
    count = discovered if discovered is not None else sum(1 for p in pages.values() if p.get("in_sitemap"))
    missing = count - len(checked)
    run = {"started": started, "finished": finished, "pages": count,
           "requests": summary[1] if summary else None, "changes": summary[2] if summary else None,
           "errors": max(0, missing), "checked": len(checked),
           "discoveryComplete": discovered is not None, "errorDetails": errors,
           "kind": kind, "result": "success" if exit_code == 0 else "incomplete",
           "alertMode": mode, "baselineComplete": state.get("baseline") == "complete",
           "workflowRun": os.environ.get("GITHUB_RUN_ID", "")}
    return run, checked


def update_delivery(rows, earlier, mode):
    result = {}
    for event_id, body, sent_at in rows:
        prior = earlier.get(event_id, {})
        if not sent_at:
            entry = {"label": "Pending SMTP delivery" if mode == "email" else "Pending log", "sentAt": None}
        elif prior.get("sentAt") == sent_at and prior.get("label"):
            entry = prior
        else:
            entry = {"label": "Accepted by SMTP" if mode == "email" else "Recorded in log",
                     "sentAt": sent_at}
        result[event_id] = entry
    return result


def build_dashboard(config, pages, meta, history, outbox, checked, exit_code, lines, started, finished):
    mode = config["alert_mode"]
    kind = {"schedule": "Scheduled GitHub check", "workflow_dispatch": "Manual GitHub check",
            "push": "Deployment check"}.get(os.environ.get("GITHUB_EVENT_NAME"), "Local verification")
    run, seen = summarize_run(lines, pages, meta, exit_code, started, finished, mode, kind)
    observations = history.get("observations", {})
    observations.update(seen)
    history["observations"] = observations
    runs = (history.get("runs", []) + [run])[-RUN_LIMIT:]
    history["runs"] = runs
    delivery = update_delivery(outbox, history.get("delivery", {}), mode)
    history["delivery"] = delivery
    changes = []
    for event_id, text, sent_at in outbox:
        changes.extend(parse_changes(text, event_id, delivery[event_id]["label"]))
    changes = changes[-CHANGE_LIMIT:]
    display = {}
    for url, values in pages.items():
        seen_before = observations.get(url)
        display[url] = {**values, "html_metadata": (seen_before or {}).get("html_metadata", "not_observed"),
                        "checked_in_last_run": url in seen,
                        "last_observed_at": (seen_before or {}).get("at")}
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    workflow = server + "/" + repo + "/actions/workflows/seo-monitor.yml" if repo else None
    return {"siteUrl": config["site_url"], "sitemapUrl": urljoin(config["site_url"].rstrip("/") + "/", config["sitemap_path"]),
            "pages": display, "runs": runs, "changes": changes, "lastChecked": finished,
            "schedule": bool(repo), "scheduleText": "Every 30 minutes at :07 and :37 UTC (planned)",
            "initialSnapshot": False, "mode": mode, "smtp": "configured" if mode == "email" else "not configured",
            "pendingAlerts": sum(1 for v in delivery.values() if not v.get("sentAt")), "workflowUrl": workflow,
            "siteHealth": meta.get("sitemap_health", "unknown"), "baselineComplete": meta.get("baseline") == "complete"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=pathlib.Path, default=ROOT / "state")
    parser.add_argument("--site-dir", type=pathlib.Path, default=ROOT / "site")
    args = parser.parse_args()
    try:
        config = config_from_env()
    except (ValueError, KeyError) as err:
        print(f"Configuration error: {err}", file=sys.stderr)
        return 2
    state_root = state_dir_for(args.state_dir, config["site_url"], config["sitemap_path"])
    db_path = state_root / "state.sqlite3"
    history_path = state_root / "history.json"
    history = read_json(history_path, {})
    started = now()
    with tempfile.TemporaryDirectory() as temp_dir:
        config_path = pathlib.Path(temp_dir) / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        # No shell interpolation and no credentials in command args or public state.
        proc = subprocess.Popen([sys.executable, "-u", str(ROOT / "monitor.py"), "--config", str(config_path),
                                 "--db", str(db_path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace")
        lines = []
        for line in proc.stdout:
            safe = redact(line.rstrip("\n"), config)
            print(safe, flush=True)
            lines.append(safe)
        code = proc.wait()
    finished = now()
    pages, meta, outbox = read_database(db_path)
    dashboard = build_dashboard(config, pages, meta, history, outbox, {}, code, lines, started, finished)
    write_json(history_path, history)
    (state_root / "latest.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_json(args.site_dir / "dashboard.json", dashboard)
    # Store a per-workflow outcome; publishing still occurs for incomplete observations
    # so the previous data is visibly labelled as stale instead of silently vanishing.
    (args.site_dir / ".monitor-result").write_text(str(code), encoding="ascii")
    print("Dashboard exported:", args.site_dir / "dashboard.json", "monitor exit code:", code)
    # Configuration/IO failures are fatal; scan or SMTP problems are explicitly
    # recorded in the dashboard and are surfaced by a later workflow status step.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
