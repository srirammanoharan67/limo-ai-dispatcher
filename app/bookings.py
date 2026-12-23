"""Persistent booking storage, vehicle holds, duplicate protection and payment state.

SQLite is used for local development. Set DATABASE_URL to a PostgreSQL URL in
production so bookings survive restarts on ephemeral web hosting.
"""
import json
import hashlib
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .regions import BASE

BUFFER = timedelta(minutes=30)
_lock = threading.Lock()


class _Connection:
    """Small DB-API adapter so the booking code uses the same SQL on SQLite/Postgres."""
    def __init__(self, raw, postgres=False):
        self.raw, self.postgres = raw, postgres

    def execute(self, sql, params=()):
        if self.postgres:
            sql = sql.replace("?", "%s")
        return self.raw.execute(sql, params)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


@contextmanager
def _db():
    url = (os.getenv("DATABASE_URL") or "").strip()
    postgres = url.startswith(("postgres://", "postgresql://"))

    if postgres:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL is configured but psycopg is missing. Install requirements.txt."
            ) from exc

        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]

        raw = psycopg.connect(
            url,
            row_factory=dict_row,
            connect_timeout=10,
        )
    else:
        path = Path(
            os.getenv("BOOKINGS_DB") or BASE / "output" / "bookings.db"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = sqlite3.connect(path, timeout=30)
        raw.row_factory = sqlite3.Row

    c = _Connection(raw, postgres)

    try:
        c.execute("""CREATE TABLE IF NOT EXISTS bookings(
            booking_id TEXT PRIMARY KEY, region TEXT, status TEXT, created_at TEXT,
            vehicle_id TEXT, vehicle_class TEXT, start_at TEXT, end_at TEXT,
            customer_name TEXT, email TEXT, phone TEXT, pickup TEXT, drop_loc TEXT,
            passengers INTEGER, total REAL, deposit REAL, pay_link TEXT,
            trip_date TEXT, trip_time TEXT
        )""")

        c.execute("""CREATE TABLE IF NOT EXISTS manual_reviews(
            review_id TEXT PRIMARY KEY,
            region TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            customer_name TEXT,
            email TEXT,
            phone TEXT,
            reason TEXT,
            request_fingerprint TEXT,
            request_json TEXT NOT NULL,
            decision_json TEXT NOT NULL,
            rejection_email_status TEXT NOT NULL DEFAULT 'not_sent',
            rejection_email_detail TEXT,
            rejection_email_sent_at TEXT
        )""")

        if postgres:
            additions = [
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS pay_link_full TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS link_id_adv TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS link_id_full TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS paid_kind TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS paid_amount REAL",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS request_fingerprint TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS email_subject TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS email_body TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS email_status TEXT DEFAULT 'not_sent'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS extra_paid_amount REAL",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS extra_payment_link_id TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_review_notified INTEGER DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_review_from_status TEXT",
                "ALTER TABLE manual_reviews ADD COLUMN IF NOT EXISTS rejection_email_status TEXT NOT NULL DEFAULT 'not_sent'",
                "ALTER TABLE manual_reviews ADD COLUMN IF NOT EXISTS rejection_email_detail TEXT",
                "ALTER TABLE manual_reviews ADD COLUMN IF NOT EXISTS rejection_email_sent_at TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancellation_email_status TEXT DEFAULT 'not_attempted'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancellation_email_detail TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancellation_email_sent_at TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancel_link_adv_status TEXT DEFAULT 'not_attempted'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancel_link_adv_detail TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancel_link_adv_at TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancel_link_full_status TEXT DEFAULT 'not_attempted'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancel_link_full_detail TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS cancel_link_full_at TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS pay_link_balance TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS link_id_balance TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS advance_paid_amount REAL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS balance_paid_amount REAL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS balance_due REAL DEFAULT 0",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_status TEXT DEFAULT 'advance_pending'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS balance_link_state TEXT DEFAULT 'not_created'",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS balance_email_subject TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS balance_email_body TEXT",
                "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS balance_email_status TEXT DEFAULT 'not_sent'",
            ]

            for sql in additions:
                c.execute(sql)

            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_bookings_region_status "
                "ON bookings(region, status)"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_bookings_fingerprint "
                "ON bookings(request_fingerprint)"
            )

        else:
            have = {
                r[1]
                for r in c.execute("PRAGMA table_info(bookings)").fetchall()
            }

            additions = [
                ("pay_link_full", "TEXT"),
                ("link_id_adv", "TEXT"),
                ("link_id_full", "TEXT"),
                ("paid_kind", "TEXT"),
                ("paid_amount", "REAL"),
                ("request_fingerprint", "TEXT"),
                ("email_subject", "TEXT"),
                ("email_body", "TEXT"),
                ("email_status", "TEXT DEFAULT 'not_sent'"),
                ("extra_paid_amount", "REAL"),
                ("extra_payment_link_id", "TEXT"),
                ("payment_review_notified", "INTEGER DEFAULT 0"),
                ("payment_review_from_status", "TEXT"),
                ("cancellation_email_status", "TEXT DEFAULT 'not_attempted'"),
                ("cancellation_email_detail", "TEXT"),
                ("cancellation_email_sent_at", "TEXT"),
                ("cancel_link_adv_status", "TEXT DEFAULT 'not_attempted'"),
                ("cancel_link_adv_detail", "TEXT"),
                ("cancel_link_adv_at", "TEXT"),
                ("cancel_link_full_status", "TEXT DEFAULT 'not_attempted'"),
                ("cancel_link_full_detail", "TEXT"),
                ("cancel_link_full_at", "TEXT"),
                ("pay_link_balance", "TEXT"),
                ("link_id_balance", "TEXT"),
                ("advance_paid_amount", "REAL DEFAULT 0"),
                ("balance_paid_amount", "REAL DEFAULT 0"),
                ("balance_due", "REAL DEFAULT 0"),
                ("payment_status", "TEXT DEFAULT 'advance_pending'"),
                ("balance_link_state", "TEXT DEFAULT 'not_created'"),
                ("balance_email_subject", "TEXT"),
                ("balance_email_body", "TEXT"),
                ("balance_email_status", "TEXT DEFAULT 'not_sent'"),
                        ]

            for col, typ in additions:
                if col not in have:
                    c.execute(
                        f"ALTER TABLE bookings ADD COLUMN {col} {typ}"
                    )

            review_columns = {
                r[1]
                for r in c.execute(
                    "PRAGMA table_info(manual_reviews)"
                ).fetchall()
            }

            review_additions = [
                ("rejection_email_status", "TEXT NOT NULL DEFAULT 'not_sent'"),
                ("rejection_email_detail", "TEXT"),
                ("rejection_email_sent_at", "TEXT"),
            ]

            for col, typ in review_additions:
                if col not in review_columns:
                    c.execute(
                        f"ALTER TABLE manual_reviews ADD COLUMN {col} {typ}"
                    )

            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_bookings_region_status "
                "ON bookings(region, status)"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_bookings_fingerprint "
                "ON bookings(request_fingerprint)"
            )

        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_manual_reviews_region_status "
            "ON manual_reviews(region, status)"
        )
        # Safely classify bookings confirmed by older app versions.
        # Old confirmed bookings must not receive a newly calculated balance.
        c.execute(
            """
            UPDATE bookings
            SET
                payment_status = CASE
                    WHEN LOWER(TRIM(COALESCE(paid_kind, ''))) = 'full'
                    THEN 'paid'
                    ELSE 'legacy_confirmed'
                END,
                advance_paid_amount = CASE
                    WHEN LOWER(TRIM(COALESCE(paid_kind, ''))) = 'advance'
                    THEN COALESCE(paid_amount, 0)
                    ELSE 0
                END,
                balance_paid_amount = CASE
                    WHEN LOWER(TRIM(COALESCE(paid_kind, ''))) = 'full'
                    THEN COALESCE(paid_amount, 0)
                    ELSE 0
                END,
                balance_due = 0
            WHERE status = 'confirmed'
              AND payment_status = 'advance_pending'
            """
        )
        # Backfill idempotency fingerprints for records created by earlier app versions.
        legacy = c.execute(
            "SELECT booking_id,region,email,phone,trip_date,start_at,end_at,"
            "pickup,drop_loc,passengers FROM bookings "
            "WHERE request_fingerprint IS NULL OR request_fingerprint=''"
        ).fetchall()

        for old in legacy:
            fp = _fingerprint_fields(
                old["region"],
                old["email"],
                old["phone"],
                old["trip_date"],
                old["start_at"],
                old["end_at"],
                old["pickup"],
                old["drop_loc"],
                old["passengers"],
            )

            c.execute(
                "UPDATE bookings SET request_fingerprint=? WHERE booking_id=?",
                (fp, old["booking_id"]),
            )

        c.commit()
        yield c
        c.commit()

    except Exception:
        c.rollback()
        raise

    finally:
        c.close()


