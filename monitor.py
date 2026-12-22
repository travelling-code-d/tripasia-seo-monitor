#!/usr/bin/env python3
"""Persistent, polite SEO change monitor. Python 3.10+; standard library only."""
import argparse
import datetime as dt
import email.utils
import gzip
import hashlib
import io
import json
import logging
import os
import re
import smtplib
import sqlite3
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from email.message import EmailMessage
from html.parser import HTMLParser
from pathlib import Path

LOG = logging.getLogger("seo-monitor")
UA = "TripAsia-SEO-Monitor/1.0"
MAX_HTML = 8 * 1024 * 1024
MAX_XML = 52 * 1024 * 1024
RETRY_CODES = {429, 500, 502, 503, 504}
REDIRECTS = {301, 302, 303, 307, 308}
BOT_META = {"robots", "googlebot", "googlebot-news", "bingbot", "slurp",
            "yandexbot", "baiduspider", "oai-searchbot", "chatgpt-user"}
NON_AGENT = {"max-snippet", "max-image-preview", "max-video-preview",
             "unavailable_after", "indexifembedded"}
NOT_OBSERVED = "not previously observed"


def utcnow():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def clean(s):
    return " ".join((s or "").split())


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def origin(url):
    p = urllib.parse.urlsplit(url)
    return (p.scheme.lower(), (p.hostname or "").lower(),
            p.port or (443 if p.scheme.lower() == "https" else 80))


def same_site(url, site):
    p = urllib.parse.urlsplit(url)
    return (p.scheme in {"http", "https"} and not p.username and not p.password
            and origin(url) == origin(site))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass
class Response:
    url: str
    status: int
    headers: object
    body: bytes

    @property
    def target(self):
        value = self.headers.get("Location")
        return urllib.parse.urljoin(self.url, value.strip()) if value else None


class Unobserved(Exception):
    """Transport/parser error: do not infer a change from a missing observation."""


class RateLimited(Unobserved):
    pass


