# Limo AI Dispatcher

A vehicle-booking assistant for Chennai and Bangalore. It reads a customer's request, asks for missing or conflicting details, calculates a quote from the configured rate cards, checks fleet availability, creates a booking hold, and sends the customer an email when email is configured.

## Main features

- **Customer booking page:** `/` with trip type, date, time, passenger count, duration, AC preference, pickup and drop details.
- **Customer request understanding:** rule-based extraction works offline. The optional AI helper can fill genuinely missing details and improve wording. If a message gives conflicting dates, times or durations, the app asks the customer to clarify instead of guessing.
- **Pricing:** deterministic rate-card calculation, minimum hours, airport flat rates, peak-day rules, driver allowance and deposits. AI never calculates or changes prices.
- **Availability:** checks the regional fleet and active booking holds, with a 30-minute buffer around trips.
- **Duplicate protection:** repeated submissions with the same customer and trip details reuse the active booking instead of creating another booking or sending duplicate messages. Existing SQLite records are migrated and their duplicate fingerprints are backfilled; old duplicate holds are not silently deleted, so review and cancel any unwanted unpaid hold in the Owner dashboard.
- **Customer email:** Brevo API is recommended for hosted deployment. SMTP is available as a fallback. The customer email is saved with the booking; the owner can retry delivery from `/owner` if it fails.
- **Payment options:** Razorpay Payment Links (use Test Mode first) or manual UPI/bank-transfer verification by the owner. Razorpay webhooks are signature-verified; polling is also available while the server is awake. Duplicate webhook deliveries do not send duplicate confirmation emails. A second or late payment is flagged for owner review instead of being silently ignored.
- **Owner dashboard:** `/owner` is protected by `ADMIN_KEY`. It shows bookings, payment state and email delivery state, supports manual payment confirmation, cancellation of unpaid holds, payment checks, payment-review resolution after checking/refunding, and customer-email retry.
- **Setup page:** `/setup` is available only from the computer running the app. It can save local `.env` settings and send test messages.
- **Persistent database:** SQLite is used locally. Set `DATABASE_URL` to PostgreSQL for a hosted deployment so bookings survive web-service restarts.

## Project structure

| Path | Purpose |
|---|---|
| `app/main.py` | FastAPI endpoints, booking flow, owner tools and Razorpay webhook |
| `app/extract.py` | Rule-based parsing of dates, times, passenger counts and locations |
| `app/llm.py` | Optional OpenAI-compatible AI helper; never controls prices or availability |
| `app/engine.py` | Pricing, policy decisions and vehicle availability |
| `app/bookings.py` | SQLite/PostgreSQL storage, vehicle holds, duplicate protection and payment state |
| `app/payments.py` | Razorpay Payment Links, lookup and cancellation |
| `app/notify.py` | Brevo/SMTP email and optional WhatsApp delivery |
| `app/replies.py` | Customer quote and confirmation messages |
| `app/static/` | Customer, owner and setup pages |
| `data/in_chennai/`, `data/in_bangalore/` | City-specific fleet, pricing and bookings data |
| `data/regions/` | City and service-area configuration |
| `tests/` | Automated tests |

## Run locally

Use Python 3.10 or newer (Python 3.12 is used in the Docker image).

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

Copy `.env.example` to `.env`, then run:

```bash
uvicorn app.main:app --reload
```

Open:

- Customer page: `http://127.0.0.1:8000/`
- Owner dashboard: `http://127.0.0.1:8000/owner`
- Local setup: `http://127.0.0.1:8000/setup`
- API health: `http://127.0.0.1:8000/api/health`
- API docs: `http://127.0.0.1:8000/docs`

Set a long random `ADMIN_KEY` in `.env` before using the Owner dashboard. Without it, owner tools remain disabled.

## Email setup