def ping():
    with _db() as c:
        c.execute("SELECT 1").fetchone()

    return True


def _fingerprint_fields(
    region,
    email,
    phone,
    trip_date,
    start_at,
    end_at,
    pickup,
    drop_loc,
    passengers,
):
    email = (email or "").strip().lower()
    phone = "".join(
        ch for ch in (phone or "")
        if ch.isdigit()
    )
    identity = email or phone

    # Without customer identity, do not treat requests as duplicates.
    if not identity:
        return None

    values = [
        region,
        identity,
        trip_date,
        start_at,
        end_at,
        (pickup or "").strip().lower(),
        (drop_loc or "").strip().lower(),
        str(passengers),
    ]

    return hashlib.sha256(
        "|".join(map(str, values)).encode("utf-8")
    ).hexdigest()


def _fingerprint(region, req, dec):
    form = req.get("form") or {}

    return _fingerprint_fields(
        region,
        req.get("from_email") or form.get("email"),
        req.get("from_phone") or form.get("phone"),
        dec.get("date"),
        dec.get("window_start"),
        dec.get("window_end"),
        dec.get("pickup"),
        dec.get("drop"),
        dec.get("passengers"),
    )


def hold_hours(default=24):
    try:
        return max(
            1,
            min(168, int(os.getenv("BOOKING_HOLD_HOURS", str(default)))),
        )
    except (TypeError, ValueError):
        return default


