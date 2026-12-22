# TripAsia SEO Monitor — ready for GitHub Pages

**GitHub Actions runs the actual Python monitor; GitHub Pages hosts the dashboard.** The site is static and needs no server, paid crawler or Python installation on your own computer. A separate Git branch stores the baseline between runs.

The included dashboard snapshot is from real verification runs before GitHub deployment. The first successful workflow creates a fresh baseline on GitHub, and later runs detect changes. SMTP is optional to start; no real email is sent until you configure it.

The workflow repeats automatically at **:07 and :37 of every hour (UTC)**, based on GitHub's scheduled workflow service. GitHub may delay or skip a scheduled execution; the dashboard labels its next check as planned and shows the actual last completed run.

### What the dashboard shows

- Latest sitemap URL membership, HTTP status, redirect destination, indexing directives, canonical(s), title and H1.
- URL inventory, current SEO flags, latest confirmed observations and date/time, CSV export.
- Execution history, detected changes with old/new values and timestamps, email delivery state.
- Last run and planned next scheduled check, plus a link to the manual workflow run.
- Incomplete scans are marked and previous valid observations are kept rather than invented. An old dashboard snapshot is not proof the workflow is running: check the latest date/time and the Actions tab.

GitHub Pages cannot call a local Python script from a browser. The manual check is intentionally launched through GitHub Actions, where the repository owner/collaborators authorize execution. GitHub Pages will deploy the resulting new JSON; click **Refresh** after the workflow finishes.

## Optional: point at another site

Under **Settings → Secrets and variables → Actions → Variables**, you may add:

| Variable | Default |
|---|---|
| `SEO_SITE_URL` | `https://tripasia-test-site-974959403130.asia-southeast1.run.app/` |
| `SEO_SITEMAP_PATH` | `/sitemap.xml` |
| `SEO_ALERT_MODE` | `log` |

Changing the site URL or sitemap path creates a separate state directory in the persistence branch. The first successful check of the new target creates its own baseline. This monitor intentionally stays within the configured origin. Never point a public dashboard at private or sensitive URLs or include access tokens in URLs.

## Optional: enable real email alerts

The requested email logic is implemented. To enable it, use a real SMTP relay/account allowed to send email from your chosen address; do **not** enter credentials in the repository source, dashboard, or a ZIP.

Go to **Settings → Secrets and variables → Actions → Secrets → New repository secret** and add:

| Secret | Example / value |
|---|---|
| `SEO_ALERT_RECIPIENTS` | Recipient email addresses, separated by commas |
| `SEO_SMTP_HOST` | SMTP hostname supplied by your provider |
| `SEO_SMTP_FROM` | Verified sender address |
| `SEO_SMTP_USERNAME` | SMTP login, if required by the provider |
| `SEO_SMTP_PASSWORD` | SMTP password or app password, if authentication is required |

Then create the following **repository Variables** (not secrets):

| Variable | Value |
|---|---|
| `SEO_ALERT_MODE` | `email` |
| `SEO_SMTP_SECURITY` | `starttls` (default) or `ssl` |
| `SEO_SMTP_PORT` | Usually `587` for STARTTLS, `465` for SSL |

Run the workflow again and check the dashboard's configuration/alert tabs. It sends a digest **only when a meaningful change has been detected**, or when an unsent digest is being retried. The first completed baseline does not send an alert, and switching to email mode does not retroactively send old log-only alerts.

A delivery result of **Accepted by SMTP** means the SMTP server accepted the message, not that it arrived in someone's inbox. Failed delivery is retained and retried on a later check. Real SMTP credentials were not supplied in the assignment; the email path was unit-tested, not verified against a real mailbox.

## How it works

The code is intentionally dependency-free Python 3.10+ and uses SQLite.

1. `.github/workflows/seo-monitor.yml` runs on a manual trigger, qualifying push to main, and a 30-minute schedule. It runs tests, restores the `seo-monitor-state` branch, and launches `github_run.py`.
2. `github_run.py` prepares an ephemeral config from repository variables and secrets, invokes the actual `monitor.py` script, and captures its sanitized logs.
3. `monitor.py` downloads the sitemap index and all child sitemaps (including gzip), deduplicates URL membership, performs sequential HTTP checks, compares normalized SEO fields against its persistent database, and queues/dispatches meaningful alert digests. It ignores robots.txt for the exercise and names its User-Agent `TripAsia-SEO-Monitor/1.0`.
4. The Python adapter exports `site/dashboard.json` containing the observed values, alert status and recent history. It stores the SQLite database and sanitized latest run log on the state branch, then the workflow deploys only the `site/` directory using the official Pages artifact actions.
5. `site/index.html` reads that relative JSON (so project-path GitHub Pages URLs work). No credentials, writable API, database or executable Python process are exposed by the public dashboard.

The first complete scan establishes a baseline. Each later digest includes URL, field, previous value, new value, and detected-at UTC timestamp. Sitemap removals are detected only against a complete sitemap set. A network error retains the prior observation; a 429 stops the scan rather than flooding the site; common 5xx responses are retried. Two consecutive sitemap discovery failures after baseline create a separate health event. Duplicate alerts are avoided by persisting both state and queued delivery across invocations. HTML canonical duplicates, HTTP canonical Link headers, non-HTML MIME types and non-200 responses are tracked as extra technical signals.

Title/H1 whitespace and encoded entities are normalized. Equivalent index/follow directives and relative/absolute canonical and redirect forms are normalized. Cosmetic HTML, prices, body hashes, lastmod, dates and cookies are intentionally ignored. Raw HTML (not rendered JavaScript) is inspected. Error and redirect HTML is not mistaken for the original page metadata.

A scan or email problem is recorded in the dashboard and the workflow reports failure after publishing the incomplete result. A state-save failure stops deployment rather than silently discarding the baseline.

## Repository layout

```text
.github/workflows/seo-monitor.yml  Schedule, persistence and Pages deployment
monitor.py                        Actual SEO scanner and email logic
github_run.py                     Actions adapter, dashboard JSON export
config.example.json                Example for the standalone Python CLI
test_monitor.py                    Original SEO scanner tests
test_github_run.py                 GitHub adapter regression tests
test_dashboard.mjs                 Static dashboard regression test
site/index.html                    Responsive, static dashboard
site/dashboard.json                Pre-deployment verified snapshot
site/.nojekyll                      No Jekyll processing
evidence/                           Actual local verification logs and test output
README.md                          This setup, operation and limits guide
```