class Fetcher:
    def __init__(self, timeout=20):
        self.opener = urllib.request.build_opener(NoRedirect())
        self.timeout = timeout
        self.last_start = None
        self.requests = 0

    def _once(self, url, max_bytes):
        if self.last_start is not None:
            time.sleep(max(0, 1.0 - (time.monotonic() - self.last_start)))
        self.last_start = time.monotonic()
        self.requests += 1
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept-Encoding": "identity", "Accept": "*/*"})
        try:
            response = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            response = error  # actual HTTP status is an observation, not an exception
        with response:
            # Redirect/error HTML is intentionally not parsed as page metadata.
            body = response.read(max_bytes + 1) if 200 <= response.code < 300 else b""
            if len(body) > max_bytes:
                raise Unobserved("response exceeds configured size cap")
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                body = unzip(body, max_bytes)
            return Response(url, response.code, response.headers, body)

    def get(self, url, max_bytes=MAX_HTML):
        for attempt in range(2):
            try:
                response = self._once(url, max_bytes)
            except (OSError, urllib.error.URLError, TimeoutError) as error:
                if attempt:
                    raise Unobserved(f"request failed after retry: {error}") from error
                LOG.warning("RETRY url=%s reason=%s", url, error)
                time.sleep(2)
                continue
            if response.status not in RETRY_CODES:
                return response
            if attempt:
                if response.status == 429:
                    raise RateLimited("HTTP 429 persists; ending scan to respect server")
                return response
            delay = 2
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    try:
                        until = email.utils.parsedate_to_datetime(retry_after)
                        delay = max(delay, (until - dt.datetime.now(dt.timezone.utc)).total_seconds())
                    except (TypeError, ValueError, OverflowError):
                        pass
            if delay > 60:
                raise RateLimited(f"HTTP {response.status}, Retry-After > 60s; ending scan")
            LOG.warning("RETRY url=%s status=%s delay=%.1fs", url, response.status, delay)
            time.sleep(delay)
        raise Unobserved("no response")


def unzip(data, limit=MAX_XML):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as file:
            content = file.read(limit + 1)
    except (OSError, EOFError) as error:
        raise Unobserved(f"invalid gzip: {error}") from error
    if len(content) > limit:
        raise Unobserved("decompressed response exceeds size cap")
    return content


def sitemap_urls(fetcher, root_url, site):
    """All-or-nothing discovery; never infer removal from a partial index."""
    visited = set()
    pages = set()

    def walk(url, depth=0):
        if depth > 12 or len(visited) >= 5000:
            raise Unobserved("sitemap nesting/file cap reached")
        if url in visited:
            return
        if not same_site(url, site):
            raise Unobserved(f"out-of-scope sitemap: {url}")
        visited.add(url)
        response = fetcher.get(url, MAX_XML)
        hops = 0
        while response.status in REDIRECTS and response.target:
            target = response.target
            if not same_site(target, site) or hops >= 5 or target in visited:
                raise Unobserved(f"invalid sitemap redirect: {target}")
            visited.add(target)
            response = fetcher.get(target, MAX_XML)
            hops += 1
        if response.status != 200:
            raise Unobserved(f"sitemap {url} HTTP {response.status}")
        body = response.body
        if body.startswith(b"\x1f\x8b"):
            body = unzip(body)
        try:
            root = ET.fromstring(body)
        except ET.ParseError as error:
            raise Unobserved(f"sitemap XML malformed: {url}: {error}") from error
        name = root.tag.split("}")[-1]
        if name == "sitemapindex":
            entries = root.findall("{*}sitemap")
            LOG.info("SITEMAP_INDEX url=%s child_files=%s", url, len(entries))
            for entry in entries:
                child = clean(entry.findtext("{*}loc"))
                if not child:
                    raise Unobserved(f"missing sitemap loc: {url}")
                walk(urllib.parse.urljoin(response.url, child), depth + 1)
        elif name == "urlset":
            entries = root.findall("{*}url")
            LOG.info("SITEMAP_FILE url=%s entries=%s", url, len(entries))
            for entry in entries:
                loc = clean(entry.findtext("{*}loc"))
                if not loc or not same_site(loc, site) or urllib.parse.urlsplit(loc).fragment:
                    raise Unobserved(f"invalid or out-of-scope page loc: {loc}")
                pages.add(loc)
        else:
            raise Unobserved(f"not a sitemap XML document: {url}")
    walk(root_url)
    return pages


def policies(groups):
    """Normalize only indexing/link-following semantics. Restrictive tokens win."""
    result = {"all": "index, follow"}
    for agent, values in groups.items():
        # Only standalone robots directives, not words within other directives.
        tokens = {x.strip().lower() for v in values for x in re.split(r"[,;]", v)}
        # Accept space-separated forms as well (common malformed but interpretable input).
        flags = set()
        for token in tokens:
            if re.fullmatch(r"(?:index|noindex|follow|nofollow|all|none)(?:\s+(?:index|noindex|follow|nofollow|all|none))*", token):
                flags.update(token.split())
        index = "noindex" if flags & {"none", "noindex"} else "index"
        follow = "nofollow" if flags & {"none", "nofollow"} else "follow"
        if agent == "all" or index == "noindex" or follow == "nofollow":
            result[agent] = f"{index}, {follow}"
    return result


def header_policies(headers):
    groups = {}
    for value in headers.get_all("X-Robots-Tag", []):
        scope = "all"
        for part in value.split(","):
            part = part.strip()
            prefix = re.match(r"^([a-zA-Z0-9_.-]+)\s*:\s*(.*)$", part)
            if prefix and prefix.group(1).lower() not in NON_AGENT:
                scope = prefix.group(1).lower()
                part = prefix.group(2)
            groups.setdefault(scope, []).append(part)
    return policies(groups)


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.titles, self.h1s, self.canonicals = [], [], []
        self.meta = {}
        self.base = None
        self.capture = None
        self.buffer = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {"script", "style"}:
            self.ignored += 1
        if self.ignored:
            return
        if tag in {"title", "h1"}:
            if self.capture:
                self.finish_capture()
            self.capture = tag
            self.buffer = []
        elif tag == "meta" and (a.get("name") or "").lower() in BOT_META:
            agent = (a["name"] or "").lower()
            self.meta.setdefault("all" if agent == "robots" else agent, []).append(a.get("content") or "")
        elif tag == "base" and self.base is None and a.get("href"):
            self.base = a["href"]
        elif tag == "link" and "canonical" in (a.get("rel") or "").lower().split():
            self.canonicals.append(a.get("href") or "")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.ignored:
            self.ignored -= 1
            return
        if tag == self.capture:
            self.finish_capture()

    def handle_data(self, data):
        if self.capture and not self.ignored:
            self.buffer.append(data)

    def finish_capture(self):
        values = self.titles if self.capture == "title" else self.h1s
        values.append(clean("".join(self.buffer)))
        self.capture = None
        self.buffer = []

    def result(self, url):
        if self.capture:
            self.finish_capture()
        base = urllib.parse.urljoin(url, self.base or url)
        return {"title": self.titles, "h1": self.h1s,
                "canonical": sorted(urllib.parse.urljoin(base, item.strip())
                                    if item.strip() else "" for item in self.canonicals),
                "robots_meta": policies(self.meta)}


def http_canonicals(response):
    # RFC 8288 link values with a canonical rel; no external request needed.
    found = []
    for line in response.headers.get_all("Link", []):
        for match in re.finditer(r"<([^>]*)>\s*((?:;[^,]*)?)", line):
            rel = re.search(r';\s*rel\s*=\s*(?:"([^"]*)"|([^;,\s]+))',
                            match.group(2), re.I)
            if rel and "canonical" in (rel.group(1) or rel.group(2)).lower().split():
                found.append(urllib.parse.urljoin(response.url, match.group(1).strip()))
    return sorted(found)


def observe(response, previous):
    # Keep last valid HTML fields if a page temporarily redirects/errors.
    result = dict(previous or {})
    result.update({"http_status": response.status,
                   "redirect_to": response.target if response.status in REDIRECTS else None,
                   "x_robots_tag": header_policies(response.headers),
                   "canonical_http": http_canonicals(response),
                   "in_sitemap": True})
    content_type = response.headers.get_content_type()
    if 200 <= response.status < 300:
        result["representation"] = "html" if content_type in {"text/html", "application/xhtml+xml"} else content_type
        if result["representation"] == "html":
            encoding = response.headers.get_content_charset() or "utf-8"
            try:
                html = response.body.decode(encoding, errors="replace")
            except LookupError:
                html = response.body.decode("utf-8", errors="replace")
            parser = PageParser()
            try:
                parser.feed(html)
                parser.close()
            except (ValueError, AssertionError) as error:
                raise Unobserved(f"HTML parsing failed: {error}") from error
            result.update(parser.result(response.url))
    return result


def change_records(url, previous, current, now):
    if previous is None:
        return [{"url": url, "field": "in_sitemap", "old": False, "new": True,
                 "detected_at": now}]
    return [{"url": url, "field": field, "old": previous.get(field, NOT_OBSERVED),
             "new": value, "detected_at": now}
            for field, value in sorted(current.items())
            if field in previous and previous[field] != value]


def init_db(conn):
    conn.executescript("""
      CREATE TABLE IF NOT EXISTS pages (url TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY, body TEXT NOT NULL, sent_at TEXT);
    """)


def alert_body(changes):
    return "\n\n".join(
        f"URL: {change['url']}\nField: {change['field']}\n"
        f"Old: {dump(change['old'])}\nNew: {dump(change['new'])}\n"
        f"Detected (UTC): {change['detected_at']}" for change in changes)


def enqueue(conn, changes):
    if changes:
        body = alert_body(changes)
        event_id = hashlib.sha256(body.encode()).hexdigest()[:20]
        conn.execute("INSERT OR IGNORE INTO outbox(id,body) VALUES(?,?)", (event_id, body))


def send_email(config, event_id, body):
    smtp = config["smtp"]
    message = EmailMessage()
    message["Subject"] = f"[SEO monitor] {config['site_url']} — changes ({event_id})"
    message["From"] = smtp["from"]
    message["To"] = ", ".join(config["recipients"])
    message["Message-ID"] = f"<seo-{event_id}@monitor.local>"
    message.set_content(body)
    password = os.environ.get(smtp.get("password_env", "SEO_SMTP_PASSWORD"))
    if smtp.get("username") and not password:
        raise ValueError("SMTP password environment variable not set")
    mode = smtp.get("security", "starttls")
    context = ssl.create_default_context()
    if mode == "ssl":
        client = smtplib.SMTP_SSL(smtp["host"], smtp.get("port", 465),
                                 timeout=30, context=context)
    elif mode == "starttls":
        client = smtplib.SMTP(smtp["host"], smtp.get("port", 587), timeout=30)
    else:
        raise ValueError("smtp.security must be ssl or starttls")
    with client:
        if mode == "starttls":
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        if smtp.get("username"):
            client.login(smtp["username"], password)
        refused = client.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)


def deliver(conn, config):
    rows = conn.execute("SELECT id,body FROM outbox WHERE sent_at IS NULL ORDER BY rowid").fetchall()
    for event_id, body in rows:
        try:
            LOG.info("ALERT id=%s mode=%s\n%s", event_id, config["alert_mode"], body)
            if config["alert_mode"] == "email":
                send_email(config, event_id, body)
            conn.execute("UPDATE outbox SET sent_at=? WHERE id=?", (utcnow(), event_id))
        except (OSError, ValueError, KeyError, smtplib.SMTPException) as error:
            LOG.error("ALERT_PENDING id=%s delivery failed: %s", event_id, error)
            return False
    return True


def scan(conn, config, fetcher):
    site = config["site_url"]
    sitemap = urllib.parse.urljoin(site.rstrip("/") + "/", config.get("sitemap_path", "sitemap.xml"))
    stored = dict(conn.execute("SELECT key,value FROM meta"))
    if stored.get("site") and stored["site"] != site:
        raise ValueError("database belongs to another site; use a different database path")
    conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('site',?)", (site,))
    previous = {url: json.loads(value) for url, value in conn.execute("SELECT url,snapshot FROM pages")}
    baseline = stored.get("baseline") != "complete"
    changes = []
    if not baseline:
        try:
            discovered = sitemap_urls(fetcher, sitemap, site)
        except (Unobserved, ValueError) as error:
            LOG.error("SITEMAP_UNOBSERVED url=%s; membership unchanged; %s", sitemap, error)
            failures = int(stored.get("discovery_failures", "0")) + 1
            conn.execute("INSERT OR REPLACE INTO meta VALUES('discovery_failures',?)", (str(failures),))
            if failures >= 2 and stored.get("sitemap_health") != "unavailable":
                changes.append({"url": sitemap, "field": "sitemap_health", "old": "discovery complete",
                                "new": "discovery incomplete in two consecutive scans", "detected_at": utcnow()})
                conn.execute("INSERT OR REPLACE INTO meta VALUES('sitemap_health','unavailable')")
                enqueue(conn, changes)
            return False, len(changes)
        if stored.get("sitemap_health") == "unavailable":
            changes.append({"url": sitemap, "field": "sitemap_health",
                            "old": "discovery incomplete in two consecutive scans",
                            "new": "discovery complete", "detected_at": utcnow()})
    else:
        try:
            discovered = sitemap_urls(fetcher, sitemap, site)
        except (Unobserved, ValueError) as error:
            LOG.error("BASELINE_INCOMPLETE sitemap=%s: %s", sitemap, error)
            return False, 0
    conn.execute("INSERT OR REPLACE INTO meta VALUES('sitemap_health','reachable')")
    conn.execute("INSERT OR REPLACE INTO meta VALUES('discovery_failures','0')")
    LOG.info("DISCOVERY unique_urls=%d baseline=%s", len(discovered), baseline)
    for url, old in previous.items():
        if old.get("in_sitemap") and url not in discovered:
            new = {**old, "in_sitemap": False}
            if not baseline:
                changes.extend(change_records(url, old, new, utcnow()))
            conn.execute("UPDATE pages SET snapshot=? WHERE url=?", (dump(new), url))
            LOG.info("REMOVED_FROM_SITEMAP url=%s", url)
    # Membership comes from a complete sitemap, independent of page fetch success.
    # Record all additions before the fetch loop (even if a rate-limit stops the loop).
    for url in sorted(discovered):
        old = previous.get(url)
        if old is None or not old.get("in_sitemap"):
            member = {**(old or {}), "in_sitemap": True}
            if not baseline:
                changes.extend(change_records(url, old, member, utcnow()))
            conn.execute("INSERT OR REPLACE INTO pages VALUES(?,?)", (url, dump(member)))
            previous[url] = member
            LOG.info("ADDED_TO_SITEMAP url=%s", url)
    unobserved = 0
    for url in sorted(discovered):
        old = previous[url]
        try:
            current = observe(fetcher.get(url), old)
            current_html = (200 <= current["http_status"] < 300
                            and current.get("representation") == "html")
            LOG.info("PAGE url=%s html_metadata=%s snapshot=%s", url,
                     "current" if current_html else "last_valid_if_any", dump(current))
        except RateLimited as error:
            LOG.error("SCAN_STOPPED url=%s %s", url, error)
            unobserved += 1 # remaining pages are not checked after rate limiting
            break
        except (Unobserved, ValueError) as error:
            LOG.error("PAGE_UNOBSERVED url=%s %s", url, error)
            unobserved += 1
            # Membership is already known; leave last valid page values intact.
            continue
        if not baseline:
            changes.extend(change_records(url, old, current, utcnow()))
        conn.execute("INSERT OR REPLACE INTO pages VALUES(?,?)", (url, dump(current)))
    if baseline:
        if unobserved == 0:
            conn.execute("INSERT OR REPLACE INTO meta VALUES('baseline','complete')")
            LOG.info("BASELINE_CREATED pages=%s (no alert on first successful scan)", len(discovered))
        else:
            LOG.warning("BASELINE_INCOMPLETE; will retry next run; no initial alerts")
    enqueue(conn, changes)
    LOG.info("SCAN_SUMMARY pages=%d requests=%d changed_fields=%d unobserved=%d",
             len(discovered), fetcher.requests, len(changes), unobserved)
    return unobserved == 0, len(changes)


def check_config(config):
    if not config.get("site_url") or not same_site(config["site_url"], config["site_url"]):
        raise ValueError("site_url must be an absolute http(s) URL")
    config.setdefault("alert_mode", "log")
    if config["alert_mode"] not in {"log", "email"}:
        raise ValueError("alert_mode must be log or email")
    if config["alert_mode"] == "email":
        if not config.get("recipients") or not config.get("smtp"):
            raise ValueError("email mode requires recipients and SMTP settings")
    return config


def run_once(config, db_path):
    LOG.info("RUN_START utc=%s site=%s", utcnow(), config["site_url"])
    with sqlite3.connect(db_path, timeout=2) as conn:
        init_db(conn)
        # One writer across the whole scan prevents overlapping cron runs.
        conn.execute("BEGIN IMMEDIATE")
        stored_site = conn.execute("SELECT value FROM meta WHERE key='site'").fetchone()
        if stored_site and stored_site[0] != config["site_url"]:
            raise ValueError("database belongs to another site; use a separate database")
        ok, changes = scan(conn, config, Fetcher(config.get("timeout_seconds", 20)))
        conn.commit()
        # Hold a database write lock during delivery to prevent competing senders.
        conn.execute("BEGIN IMMEDIATE")
        delivered = deliver(conn, config)
        conn.commit()
    LOG.info("RUN_END utc=%s status=%s changes=%s", utcnow(),
             "ok" if ok and delivered else "incomplete", changes)
    return 0 if ok and delivered else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    parser.add_argument("--db", type=Path, default=Path("state.sqlite3"))
    parser.add_argument("--every", type=int, default=0, metavar="MINUTES",
                        help="repeat indefinitely; default runs once for cron")
    args = parser.parse_args()
    logging.Formatter.converter = time.gmtime
    logging.basicConfig(level=logging.INFO, format="%(asctime)sZ %(levelname)s %(message)s",
                        datefmt="%Y-%m-%dT%H:%M:%S")
    try:
        config = check_config(json.loads(args.config.read_text(encoding="utf-8")))
        if args.every < 0:
            raise ValueError("--every must be non-negative")
        args.db.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                code = run_once(config, args.db)
            except sqlite3.OperationalError as error:
                LOG.error("DATABASE_BUSY_OR_ERROR: %s", error)
                code = 1
            if not args.every:
                return code
            LOG.info("NEXT_RUN in %s minutes (after scan end)", args.every)
            time.sleep(args.every * 60)
    except KeyboardInterrupt:
        LOG.info("Stopped by operator")
        return 0
    except (ValueError, OSError, TypeError, KeyError, sqlite3.Error) as error:
        LOG.error("MONITOR_ERROR %s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