def expire_stale(hold_hours_value=24):
    cutoff = (
        datetime.now()
        - timedelta(hours=hold_hours(hold_hours_value))
    ).isoformat(timespec="seconds")

    with _db() as c:
        result = c.execute(
            "UPDATE bookings SET status='expired' "
            "WHERE status='awaiting_payment' AND created_at<=?",
            (cutoff,),
        )

    return result.rowcount


def _holds(c, region, hold_hours):
    cutoff = (
        datetime.now() - timedelta(hours=hold_hours)
    ).isoformat(timespec="seconds")

    return c.execute(
        "SELECT * FROM bookings WHERE region=? AND (status='confirmed' OR "
        "(status='payment_review' AND payment_review_from_status='confirmed') OR "
        "(status='awaiting_payment' AND created_at>?))",
        (region, cutoff),
    ).fetchall()


def live_busy(region: str, hold_hours: int = 24) -> dict:
    out = {}

    with _lock, _db() as c:
        for r in _holds(c, region, hold_hours):
            out.setdefault(r["vehicle_id"], []).append(
                (
                    datetime.fromisoformat(r["start_at"]),
                    datetime.fromisoformat(r["end_at"]),
                )
            )

    return out


def create(region: str, dec: dict, req: dict, hold_hours_value: int = 24):
    """Return (booking_id, is_new); return (None, False) if vehicle was taken.

    An active request with the same customer and trip details reuses its existing
    booking rather than creating a second reservation/payment link/email.
    """
    form = req.get("form") or {}

    start = datetime.fromisoformat(dec["window_start"])
    end = datetime.fromisoformat(dec["window_end"])

    hold_hours_value = hold_hours(hold_hours_value)
    fingerprint = _fingerprint(region, req, dec)

    with _lock, _db() as c:
        if c.postgres:
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtext(?))",
                (region,),
            )
        else:
            c.execute("BEGIN IMMEDIATE")

        cutoff = (
            datetime.now() - timedelta(hours=hold_hours_value)
        ).isoformat(timespec="seconds")

        c.execute(
            "UPDATE bookings SET status='expired' "
            "WHERE region=? AND status='awaiting_payment' AND created_at<=?",
            (region, cutoff),
        )

        existing = c.execute(
            "SELECT booking_id FROM bookings WHERE request_fingerprint=? AND "
            "(status='confirmed' OR "
            "(status='payment_review' AND payment_review_from_status='confirmed') "
            "OR (status='awaiting_payment' AND created_at>?)) "
            "ORDER BY created_at DESC LIMIT 1",
            (fingerprint, cutoff),
        ).fetchone()

        if existing:
            return existing["booking_id"], False

        for r in _holds(c, region, hold_hours_value):
            if (
                r["vehicle_id"] == dec["vehicle_id"]
                and start < datetime.fromisoformat(r["end_at"]) + BUFFER
                and end > datetime.fromisoformat(r["start_at"]) - BUFFER
            ):
                return None, False

        bid = (
            f"{region.split('_')[0].upper()}-"
            f"{secrets.token_hex(4).upper()}"
        )

        c.execute(
            "INSERT INTO bookings("
            "booking_id,region,status,created_at,vehicle_id,vehicle_class,"
            "start_at,end_at,customer_name,email,phone,pickup,drop_loc,"
            "passengers,total,deposit,pay_link,trip_date,trip_time,"
            "request_fingerprint,email_status"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                bid,
                region,
                "awaiting_payment",
                datetime.now().isoformat(timespec="seconds"),
                dec["vehicle_id"],
                dec["vehicle_class"],
                dec["window_start"],
                dec["window_end"],
                req.get("from_name", ""),
                req.get("from_email") or form.get("email", ""),
                req.get("from_phone") or form.get("phone", ""),
                dec.get("pickup") or "",
                dec.get("drop") or "",
                dec["passengers"],
                dec["total"],
                dec["deposit"],
                "",
                dec["date"],
                dec["pickup_time"],
                fingerprint,
                "not_sent",
            ),
        )

    return bid, True