1. Create a Brevo account and verify the sender email address.
2. Create an API key in Brevo.
3. Set `BREVO_API_KEY`, `BREVO_SENDER_EMAIL` and `OWNER_EMAIL` in `.env` or the hosting provider's environment settings.
4. Send a test email from `/setup` locally.
5. Create a test booking and verify the customer email and owner copy.

Brevo's free plan and account approval conditions can change. If Brevo is not configured, the app still creates the booking and displays a WhatsApp/manual-contact fallback. Failed customer emails can be retried by the owner.

## Razorpay setup

1. Create a Razorpay account and use **Test Mode** first.
2. Generate test API keys and set `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`.
3. Optional but recommended: create a Razorpay webhook with URL `https://YOUR-APP-URL/api/razorpay-webhook`, subscribe to `payment_link.paid`, and set the same webhook signing secret as `RAZORPAY_WEBHOOK_SECRET`.
4. Make a test booking and complete a test payment. Check that the owner dashboard changes the booking to `confirmed` and the customer receives one confirmation email.

The application also polls unpaid Razorpay links periodically while the server is running. On a sleeping/free web service, webhook delivery and polling can be delayed until the service wakes. Use Test Mode before considering live payments; live transactions are subject to Razorpay's fees and account requirements.

### Manual UPI

If Razorpay is not configured, the quote can instruct the customer to request UPI details. The owner must verify the actual credit in the bank/UPI account before using **Mark advance paid** or **Mark full paid** in the Owner dashboard. Never mark a payment based only on a screenshot or customer message.

## Database and deployment

### Important: use PostgreSQL for hosted bookings

Render Free web services use an ephemeral filesystem. A SQLite file inside the service can be lost after a restart/redeploy. The app supports PostgreSQL through `DATABASE_URL`.

1. Create a PostgreSQL database with a provider of your choice (a free tier may be available; check its current storage, inactivity and connection limits).
2. Copy its connection URL. For hosted databases it commonly includes `sslmode=require`.
3. Add `DATABASE_URL` to the Render service environment variables.
4. Add the other required variables: `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`, `OWNER_EMAIL`, and a strong `ADMIN_KEY`. Add Razorpay keys and webhook secret if using online payments. Add `LLM_API_KEY` only if using the optional AI helper.
5. Deploy and check `/api/health`. It should report `database: postgresql`.

If `DATABASE_URL` is left blank, the app falls back to local SQLite. That is suitable for local development, but it is **not durable storage on Render Free**. The app does not automatically copy existing SQLite bookings into a new PostgreSQL database; export/migrate any records you need before switching databases.

### Render deployment

1. Push this project folder to GitHub.
2. In Render, create a **New → Blueprint** and select the repository. Render reads `render.yaml`.
3. Add the PostgreSQL connection string and email settings in the service Environment tab. Add Razorpay and AI settings only if needed.
4. Deploy and open the Render URL. The first request after an idle period may take longer on the free web-service plan.
5. Open `/owner` and enter the generated `ADMIN_KEY` from the Render Environment tab.

The `/setup` page is intentionally local-only. On a hosted deployment, manage secrets in the hosting provider's Environment settings instead.

## Tests

Run the automated test suite from the project root:

```bash
python -m pytest -q
```

The 44 tests cover the original practice dataset, Chennai/Bangalore pricing, request extraction and ambiguity handling, availability, duplicate booking submissions, legacy database migration, owner access, payment validation, expired holds, Razorpay webhook signatures/idempotency and email retry. The original 20-request practice score remains 100% for action and price accuracy with no capacity violations or double bookings.

## Security notes

- Never commit `.env`, API keys, database URLs, `output/bookings.db` or real customer exports to GitHub. The supplied local database is retained in the project ZIP for continuity, but `.gitignore` and `.dockerignore` exclude it from source control/container deployment.
- Use a unique, long `ADMIN_KEY` and keep it private.
- Start with Razorpay Test Mode.
- Verify UPI payments in the actual bank/UPI account before confirming manually.
- Use a persistent PostgreSQL database before accepting real bookings on an ephemeral host.
