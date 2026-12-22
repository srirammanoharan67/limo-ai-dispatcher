# Final review changes

## Booking and availability
- Added duplicate-submission protection using a customer/trip fingerprint.
- Reuses the original quote and payment links on a repeated submission; it does not create a second booking or resend the first quote.
- Added a migration that backfills fingerprints for existing SQLite/PostgreSQL booking rows.
- Keeps the 30-minute vehicle buffer and checks availability again when the booking is inserted.
- Expires unpaid holds after the configured hold period and prevents an expired hold from being manually confirmed.
- Added an Owner dashboard action to cancel an unpaid hold and release the vehicle.

## Payment handling
- Added payment-link expiry to match the booking hold.
- Validates Razorpay webhook signatures, link IDs and exact expected amounts.
- Makes repeated payment notifications idempotent so confirmation messages are not sent twice.
- Flags a second or late payment for owner review instead of silently treating it as an ordinary duplicate.
- Added an owner review-resolution action. The owner must verify/refund the extra or late payment before clearing the review.
- Keeps manual UPI confirmation, with an owner verification step.

## Email and AI assistant
- Added saved customer email content and delivery status to each booking.
- Added an Owner dashboard action to retry a failed/skipped customer email.
- Added Brevo API configuration to `.env.example`, `/setup` and `render.yaml`; SMTP remains available as a fallback.
- Added AI settings to the local Setup page and reloads the AI helper after saving settings.
- AI extraction now checks for explicit supporting cues and valid ranges rather than inventing missing details.
- The assistant asks customers to clarify conflicting dates, times, durations and pickup locations.
- AI wording changes cannot alter prices, times, references or key policy wording; pricing and availability remain deterministic Python logic.

## Deployment and maintenance
- Added PostgreSQL support through `DATABASE_URL`; local development continues to use SQLite.
- Added a real database connection check to `/api/health`.
- Updated Render environment variables and setup instructions.
- Updated `.gitignore` and `.dockerignore` to exclude generated output, local secrets, caches and test-only files from deployment.
- Removed generated decision output and Python/test cache files from the final package. The supplied local `output/bookings.db` is retained as a local data backup.

## Verification
- `python -m pytest -q`: 44 tests passed.
- Original 20-request practice check: 100% action accuracy, 100% quote-price accuracy, zero capacity violations and zero double bookings.
- Python compilation and JavaScript syntax checks passed.