def get(bid: str):
    with _db() as c:
        row = c.execute(
            "SELECT * FROM bookings WHERE booking_id=?",
            (bid,),
        ).fetchone()

    return dict(row) if row else None


def set_links(bid: str, adv: dict, full: dict = None):
    full = full or {}

    with _db() as c:
        c.execute(
            "UPDATE bookings SET pay_link=?, link_id_adv=?, "
            "pay_link_full=?, link_id_full=? WHERE booking_id=?",
            (
                adv.get("url", ""),
                adv.get("id", ""),
                full.get("url", ""),
                full.get("id", ""),
                bid,
            ),
        )
def claim_balance_link(bid: str) -> bool:
    """Allow only one process to create the balance payment link."""
    with _db() as c:
        result = c.execute(
            """
            UPDATE bookings
            SET balance_link_state='creating'
            WHERE booking_id=?
              AND status='confirmed'
              AND payment_status='balance_pending'
              AND COALESCE(balance_link_state, 'not_created') IN
                  ('not_created', 'failed')
              AND COALESCE(link_id_balance, '')=''
            """,
            (bid,),
        )

    return result.rowcount == 1


def set_balance_link(bid: str, link: dict) -> bool:
    """Save the balance link after successful creation."""
    if not link or not link.get("url") or not link.get("id"):
        return False

    with _db() as c:
        result = c.execute(
            """
            UPDATE bookings
            SET pay_link_balance=?,
                link_id_balance=?,
                balance_link_state='created'
            WHERE booking_id=?
              AND status='confirmed'
              AND payment_status='balance_pending'
              AND balance_link_state='creating'
              AND COALESCE(link_id_balance, '')=''
            """,
            (link["url"], link["id"], bid),
        )

    return result.rowcount == 1


def release_balance_link_claim(bid: str):
    """Allow a retry if Razorpay link creation failed."""
    with _db() as c:
        c.execute(
            """
            UPDATE bookings
            SET balance_link_state='failed'
            WHERE booking_id=?
              AND balance_link_state='creating'
              AND COALESCE(link_id_balance, '')=''
            """,
            (bid,),
        )


def set_balance_email_content(bid: str, subject: str, body: str):
    """Save the separate balance-payment email without overwriting the quote email."""
    with _db() as c:
        c.execute(
            """
            UPDATE bookings
            SET balance_email_subject=?,
                balance_email_body=?
            WHERE booking_id=?
            """,
            (subject, body, bid),
        )


def set_balance_email_status(bid: str, status: str):
    if status not in ("sent", "failed", "skipped", "not_sent"):
        status = "failed"

    with _db() as c:
        c.execute(
            "UPDATE bookings SET balance_email_status=? WHERE booking_id=?",
            (status, bid),
        )

def claim_payment_review_alert(bid: str) -> bool:
    """Atomically ensure the owner is alerted only once for a second payment event."""
    with _db() as c:
        result = c.execute(
            "UPDATE bookings SET payment_review_notified=1 "
            "WHERE booking_id=? AND status='payment_review' "
            "AND COALESCE(payment_review_notified,0)=0",
            (bid,),
        )

    return result.rowcount == 1


