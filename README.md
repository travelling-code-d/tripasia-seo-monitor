# TripAsia SEO Monitor — ready for GitHub Pages

A deployable version of the Part 2 assignment. **GitHub Actions runs the actual Python monitor; GitHub Pages hosts the dashboard.** The site is static and needs no server, paid crawler or Python installation on your own computer. A separate Git branch stores the baseline between runs.

The included dashboard snapshot is from real verification runs before GitHub deployment. The first successful workflow creates a fresh baseline on GitHub, and later runs detect changes. SMTP is optional to start; no real email is sent until you configure it.

## Quick setup — upload the folder and enable Pages

1. **Extract this ZIP.** On GitHub, create a **new repository** (for example `tripasia-seo-monitor`) with default branch `main`. For a free GitHub Pages site, choose a public repository; a public repo and its dashboard are visible to anyone. Do not initialize a competing README if you plan to push all files by Git.
2. Upload **the contents of the extracted folder to the repository root**, not the ZIP and not a nested folder. Use GitHub Desktop to publish the folder, or GitHub's **Add file → Upload files**. Confirm that GitHub shows the hidden folder and file `.github/workflows/seo-monitor.yml`. If your file picker skipped it, add that file via **Add file → Create new file** using that exact path and paste its contents. This is essential: it runs the monitor.
3. In the repository, open **Settings → Pages → Build and deployment → Source → GitHub Actions**. The first upload may have triggered a workflow before Pages was enabled; if so, ignore that initial deployment failure.
4. Open **Actions → SEO monitor and GitHub Pages → Run workflow → main → Run workflow**. The first live scan detects the sitemap and establishes the baseline; the workflow saves it and publishes the dashboard.
5. Find the dashboard URL in **Settings → Pages**, or in the successful workflow's **Deploy to GitHub Pages** step. It will normally be `https://YOUR-USERNAME.github.io/tripasia-seo-monitor/`. The dashboard's **Run check on GitHub** button opens the workflow page; a repository collaborator can trigger an additional check there.

**That's enough to run the monitor in log mode.** The workflow repeats automatically at **:07 and :37 of every hour (UTC)**, based on GitHub's scheduled workflow service. GitHub may delay or skip a scheduled execution; the dashboard labels its next check as planned and shows the actual last completed run.

The workflow creates a branch named `seo-monitor-state` automatically on its first successful state save. Do not delete it or protect it against the repository's workflow token. It persists previous snapshots, detection records, delivery state and scan history, so a new runner does not reset the monitor each time.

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

Only `site/` is published. State commits are stored in the dedicated `seo-monitor-state` branch, under a directory per target. The workflow token uses write permission for contents only in the scan job; deployment uses the required Pages and OIDC permissions. Repository rules may restrict these permissions; if the branch push fails, review the workflow log and repository/organization Actions policy. Do not give the workflow a personal access token unless your organization has a specific approved requirement.

## Test locally before uploading (optional)

In a terminal with Python 3.10 or later:

```bash
python -m unittest -v test_monitor.py test_github_run.py
# Optional, if Node.js is installed: node test_dashboard.mjs
python github_run.py --state-dir state --site-dir site
python -m http.server 8000 --directory site
```

Open `http://localhost:8000`. Run the adapter again using the same state directory to compare against the existing baseline and refresh the page. A file:// URL may block fetching dashboard.json, so use the local HTTP server or Pages URL. For standalone scheduling or SMTP config, `monitor.py --config config.example.json --db state.sqlite3 --every 30` is still available; edit a private copy of the example configuration as needed.

## Real verification / known limits

**Observed:** On 22 Dec 2026 the actual GitHub adapter was executed locally twice against TripAsia. Each scan discovered 12 URLs in the two child sitemaps and made 15 HTTP requests. All 12 pages were observed in both scans; the second scan detected zero changed fields. All 18 Python tests passed, the static dashboard regression test passed, and a local Git test restored the persisted SQLite baseline and both run records from a fresh checkout. The included `evidence/` folder contains the actual logs (not simulated GitHub deployment). GitHub Pages cannot be published without a repository owned by you and the Pages settings enabled; this ZIP prepares every file, but no repository was created in your account here. It must still be uploaded and enabled. A public repository's source and state branch are visible, as are the sitemap URLs and metadata on the Pages site; **only use this public setup for the supplied fictional site or other publicly shareable data**. The secrets are not stored in either branch. Private Pages availability depends on your GitHub plan and organization settings.

- The 30-minute schedule is best effort, may be delayed/skipped under GitHub load, and scheduled workflows in public repositories can be disabled after 60 days without repository activity. The committed state branch is durable, not a guarantee of uptime.
- Checks cannot see changes that occur and revert between scans. Failed discovery/requests may delay detection. Actual index inclusion, rankings and JS-rendered content require separate checks.
- The demo site is small; long or very large sitemaps may exceed the 15-minute Actions job timeout and should be batched. One request per second is enforced within the monitor process. Avoid running multiple independent monitors against the same target at the same time: pause the existing ChatGPT hourly monitor once the GitHub workflow is working.
- SMTP secrets are optional; no mail is sent in log mode. Public GitHub runner network policies or mail-provider restrictions can prevent outbound SMTP. The adapter marks such delivery as pending, not sent.
- SQLite state and Git history grow over time; the exported dashboard caps history to 150 runs and 500 changed fields. Periodically review repository size and archive old state before retention needs change.
- The workflow's state branch push precedes Pages publication. If Pages deployment temporarily fails, the next workflow uses the persisted baseline again and republished history remains available.
- SMTP acceptance and persisting a delivery result cannot be made perfectly atomic across an SMTP server and a Git push; a crash between acceptance and persisting state could resend one digest. The monitor supplies a stable event identifier for deduplication.

### Reference documentation

- [GitHub Pages publishing source](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)
- [Custom Pages workflows](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)
- [Scheduled workflow behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
