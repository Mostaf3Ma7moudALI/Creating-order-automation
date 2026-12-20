# Rivaf Order Desk

Local review desk that turns **selected** order messages from the WhatsApp group `اوردرات رفاق 2026` into shipments on the Mega Technology admin site (`shippings.php?action=add`).

Nothing runs in the background. You open the dashboard, choose the message you want, review/edit the parsed fields, and press one button to fill and submit the shipping form automatically in the tool's own browser. Everything stays on this machine.

## Quick start

From this folder:

```bash
bash run.sh
```

or directly:

```bash
.venv/bin/python -m app
```

Then open <http://127.0.0.1:8787>.

A Python 3.13 environment with all dependencies and the Playwright Chromium build is already prepared at `.venv` (it symlinks to `~/.local/share/rivaf-order-automation/venv` because `/media/data` is mounted `noexec`). Keep using `.venv/bin/python` or `bash run.sh` rather than executing scripts directly from `/media/data`.

## First-time login (once)

1. Click **Open login windows**. A headed Chromium window opens with two tabs: WhatsApp Web and the shipping admin login page.
2. In the WhatsApp tab, scan the QR code with your phone. This links a new device, so WhatsApp stays usable on your phone/ZapZap at the same time.
3. In the shipping tab, sign in to `mega-technology.info` manually.
4. Back in the dashboard, click **Check sessions** until both chips show connected.

The login session lives in `data/browser-profile` on this machine. The app never asks for, reads, or stores your password.

## Configure the shipping form

1. Click **Inspect shipping form and load regions**.
2. The tool opens the add-shipment page, discovers the Arabic field labels, finds the submit button, and reads the region dropdown options.
3. Review the **Last inspection** summary in the dashboard. If any field needs attention, open `data/artifacts/form-discovery-latest.json` to see every detected control (id, name, label, options), then add CSS overrides under `[shipping.selectors]` in `config.toml` and inspect again.
4. Add region aliases under `[regions]` when the message text differs from the dropdown option, for example:

```toml
[regions]
"محافظة القليوبية بنها" = "القليوبية - بنها"
```

Region options are also stored in the local database so later parses prefill an exact match automatically. Existing open orders are updated when you inspect again.

## Daily workflow

1. **Fetch recent messages** reads the last `recent_limit` messages from the configured group. Alternatively click **Paste instead** and paste one order message.
2. Click the confirmed order message you want to process. The parser extracts:
   - customer name, mobile 1, mobile 2
   - region text and address
   - product price, shipping cost, and total (collection amount)
   - description (defaults to the line such as `بنى`) and service type (`تسليم و تحصيل`)
   - the footer line `تم الحجز نورتنا` is ignored
3. Review and edit any field. Use **Save draft** to store it.
4. Optional: click **Fill form only** for a dry run. The shipping form is filled in the tool browser and is **not** submitted.
5. Click **Create shipment**, check the confirmation dialog, and confirm. The browser fills the form and submits it.
6. Watch the result:
   - On success the order becomes **Created** and read-only, with the site reference and a screenshot link in **Submission history**.
   - On a site error it becomes **Failed** with the site message; you can edit and retry.
   - If the result is unclear, it is marked **uncertain**; verify the shipment on the shipping site before retrying.
   - **Reject** marks an order read-only without touching the shipping site.

### Duplicate protection

- If a create attempt already exists for the order, or the same mobile had a shipment created in the last 24 hours, the app returns a duplicate warning and asks you to confirm before creating another shipment.
- Clicking the create button twice or reloading mid-submission cannot create two shipments: the order is locked in a `submitting` state, and interrupted submissions are recovered on startup as failed with a reminder to verify the site.
- Every attempt is recorded before the browser is called, with a screenshot on fill/submit.

## Configuration (`config.toml`)

| Section | Key | Meaning |
| --- | --- | --- |
| `[app]` | `host`, `port` | Local dashboard address (default `127.0.0.1:8787`). |
| | `db_path`, `artifacts_dir`, `browser_profile` | Paths relative to the config file's folder. |
| `[browser]` | `headless` | Keep `false` so you can scan QR codes and sign in. |
| `[whatsapp]` | `group_name`, `url`, `recent_limit` | Group to read and how many recent messages to show (1-100). |
| `[shipping]` | `add_url`, `login_url` | Shipping site pages. |
| | `service_type` | Default service type (default `تسليم و تحصيل`). |
| | `default_product_name`, `default_description`, `default_notes` | Fallback values when the message leaves them blank. |
| | `print_label`, `print_label_option` | Print checkbox default (off) and optional template selection. |
| | `sender_branch`, `sender_phone`, `sender_address`, `sender_region` | Optional sender defaults; blank skips them. |
| `[shipping.selectors]` | field names | Optional CSS overrides if auto-discovery ties or picks the wrong control. |
| `[regions]` | message text -> dropdown text | Region alias map. |

If both auto-discovery and a configured selector fail, the error names the field so you can fix the selector and retry. Selector discovery is intentionally label-driven because the live form's exact markup is only known after you inspect it.

## Data and privacy

- `data/orders.db` - SQLite database of fetched messages, parsed orders, submission history and app state.
- `data/artifacts/` - screenshots of fill/submit attempts and `form-discovery-*.json` inspection files.
- `data/browser-profile/` - the persistent Chromium profile holding the logged-in sessions.
- `data/` is ignored by git. Delete it to reset the app (you will need to log in again).
- The server listens only on `127.0.0.1` by default.

## Tests

```bash
.venv/bin/python -m pytest tests/ -q
```

The suite covers the parser, region resolution and draft validation, config validation, the service/API flows with a fake gateway (including duplicate confirmation, failure/uncertain handling, reject, recovery, artifact safety), a Playwright test against a local mock Arabic shipping form (inspection, selector overrides, fill-only, submit success/error/confirm dialog, region and service failures), and synthetic WhatsApp DOM extraction. Browser tests launch headless Chromium and need no display; the app itself needs a desktop display for the login windows.

## Project layout

```
app/
  __main__.py   CLI entry point (uvicorn)
  config.py     TOML config loading and validation
  models.py     Draft model, normalization, validation
  parser.py     Deterministic Arabic order parser
  regions.py    Arabic normalization and region/option matching
  db.py         SQLite schema and state transitions
  shipping.py   Form discovery, fill, submit and result classification
  whatsapp.py   WhatsApp Web login check, group search, message extraction
  browser.py    Persistent Playwright browser thread and gateway
  service.py    Orchestration, safety rules, serialization
  web.py        FastAPI routes and error mapping
  templates/    Dashboard HTML
  static/       Dashboard CSS and JS
config.toml     Local configuration
tests/          Pytest suite
```

## Practical notes and limits

- Message selection is explicit: the tool only parses messages you click (or paste).
- The WhatsApp extraction matches current WhatsApp Web DOM patterns and keeps a synthetic-id fallback; if WhatsApp changes its markup, inspect the opened group manually and update `app/whatsapp.py`.
- Region matching exact-matches aliases first, then tries token-based matching against the live dropdown; if more than one option is close it asks you to choose rather than guessing.
- Live WhatsApp login and live shipping-site behavior (actual field markup, required sender fields, success/failure text) must be verified once using **Open login windows** and **Inspect shipping form**. Start with **Fill form only**, check the browser window, then try one approved **Create shipment**.
- The shipping form is submitted in the tool's browser with your logged-in session; do not run two dashboard actions at once (buttons lock while busy).