def set_email_content(bid: str, subject: str, body: str):
    with _db() as c:
        c.execute(
            "UPDATE bookings SET email_subject=?, email_body=? "
            "WHERE booking_id=?",
            (subject, body, bid),
        )


def set_email_status(bid: str, status: str):
    if status not in ("sent", "failed", "skipped", "not_sent"):
        status = "failed"

    with _db() as c:
        c.execute(
            "UPDATE bookings SET email_status=? WHERE booking_id=?",
            (status, bid),
        )


def mark_paid(
    bid: str,
    kind: str,
    amount: float | None = None,
    expected_link_id: str | None = None,
):
    """Record advance, balance, or legacy full payment safely."""
    if kind not in ("advance", "balance", "full"):
        raise ValueError("kind must be 'advance', 'balance', or 'full'")

    with _lock, _db() as c:
        if not c.postgres:
            c.execute("BEGIN IMMEDIATE")

        row = c.execute(
            "SELECT * FROM bookings WHERE booking_id=?"
            + (" FOR UPDATE" if c.postgres else ""),
            (bid,),
        ).fetchone()

        if not row:
            return None, None, False

        booking = dict(row)

        if kind == "advance":
            expected_id = booking.get("link_id_adv")
            expected_amount = float(booking.get("deposit") or 0)

        elif kind == "balance":
            expected_id = booking.get("link_id_balance")
            expected_amount = float(booking.get("balance_due") or 0)

        else:
            expected_id = booking.get("link_id_full")
            expected_amount = float(booking.get("total") or 0)

        if expected_link_id and expected_id != expected_link_id:
            return None, None, False

        paid_amount = (
            expected_amount if amount is None else float(amount)
        )

        if (
            paid_amount <= 0
            or expected_amount <= 0
            or round(paid_amount * 100) != round(expected_amount * 100)
        ):
            return None, None, False

        # An identical advance notification is harmless.
        if (
            kind == "advance"
            and booking.get("advance_paid_amount", 0)
            and expected_link_id
            and expected_link_id == booking.get("link_id_adv")
        ):
            return booking, None, False

        # An identical balance notification is harmless.
        if (
            kind == "balance"
            and booking.get("payment_status") == "paid"
            and expected_link_id
            and expected_link_id == booking.get("link_id_balance")
        ):
            return booking, None, False

        # A second, unexpected payment must be reviewed.
        if booking["status"] == "payment_review":
            if (
                expected_link_id
                and expected_link_id == booking.get("extra_payment_link_id")
            ):
                return booking, None, False

            if amount is not None and expected_link_id:
                c.execute(
                    """
                    UPDATE bookings
                    SET extra_paid_amount=?,
                        extra_payment_link_id=?,
                        payment_review_notified=0
                    WHERE booking_id=?
                    """,
                    (paid_amount, expected_link_id, bid),
                )

                latest = c.execute(
                    "SELECT * FROM bookings WHERE booking_id=?",
                    (bid,),
                ).fetchone()

                return dict(latest), None, False

            return booking, None, False

        # Advance and legacy full payment are accepted only before
        # the booking has been confirmed.
        if kind in ("advance", "full"):
            if booking["status"] == "awaiting_payment":
                cutoff = (
                    datetime.now() - timedelta(hours=hold_hours())
                ).isoformat(timespec="seconds")

                if booking["created_at"] <= cutoff:
                    if amount is not None and expected_link_id:
                        c.execute(
                            """
                            UPDATE bookings
                            SET status='payment_review',
                                paid_kind=?,
                                paid_amount=?,
                                extra_paid_amount=?,
                                extra_payment_link_id=?,
                                payment_review_notified=0,
                                payment_review_from_status='expired'
                            WHERE booking_id=?
                            """,
                            (
                                kind,
                                paid_amount,
                                paid_amount,
                                expected_link_id,
                                bid,
                            ),
                        )
                    else:
                        c.execute(
                            "UPDATE bookings SET status='expired' "
                            "WHERE booking_id=?",
                            (bid,),
                        )

                    latest = c.execute(
                        "SELECT * FROM bookings WHERE booking_id=?",
                        (bid,),
                    ).fetchone()

                    return dict(latest), None, False

                if kind == "advance":
                    balance = max(
                        0,
                        round(float(booking["total"]) - paid_amount, 2),
                    )

                    payment_status = (
                        "paid" if balance <= 0 else "balance_pending"
                    )

                    c.execute(
                        """
                        UPDATE bookings
                        SET status='confirmed',
                            paid_kind='advance',
                            paid_amount=?,
                            advance_paid_amount=?,
                            balance_paid_amount=0,
                            balance_due=?,
                            payment_status=?
                        WHERE booking_id=?
                          AND status='awaiting_payment'
                        """,
                        (
                            paid_amount,
                            paid_amount,
                            balance,
                            payment_status,
                            bid,
                        ),
                    )

                    sibling = booking.get("link_id_full")

                else:
                    # Legacy full-payment link.
                    c.execute(
                        """
                        UPDATE bookings
                        SET status='confirmed',
                            paid_kind='full',
                            paid_amount=?,
                            advance_paid_amount=0,
                            balance_paid_amount=?,
                            balance_due=0,
                            payment_status='paid'
                        WHERE booking_id=?
                          AND status='awaiting_payment'
                        """,
                        (paid_amount, paid_amount, bid),
                    )

                    sibling = booking.get("link_id_adv")

                latest = c.execute(
                    "SELECT * FROM bookings WHERE booking_id=?",
                    (bid,),
                ).fetchone()

                updated = dict(latest) if latest else None

                return updated, sibling, bool(updated)

            # An advance or full payment arriving after confirmation
            # is an unexpected separate payment.
            if amount is not None and expected_link_id:
                c.execute(
                    """
                    UPDATE bookings
                    SET status='payment_review',
                        extra_paid_amount=?,
                        extra_payment_link_id=?,
                        payment_review_notified=0,
                        payment_review_from_status='confirmed'
                    WHERE booking_id=?
                      AND status='confirmed'
                    """,
                    (paid_amount, expected_link_id, bid),
                )

                latest = c.execute(
                    "SELECT * FROM bookings WHERE booking_id=?",
                    (bid,),
                ).fetchone()

                return dict(latest), None, False

            return booking, None, False

        # Balance payment is accepted only after the advance has
        # confirmed the booking.
        if kind == "balance":
            if (
                booking["status"] != "confirmed"
                or booking.get("payment_status") != "balance_pending"
            ):
                return booking, None, False

            updated = c.execute(
                """
                UPDATE bookings
                SET paid_kind='balance',
                    paid_amount=COALESCE(advance_paid_amount, 0)+?,
                    balance_paid_amount=?,
                    balance_due=0,
                    payment_status='paid'
                WHERE booking_id=?
                  AND status='confirmed'
                  AND payment_status='balance_pending'
                  AND (?='' OR link_id_balance=?)
                """,
                (
                    paid_amount,
                    paid_amount,
                    bid,
                    expected_link_id or "",
                    expected_link_id or "",
                ),
            )

            if updated.rowcount != 1:
                latest = c.execute(
                    "SELECT * FROM bookings WHERE booking_id=?",
                    (bid,),
                ).fetchone()

                return dict(latest) if latest else booking, None, False

            latest = c.execute(
                "SELECT * FROM bookings WHERE booking_id=?",
                (bid,),
            ).fetchone()

            return dict(latest), None, True

        return booking, None, False


def resolve_payment_review(bid: str):
    """Restore the pre-review booking state after the owner resolves/refunds the extra payment."""
    with _db() as c:
        row = c.execute(
            "SELECT * FROM bookings WHERE booking_id=?",
            (bid,),
        ).fetchone()

        if not row or row["status"] != "payment_review":
            return dict(row) if row else None

        target = row["payment_review_from_status"] or "confirmed"

        if target not in ("confirmed", "expired"):
            target = "confirmed"

        c.execute(
            "UPDATE bookings SET status=? WHERE booking_id=?",
            (target, bid),
        )

        updated = c.execute(
            "SELECT * FROM bookings WHERE booking_id=?",
            (bid,),
        ).fetchone()

    return dict(updated) if updated else None


def set_status(bid: str, status: str):
    allowed = {
        "awaiting_payment",
        "confirmed",
        "cancelled",
        "completed",
        "no_show",
        "expired",
        "payment_review",
    }

    if status not in allowed:
        raise ValueError("Unsupported booking status")

    with _db() as c:
        c.execute(
            "UPDATE bookings SET status=? WHERE booking_id=?",
            (status, bid),
        )

        r = c.execute(
            "SELECT * FROM bookings WHERE booking_id=?",
            (bid,),
        ).fetchone()

    return dict(r) if r else None


def list_all(region=None):
    expire_stale()

    with _db() as c:
        q, a = (
            (
                "SELECT * FROM bookings WHERE region=? ORDER BY created_at DESC",
                (region,),
            )
            if region
            else (
                "SELECT * FROM bookings ORDER BY created_at DESC",
                (),
            )
        )

        return [
            dict(r)
            for r in c.execute(q, a).fetchall()
        ]


def awaiting_with_links():
    """Return unpaid bookings and confirmed bookings awaiting balance payment."""
    hold = hold_hours()

    expire_stale(hold)

    late_cutoff = (
        datetime.now() - timedelta(hours=hold * 2)
    ).isoformat(timespec="seconds")

    with _db() as c:
        rows = c.execute(
            """
            SELECT *
            FROM bookings
            WHERE
                (
                    status='awaiting_payment'
                    OR (status='expired' AND created_at>?)
                    OR (
                        status='confirmed'
                        AND payment_status='balance_pending'
                    )
                )
                AND (
                    COALESCE(link_id_adv, '')!=''
                    OR COALESCE(link_id_full, '')!=''
                    OR COALESCE(link_id_balance, '')!=''
                )
            """,
            (late_cutoff,),
        ).fetchall()

    return [
        dict(r)
        for r in rows
        if (
            r["link_id_adv"]
            or r["link_id_full"]
            or r["link_id_balance"]
        )
    ]


def create_manual_review(region: str, req: dict, dec: dict, reason: str):
    """Save a request for owner review without reserving a vehicle or creating payment links."""
    form = req.get("form") or {}

    email = (
        req.get("from_email") or form.get("email") or ""
    ).strip().lower()

    phone = "".join(
        ch for ch in (
            req.get("from_phone") or form.get("phone") or ""
        )
        if ch.isdigit()
    )

    identity = email or phone
    fingerprint = None

    # Include the actual requested time. The engine has not calculated
    # window_start/window_end yet for a short-notice request.
    if identity:
        fingerprint_data = [
            region,
            identity,
            dec.get("service_type"),
            dec.get("date"),
            dec.get("pickup_time"),
            dec.get("passengers"),
            dec.get("hours"),
            (dec.get("pickup") or "").strip().lower(),
            (dec.get("drop") or "").strip().lower(),
        ]

        fingerprint = hashlib.sha256(
            "|".join(map(str, fingerprint_data)).encode("utf-8")
        ).hexdigest()

    with _lock, _db() as c:
        if c.postgres:
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtext(?))",
                (region,),
            )
        else:
            c.execute("BEGIN IMMEDIATE")

        if fingerprint:
            existing = c.execute(
                "SELECT review_id FROM manual_reviews "
                "WHERE request_fingerprint=? "
                "AND status IN ('pending', 'processing') "
                "ORDER BY created_at DESC LIMIT 1",
                (fingerprint,),
            ).fetchone()

            if existing:
                return existing["review_id"], False

        review_id = f"REV-{secrets.token_hex(4).upper()}"

        c.execute(
            """INSERT INTO manual_reviews(
                review_id, region, status, created_at,
                customer_name, email, phone, reason,
                request_fingerprint, request_json, decision_json
            ) VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                review_id,
                region,
                datetime.now().isoformat(timespec="seconds"),
                req.get("from_name", ""),
                email,
                phone,
                reason,
                fingerprint,
                json.dumps(req, ensure_ascii=False, default=str),
                json.dumps(dec, ensure_ascii=False, default=str),
            ),
        )

    return review_id, True


def claim_manual_review(review_id: str) -> bool:
    """Allow only one owner request to process a pending review."""
    with _db() as c:
        result = c.execute(
            "UPDATE manual_reviews SET status='processing' "
            "WHERE review_id=? AND status='pending'",
            (review_id,),
        )

    return result.rowcount == 1


def release_manual_review(review_id: str) -> bool:
    """Return an unsuccessful approval or rejection attempt to the pending queue."""
    with _db() as c:
        result = c.execute(
            "UPDATE manual_reviews SET status='pending' "
            "WHERE review_id=? AND status='processing'",
            (review_id,),
        )

    return result.rowcount == 1


def get_manual_review(review_id: str):
    with _db() as c:
        row = c.execute(
            "SELECT * FROM manual_reviews WHERE review_id=?",
            (review_id,),
        ).fetchone()

    if not row:
        return None

    result = dict(row)
    result["request"] = json.loads(result.pop("request_json"))
    result["decision"] = json.loads(result.pop("decision_json"))

    return result


def list_manual_reviews(region=None):
    with _db() as c:
        if region:
            rows = c.execute(
                "SELECT * FROM manual_reviews WHERE region=? "
                "ORDER BY created_at DESC",
                (region,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM manual_reviews ORDER BY created_at DESC"
            ).fetchall()

    results = []

    for row in rows:
        item = dict(row)
        item["request"] = json.loads(item.pop("request_json"))
        item["decision"] = json.loads(item.pop("decision_json"))
        results.append(item)

    return results


def set_manual_review_email_status(
    review_id: str,
    status: str,
    detail: str = "",
) -> bool:
    """Save the rejection email delivery result for a manual review."""
    if status not in ("sent", "failed", "skipped"):
        status = "failed"

    sent_at = (
        datetime.now().isoformat(timespec="seconds")
        if status == "sent"
        else None
    )

    with _db() as c:
        result = c.execute(
            """
            UPDATE manual_reviews
            SET rejection_email_status=?,
                rejection_email_detail=?,
                rejection_email_sent_at=?
            WHERE review_id=?
            """,
            (
                status,
                (detail or "")[:500],
                sent_at,
                review_id,
            ),
        )

    return result.rowcount == 1


def resolve_manual_review(
    review_id: str,
    status: str,
    expected_status: str = "processing",
):
    """Resolve a review only when it is in the expected current state."""
    if status not in ("approved", "rejected"):
        raise ValueError("Review status must be approved or rejected.")

    if expected_status not in ("pending", "processing"):
        raise ValueError("Invalid expected review status.")

    with _db() as c:
        updated = c.execute(
            "UPDATE manual_reviews SET status=? "
            "WHERE review_id=? AND status=?",
            (status, review_id, expected_status),
        )

        # Do not report success if another request already resolved it.
        if updated.rowcount != 1:
            return None

        row = c.execute(
            "SELECT * FROM manual_reviews WHERE review_id=?",
            (review_id,),
        ).fetchone()

    if not row:
        return None

    result = dict(row)
    result["request"] = json.loads(result.pop("request_json"))
    result["decision"] = json.loads(result.pop("decision_json"))

    return result


def claim_booking_cancellation(bid: str):
    """Atomically cancel an unpaid booking."""
    with _db() as c:
        result = c.execute(
            """
            UPDATE bookings
            SET status='cancelled'
            WHERE booking_id=? AND status='awaiting_payment'
            """,
            (bid,),
        )

        if result.rowcount != 1:
            return None

        row = c.execute(
            "SELECT * FROM bookings WHERE booking_id=?",
            (bid,),
        ).fetchone()

    return dict(row) if row else None


def set_cancellation_email_status(bid: str, status: str, detail: str = ""):
    """Save cancellation email delivery status."""
    if status not in ("sent", "failed", "skipped"):
        status = "failed"

    sent_at = (
        datetime.now().isoformat(timespec="seconds")
        if status == "sent"
        else None
    )

    with _db() as c:
        result = c.execute(
            """
            UPDATE bookings
            SET cancellation_email_status=?,
                cancellation_email_detail=?,
                cancellation_email_sent_at=?
            WHERE booking_id=? AND status='cancelled'
            """,
            (status, (detail or "")[:500], sent_at, bid),
        )

    return result.rowcount == 1


def set_payment_link_cancellation_status(
    bid: str,
    kind: str,
    status: str,
    detail: str = "",
):
    """Save advance or full Razorpay link cancellation status."""
    if kind not in ("advance", "full"):
        raise ValueError("Invalid payment link kind.")

    allowed = (
        "cancelled", "paid", "expired", "failed",
        "skipped", "not_applicable", "unknown",
    )

    if status not in allowed:
        status = "unknown"

    prefix = "adv" if kind == "advance" else "full"

    with _db() as c:
        result = c.execute(
            f"""
            UPDATE bookings
            SET cancel_link_{prefix}_status=?,
                cancel_link_{prefix}_detail=?,
                cancel_link_{prefix}_at=?
            WHERE booking_id=? AND status='cancelled'
            """,
            (
                status,
                (detail or "")[:500],
                datetime.now().isoformat(timespec="seconds"),
                bid,
            ),
        )

    return result.rowcount == 1
