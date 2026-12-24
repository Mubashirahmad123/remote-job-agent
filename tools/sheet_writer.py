import os
import sys
import time
import random
import threading
from pathlib import Path

# Ensure project root is on sys.path so that 'tools' package is importable
_project_root = Path(__file__).resolve().parents[1]
if str(_project_root) not in sys.path:
    sys.path.insert(0, str(_project_root))

import gspread
from google.oauth2.service_account import Credentials
import traceback
from datetime import datetime
from dotenv import load_dotenv
from remote_job_core.pipeline.deduplicator import add_job_fingerprint, job_fingerprint, normalize_url
from datetime import datetime, timedelta


load_dotenv()

# A direct sheet-writer invocation can run outside the API/CLI entry points.
# Preserve the caller's encoding while preventing status output from turning
# a successful Sheet connection into a UnicodeEncodeError on Windows.
from tools.stdio import harden_stdio

harden_stdio()

SCOPE = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive"
]

# Updated columns to match scraper output
COLUMNS = [
    "job_title", "company", "salary", "tech_stack", "timezone", "apply_url", "summary", "posted_date_iso",
    "source", "match_score", "match_reason", "scraped_at", "status", "job_fingerprint"
]

ALL_JOBS_SHEET = "ALL JOBS"
TOP_MATCHES_SHEET = "TOP MATCHES"
GOOD_MATCHES_SHEET = "GOOD MATCHES"
APPLIED_SHEET = "APPLIED"
STATS_SHEET = "STATS"
LEGACY_SHEET = "LIVE Remote Jobs Tracker"
# PM-2 (AUDIT 2026-10-18): optional review queue for near-miss jobs. The
# score and match reason are already computed; this just writes them
# somewhere a human can triage. Opt-in via MAYBE_MATCHES=true — a new tab
# changes the sheet structure, so it must not appear uninvited.
MAYBE_MATCHES_SHEET = "MAYBE MATCHES"

# PM-1 (AUDIT 2026-10-18): the TOP bar was hard-coded at 85 while the
# scorer's realistic ceiling sat under it — TOP MATCHES got 0 rows and
# looked broken. Both bars are env-configurable and default to the
# documented tiers; GOOD follows MIN_MATCH_SCORE so the curator gate and
# the sheet routing can never silently disagree. Empty values fall back to
# defaults — dotenv exports `VAR=` as an empty string, and .env.example
# documents GOOD_MATCH_THRESHOLD= as the "follow MIN_MATCH_SCORE" marker.
def _env_int(name, default):
    raw = (os.getenv(name) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


TOP_MATCH_THRESHOLD = _env_int("TOP_MATCH_THRESHOLD", 85)
GOOD_MATCH_THRESHOLD = _env_int("GOOD_MATCH_THRESHOLD",
                                _env_int("MIN_MATCH_SCORE", 70))
MAYBE_MATCH_THRESHOLD = _env_int("MAYBE_MATCH_THRESHOLD", 45)
MAYBE_MATCHES_ENABLED = ((os.getenv("MAYBE_MATCHES") or "").strip().lower()
                         in ("1", "true", "yes", "on"))

APPLIED_COLUMNS = COLUMNS + ["applied_at", "notes"]
STATS_COLUMNS = ["run_at", "total_processed", "new_jobs_added", "duplicates_skipped", "top_matches", "good_matches"]



DATE_PARSE_FORMATS = [
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%b %d, %Y",
    "%B %d, %Y",
]

def _parse_date_cell(value):
    """Try multiple date formats; return a datetime or None."""
    if not value or not value.strip():
        return None
    s = value.strip()
    for fmt in DATE_PARSE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        from dateutil import parser
        return parser.parse(s)
    except Exception:
        return None


def remove_old_jobs_from_sheet(worksheet, days=30):
    """
    Remove jobs older than X days based on posted_date_iso.
    Keeps header row intact. Rows with unparseable/missing dates are kept.
    """

    data = worksheet.get_all_values()

    if len(data) <= 1:
        return

    header = data[0]

    try:
        date_idx = header.index("posted_date_iso")
    except ValueError:
        print("posted_date_iso column not found")
        return

    cutoff = datetime.now() - timedelta(days=days)

    kept = [header]
    removed = 0

    for row in data[1:]:
        try:
            if len(row) <= date_idx:
                kept.append(row)
                continue

            date_str = row[date_idx].strip() if row[date_idx] else ""
            if not date_str:
                kept.append(row)
                continue

            posted_date = _parse_date_cell(date_str)

            if posted_date is None:
                kept.append(row)
                continue

            if posted_date >= cutoff:
                kept.append(row)
            else:
                removed += 1

        except Exception:
            kept.append(row)
            continue

    if removed > 0:
        # Bug 5: a cleanup rewrite is two write calls per worksheet — with
        # 4+ worksheets per run this alone can end a fresh quota window, so
        # the calls belong inside the throttled seam like every other write.
        _sheets_backoff(worksheet.clear)
        _sheets_backoff(worksheet.append_rows, kept)
        print(f"[CLEANUP] Removed {removed} jobs older than {days} days")

def test_environment():
    """Test if environment variables are properly set"""
    print("🔍 Testing environment setup...")
    
    service_account = os.getenv("GOOGLE_SERVICE_ACCOUNT")
    sheets_id = os.getenv("GOOGLE_SHEETS_ID")
    
    print(f"Google Service Account: {service_account}")
    print(f"Google Sheets ID: {sheets_id}")
    
    if not service_account:
        print("❌ GOOGLE_SERVICE_ACCOUNT environment variable not set!")
        return False
    
    if not sheets_id:
        print("❌ GOOGLE_SHEETS_ID environment variable not set!")
        return False
    
    if not os.path.exists(service_account):
        print(f"❌ Service account file not found: {service_account}")
        return False
    
    print("✅ Environment variables are properly set!")
    return True

_SHEET_CLIENT_CACHE: dict = {}


def get_sheet():
    """Get the Google Sheet connection (cached per spreadsheet key).

    §6 (AUDIT 2026-10-18): every call re-created the authorized client —
    repeated token refreshes, added latency, and a "Connected to
    spreadsheet" line per call. gspread's authorized session refreshes its
    own access tokens, so one client per key for the process lifetime is
    safe. A connect failure is never cached, so the next call retries.
    """
    key = (os.getenv("GOOGLE_SHEETS_ID") or "").strip()
    cached = _SHEET_CLIENT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        creds = Credentials.from_service_account_file(
            os.getenv("GOOGLE_SERVICE_ACCOUNT"), scopes=SCOPE
        )
        client = gspread.authorize(creds)
        sheet = client.open_by_key(key)
        print(f"✅ Connected to spreadsheet: {sheet.title}")
        _SHEET_CLIENT_CACHE[key] = sheet
        return sheet
    except Exception as e:
        print(f"❌ Failed to connect to Google Sheet: {e}")
        raise

# Bug 5 (AUDIT 2026-10-18): one run issues far more than 60 write requests
# (batched appends, tier copies, stats, cleanup rewrites, formatting) —
# exactly the 60 write-requests/min/user quota whose 429 this run hit, and
# there was no backoff anywhere.
SHEETS_MAX_RETRIES = 3

# Bug 5 follow-up (2026-11-05): the observed 429 body named the PER-MINUTE
# window ("Write requests per minute per user"). Exponential 1/2/4s backoff
# cannot recover from a window that is exhausted whole — but the window is
# only 60s long. When retries give up on a throttled call, remember that the
# write quota is burned until the next wall-clock minute + margin: other
# callers fast-fail instead of retry-spamming an already-rejecting API, and
# the formatting phase (the one consumer this is worth waiting for) defers
# to the reset exactly once per run.
QUOTA_GATE_SECONDS = 61
_quota_gate_lock = threading.Lock()
_quota_gate_until = 0.0


def _note_quota_burn():
    """Record that this run exhausted the per-minute write quota."""
    global _quota_gate_until
    with _quota_gate_lock:
        _quota_gate_until = max(_quota_gate_until, time.time() + QUOTA_GATE_SECONDS)


def _quota_time_left() -> float:
    """Seconds until the gate expires, 0.0 when the quota is usable."""
    with _quota_gate_lock:
        return max(0.0, _quota_gate_until - time.time())


def _clear_quota_gate():
    """Reopen writes after a successful wait out of the quota window."""
    global _quota_gate_until
    with _quota_gate_lock:
        _quota_gate_until = 0.0


def _sheets_backoff(fn, *args, **kwargs):
    """Call a gspread method with exponential backoff on 429/5xx (Bug 5).

    Retries three times with 1/2/4s + jitter; anything non-throttled is
    re-raised immediately, and a final throttled failure re-raises too
    (after arming the quota gate). While the gate is active every call
    fast-fails without touching the API: the window is known-burned and
    per-caller retries would only stack 7s of sleeps onto the same 429.
    """
    for attempt in range(SHEETS_MAX_RETRIES):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            status = getattr(e, "status", None) or getattr(e, "code", None)
            throttled = (
                status == 429
                or (isinstance(status, int) and 500 <= status < 600)
                or "429" in str(e)
                or "Quota exceeded" in str(e)
            )
            if not throttled:
                raise
            if _quota_time_left() > 0:
                raise  # window already known-burned; retries are futile
            if attempt == SHEETS_MAX_RETRIES - 1:
                _note_quota_burn()
                raise
            delay = (2 ** attempt) + random.uniform(0, 0.5)
            print(f"   ⚠️ Sheets API throttled ({e}); "
                  f"retry {attempt + 1}/{SHEETS_MAX_RETRIES - 1} in {delay:.1f}s")
            time.sleep(delay)


def get_or_create_worksheet(spreadsheet, title, rows=1000, cols=20):
    """Get existing worksheet or create new one"""
    try:
        worksheet = spreadsheet.worksheet(title)
        print(f"✅ Found existing worksheet: {title}")
        return worksheet
    except gspread.exceptions.WorksheetNotFound:
        print(f"⚠️ Worksheet '{title}' not found. Creating it...")
        worksheet = spreadsheet.add_worksheet(title=title, rows=rows, cols=cols)
        print(f"✅ Created new worksheet: {title}")
        return worksheet

def ensure_header(worksheet, columns):
    """Ensure a worksheet has the expected header row."""
    existing = worksheet.get_all_values()
    if not existing:
        worksheet.insert_row(columns, index=1)
        return [columns]

    header_correct = len(existing[0]) >= len(columns) and all(col in existing[0] for col in columns)
    if not header_correct:
        worksheet.update('A1:' + chr(ord('A') + len(columns) - 1) + '1', [columns])
        existing[0] = columns

    return existing

def ensure_dashboard_tabs(spreadsheet):
    """Create the Smart Sheet dashboard tabs and headers."""
    worksheets = {
        TOP_MATCHES_SHEET: get_or_create_worksheet(spreadsheet, TOP_MATCHES_SHEET),
        GOOD_MATCHES_SHEET: get_or_create_worksheet(spreadsheet, GOOD_MATCHES_SHEET),
        ALL_JOBS_SHEET: get_or_create_worksheet(spreadsheet, ALL_JOBS_SHEET),
        APPLIED_SHEET: get_or_create_worksheet(spreadsheet, APPLIED_SHEET),
        STATS_SHEET: get_or_create_worksheet(spreadsheet, STATS_SHEET),
    }

    for title in (TOP_MATCHES_SHEET, GOOD_MATCHES_SHEET, ALL_JOBS_SHEET):
        ensure_header(worksheets[title], COLUMNS)
    ensure_header(worksheets[APPLIED_SHEET], APPLIED_COLUMNS)
    ensure_header(worksheets[STATS_SHEET], STATS_COLUMNS)

    # PM-2: the review queue tab exists only when opted in, so existing
    # deployments see no structural change.
    if MAYBE_MATCHES_ENABLED:
        worksheets[MAYBE_MATCHES_SHEET] = get_or_create_worksheet(
            spreadsheet, MAYBE_MATCHES_SHEET)
        ensure_header(worksheets[MAYBE_MATCHES_SHEET], COLUMNS)

    return worksheets

def score_as_int(job):
    """Return a numeric match score, or 0 when score is missing/invalid."""
    raw = job.get("match_score")
    if raw is None:
        return 0
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, (int, float)):
        return int(raw)
    text = str(raw).strip().rstrip("%").strip()
    if not text:
        return 0
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0

def prepare_job_for_sheet(job, timestamp):
    """Fill dashboard metadata before converting a job to a sheet row.

    Also canonicalizes `source`: the scraper sets it from the board key in 22
    places, and several keys are the same provider (RemoteOKAPI/RemoteOK,
    Remojobs-*/Remotive). Normalizing here — one choke point every board and
    parser passes through — keeps by-source views from splitting one board in
    two. See tools/sources.py.
    """
    from tools.sources import canonical_source

    add_job_fingerprint(job)
    job["source"] = canonical_source(job.get("source", ""))
    job.setdefault("scraped_at", timestamp)
    job.setdefault("status", "new")
    return job

def job_to_row(job):
    """Convert a job dictionary to a Google Sheets row."""
    row_data = []
    for col in COLUMNS:
        value = job.get(col, "")
        if value is None:
            value = ""
        else:
            value = str(value).strip()
        row_data.append(value)
    return row_data

def test_connection():
    """Test the Google Sheets connection"""
    print("\n🔗 Testing Google Sheets connection...")
    
    try:
        if not test_environment():
            return False
        
        sheet = get_sheet()
        worksheets = ensure_dashboard_tabs(sheet)
        worksheet = worksheets[ALL_JOBS_SHEET]
        
        # Try to read current data
        data = worksheet.get_all_values()
        print(f"📊 Current sheet has {len(data)} rows")
        
        if data:
            print(f"📋 Header row: {data[0] if data else 'No data'}")
        
        print("✅ Connection test successful!")
        return True
        
    except Exception as e:
        print(f"❌ Connection test failed: {e}")
        traceback.print_exc()
        return False

def append_rows(rows):
    """
    Add job rows to Google Sheet with comprehensive error handling and duplicate checking
    """
    print(f"\n📊 Processing {len(rows)} jobs for Google Sheet...")
    
    if not rows:
        print("❌ No rows received to process!")
        return
    
    # Validate first job structure (after auto-fill defaults, so the
    # prepare_job_for_sheet columns scraped_at/status/job_fingerprint
    # don't warn spuriously on every run)
    if rows:
        sample_job = dict(rows[0])
        prepare_job_for_sheet(sample_job, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        print(f"📋 Sample job keys: {list(sample_job.keys())}")
        missing_cols = [col for col in COLUMNS if col not in sample_job]
        if missing_cols:
            print(f"⚠️ Warning: Missing columns in job data: {missing_cols}")
    
    try:
        # Test connection first
        if not test_environment():
            print("❌ Environment test failed - cannot proceed")
            return
        
        # Get sheet and dashboard worksheets
        sheet = get_sheet()
        worksheets = ensure_dashboard_tabs(sheet)
        worksheet = worksheets[ALL_JOBS_SHEET]
        
        # Get existing data
        existing = worksheet.get_all_values()
        print(f"📋 Sheet currently has {len(existing)} rows")
        
        # Handle empty sheet
        if not existing:
            print("🟢 Empty sheet - adding header row...")
            worksheet.insert_row(COLUMNS, index=1)
            existing = [COLUMNS]
            print(f"✅ Header added: {COLUMNS}")
            # Initialize empty URL set for new sheet
            present_urls = set()
            present_fingerprints = set()
            url_idx = COLUMNS.index("apply_url")
        else:
            # Check header correctness
            header_correct = len(existing[0]) >= len(COLUMNS) and all(col in existing[0] for col in COLUMNS)
            
            if not header_correct:
                print("🟢 Fixing header row...")
                # Update only the header row, don't touch data
                worksheet.update('A1:' + chr(ord('A') + len(COLUMNS) - 1) + '1', [COLUMNS])
                existing[0] = COLUMNS  # Update header in memory, keep all other rows
                print(f"✅ Header updated: {COLUMNS}")
            
            # Find the index of apply_url column for duplicate checking
            try:
                url_idx = existing[0].index("apply_url")
                print(f"🔍 Found apply_url at column index: {url_idx}")
            except ValueError:
                print("❌ 'apply_url' column not found in header!")
                return

            try:
                fingerprint_idx = existing[0].index("job_fingerprint")
                print(f"Found job_fingerprint at column index: {fingerprint_idx}")
            except ValueError:
                fingerprint_idx = None
            
            # Build set of existing URLs and fingerprints
            present_urls = set()
            present_fingerprints = set()
            for i, row in enumerate(existing[1:], 2):  # Skip header, start from row 2
                if row and len(row) > url_idx and row[url_idx]:
                    # Normalize URL by removing query parameters
                    normalized_url = normalize_url(row[url_idx])
                    if normalized_url:
                        present_urls.add(normalized_url)

                if fingerprint_idx is not None and row and len(row) > fingerprint_idx and row[fingerprint_idx]:
                    present_fingerprints.add(row[fingerprint_idx].strip())
                elif row:
                    existing_job = {
                        existing[0][col_idx]: value
                        for col_idx, value in enumerate(row)
                        if col_idx < len(existing[0])
                    }
                    if existing_job.get("job_title") or existing_job.get("apply_url"):
                        present_fingerprints.add(job_fingerprint(existing_job))
            
            print(f"🔍 Found {len(present_urls)} existing unique URLs in sheet")

        # Process new jobs
        new_values = []
        new_jobs = []
        duplicates = 0
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        for i, job in enumerate(rows, 1):
            prepare_job_for_sheet(job, timestamp)
            job_title = job.get("job_title", "No Title")
            job_url = normalize_url(job.get("apply_url", ""))
            fingerprint = job.get("job_fingerprint", "")
            
            if not job_url:
                print(f"⚠️ Job {i}: '{job_title}' - No URL, skipping")
                continue
                
            if job_url in present_urls:
                print(f"⚠️ Job {i}: '{job_title}' - DUPLICATE (URL exists)")
                duplicates += 1
                continue
            
            if fingerprint in present_fingerprints:
                print(f"Job {i}: '{job_title}' - DUPLICATE (fingerprint exists)")
                duplicates += 1
                continue

            row_data = job_to_row(job)
            
            new_values.append(row_data)
            new_jobs.append(job)
            present_urls.add(job_url)  # Add to set to avoid duplicates within this batch
            present_fingerprints.add(fingerprint)
            print(f"✅ Job {i}: '{job_title}' - ADDED")

        # ── Phase A: ALL JOBS append (Bug 5) ──
        # Backoff on every write call, and a failure here no longer jumps to
        # the outer handler: that silently skipped STATS + cleanup (partial
        # write state). Tier appends are aborted instead — writing a job to
        # TOP MATCHES that ALL JOBS lacks would be worse than skipping.
        append_failed = False
        top_jobs = []
        good_jobs = []
        maybe_jobs = []
        if new_values:
            print(f"\n📝 Attempting to add {len(new_values)} new jobs to sheet...")
            print(f"⏰ Timestamp: {timestamp}")

            # Append rows in batches to avoid API limits
            batch_size = 100
            try:
                for i in range(0, len(new_values), batch_size):
                    batch = new_values[i:i + batch_size]
                    _sheets_backoff(worksheet.append_rows, batch)
                    print(f"📤 Added batch {i//batch_size + 1}: {len(batch)} rows")
                    if i + batch_size < len(new_values):
                        time.sleep(1)
            except Exception as e:
                append_failed = True
                print(f"❌ ALL JOBS append failed after backoff: {e}")

        if new_values and not append_failed:
            # PM-1: env-configurable bars (defaults 85 / MIN_MATCH_SCORE).
            top_jobs = sorted(
                [job for job in new_jobs if score_as_int(job) >= TOP_MATCH_THRESHOLD],
                key=score_as_int,
                reverse=True,
            )
            good_jobs = sorted(
                [job for job in new_jobs
                 if GOOD_MATCH_THRESHOLD <= score_as_int(job) < TOP_MATCH_THRESHOLD],
                key=score_as_int,
                reverse=True,
            )
            if MAYBE_MATCHES_ENABLED:
                maybe_jobs = sorted(
                    [job for job in new_jobs
                     if MAYBE_MATCH_THRESHOLD <= score_as_int(job) < GOOD_MATCH_THRESHOLD],
                    key=score_as_int,
                    reverse=True,
                )

            # Phase B: tier appends — isolated per tab so one 429 escape
            # cannot skip the others (Bug 5).
            if top_jobs:
                try:
                    _sheets_backoff(worksheets[TOP_MATCHES_SHEET].append_rows,
                                    [job_to_row(job) for job in top_jobs])
                    print(f"Added {len(top_jobs)} jobs to {TOP_MATCHES_SHEET}")
                except Exception as e:
                    print(f"⚠️ {TOP_MATCHES_SHEET} append failed (non-fatal): {e}")

            if good_jobs:
                try:
                    _sheets_backoff(worksheets[GOOD_MATCHES_SHEET].append_rows,
                                    [job_to_row(job) for job in good_jobs])
                    print(f"Added {len(good_jobs)} jobs to {GOOD_MATCHES_SHEET}")
                except Exception as e:
                    print(f"⚠️ {GOOD_MATCHES_SHEET} append failed (non-fatal): {e}")

            if maybe_jobs:
                try:
                    _sheets_backoff(worksheets[MAYBE_MATCHES_SHEET].append_rows,
                                    [job_to_row(job) for job in maybe_jobs])
                    print(f"Added {len(maybe_jobs)} jobs to {MAYBE_MATCHES_SHEET} (review queue)")
                except Exception as e:
                    print(f"⚠️ {MAYBE_MATCHES_SHEET} append failed (non-fatal): {e}")

            print(f"✅ Successfully added {len(new_values)} new jobs to Google Sheet!")

        else:
            if append_failed:
                print("ℹ️ Tier appends skipped (ALL JOBS append failed)")
            else:
                print("ℹ️ No new unique jobs to add")

        # ── Phase C: STATS row (Bug 5) ──
        # Always written — previously only when new jobs existed, and an
        # append exception skipped it entirely, so runs left no trace.
        try:
            _sheets_backoff(worksheets[STATS_SHEET].append_row, [
                timestamp,
                len(rows),
                len(new_values),
                duplicates,
                len(top_jobs),
                len(good_jobs),
            ])
        except Exception as e:
            print(f"⚠️ STATS append failed (non-fatal): {e}")

        # ── Phase D: cleanup (Bug 5) — isolated per worksheet ──
        # Always clean old jobs, even when no new jobs were added
        for ws_name in (ALL_JOBS_SHEET, TOP_MATCHES_SHEET, GOOD_MATCHES_SHEET):
            try:
                remove_old_jobs_from_sheet(worksheets[ws_name], days=30)
            except Exception as e:
                print(f"⚠️ Cleanup of {ws_name} failed (non-fatal): {e}")

        if MAYBE_MATCHES_ENABLED and MAYBE_MATCHES_SHEET in worksheets:
            try:
                remove_old_jobs_from_sheet(worksheets[MAYBE_MATCHES_SHEET], days=30)
            except Exception as e:
                print(f"⚠️ Cleanup of {MAYBE_MATCHES_SHEET} failed (non-fatal): {e}")

        # Also clean legacy sheet if it still exists
        try:
            legacy_ws = sheet.worksheet(LEGACY_SHEET)
            remove_old_jobs_from_sheet(legacy_ws, days=30)
        except gspread.exceptions.WorksheetNotFound:
            pass
        except Exception as e:
            print(f"⚠️ Legacy sheet cleanup failed (non-fatal): {e}")

        # ── Phase E: formatting (Bug 5) ──
        # Formatting is dozens of write calls for cosmetics. Skipped when
        # nothing structural changed (no new rows written) — that is where
        # the observed 429 came from, and a skipped re-format is invisible.
        if new_values and not append_failed:
            try:
                format_dashboard_worksheets(worksheets, sheet)
            except Exception as e:
                print(f"⚠️ Formatting failed (non-fatal): {e}")

        # Summary
        print(f"\n📊 SUMMARY:")
        print(f"   • Total jobs processed: {len(rows)}")
        print(f"   • New jobs added: {len(new_values)}")
        print(f"   • Duplicates skipped: {duplicates}")
        print(f"   • Sheet now has: {len(existing) + len(new_values)} total rows")
            
    except Exception as e:
        print(f"❌ Error in append_rows: {e}")
        traceback.print_exc()

def append_rows_simple(rows):
    """
    Simple version - adds all jobs without duplicate checking (for testing)
    """
    print(f"📊 Simple mode: Adding {len(rows)} jobs...")
    
    if not rows:
        print("No jobs to add!")
        return
    
    try:
        # Connect to sheet
        sheet = get_sheet()
        worksheets = ensure_dashboard_tabs(sheet)
        worksheet = worksheets[ALL_JOBS_SHEET]
        
        # Get existing data
        existing_data = worksheet.get_all_values()
        
        # Add header if sheet is empty
        if not existing_data:
            worksheet.insert_row(COLUMNS, 1)
            print("Added header row")
        
        # Convert jobs to rows
        new_rows = []
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for job in rows:
            prepare_job_for_sheet(job, timestamp)
            new_rows.append(job_to_row(job))
        
        if new_rows:
            worksheet.append_rows(new_rows)
            print(f"✅ Added {len(new_rows)} jobs to sheet! (Simple mode)")
        
    except Exception as e:
        print(f"❌ Simple mode error: {e}")
        traceback.print_exc()

def get_all_rows():
    """
    Fetch all rows from the Google Sheet.
    Returns a list of lists, where each inner list is a row.
    """
    try:
        spreadsheet = get_sheet()
        all_jobs_sheet = get_or_create_worksheet(spreadsheet, ALL_JOBS_SHEET)
        data = all_jobs_sheet.get_all_values()

        if not data:
            try:
                legacy_sheet = spreadsheet.worksheet(LEGACY_SHEET)
                data = legacy_sheet.get_all_values()
            except gspread.exceptions.WorksheetNotFound:
                data = []
        print(f"📊 Retrieved {len(data)} rows from sheet")
        return data
    except Exception as e:
        print(f"❌ Error getting rows: {e}")
        return []

def clear_sheet():
    """
    Clear all data from the sheet (useful for testing)
    """
    try:
        sheet = get_sheet()
        worksheet = get_or_create_worksheet(sheet, "LIVE Remote Jobs Tracker")
        worksheet.clear()
        print("✅ Sheet cleared successfully!")
    except Exception as e:
        print(f"❌ Error clearing sheet: {e}")

def get_sheet_stats():
    """
    Get statistics about the current sheet
    """
    try:
        data = get_all_rows()
        if not data:
            print("📊 Sheet is empty")
            return
        
        print(f"📊 SHEET STATISTICS:")
        print(f"   • Total rows: {len(data)}")
        print(f"   • Header: {data[0] if data else 'None'}")
        
        if len(data) > 1:
            print(f"   • Job entries: {len(data) - 1}")
            print(f"   • Sample job: {data[1][:3] if len(data[1]) >= 3 else data[1]}")
        
        # Count jobs by company
        if len(data) > 1:
            companies = {}
            try:
                company_idx = data[0].index("company") if "company" in data[0] else 1
                for row in data[1:]:
                    if len(row) > company_idx:
                        company = row[company_idx] or "Unknown"
                        companies[company] = companies.get(company, 0) + 1
                
                print(f"   • Top companies: {sorted(companies.items(), key=lambda x: x[1], reverse=True)[:5]}")
            except (ValueError, IndexError):
                print("   • Company stats: Unable to calculate")
        
    except Exception as e:
        print(f"❌ Error getting stats: {e}")

def test_duplicate_detection():
    """
    Test duplicate detection functionality
    """
    print("🧪 Testing duplicate detection...")
    
    # Sample test jobs
    test_jobs = [
        {
            "job_title": "Test Frontend Developer",
            "company": "Test Company A",
            "salary": "$60,000",
            "tech_stack": "React, JavaScript",
            "timezone": "UTC",
            "apply_url": "https://test.com/job/1",
            "summary": "Great opportunity for frontend development",
            "posted_date_iso": "2024-01-01"
        },
        {
            "job_title": "Test Backend Developer", 
            "company": "Test Company B",
            "salary": "",
            "tech_stack": "Python, Django",
            "timezone": "UTC",
            "apply_url": "https://test.com/job/2",
            "summary": "Backend development role",
            "posted_date_iso": "2024-01-01"
        },
        # Duplicate of first job
        {
            "job_title": "Test Frontend Developer (Duplicate)", 
            "company": "Test Company A",
            "salary": "$65,000",
            "tech_stack": "React, JavaScript",
            "timezone": "UTC",
            "apply_url": "https://test.com/job/1",  # Same URL as first job
            "summary": "This should be detected as duplicate",
            "posted_date_iso": "2024-01-01"
        }
    ]
    
    print(f"Adding {len(test_jobs)} test jobs (including 1 duplicate)...")
    append_rows(test_jobs)

# ─── Sheet Formatting ──────────────────────────────────────────────────────────

def format_dashboard_worksheets(worksheets, sheet):
    """Apply professional formatting to all dashboard worksheets.

    Bug 5 follow-up (2026-11-05): formatting is the heaviest cosmetic
    writer (dozens of ws.format calls per tab) and one 429 used to abort
    the remaining sheets silently. Now: every write goes through
    _sheets_backoff, each sheet fails in isolation, and — the
    defer-to-idle half of the fix — when the run has actually burned the
    per-minute write quota, formatting waits out the gate (<=61s) ONCE
    per run and retries that sheet. After that, remaining failures stay
    non-fatal with an explicit count; cosmetics are never worth stalling
    a scheduler run for.
    """
    deferred = False
    for ws_name in (ALL_JOBS_SHEET, TOP_MATCHES_SHEET, GOOD_MATCHES_SHEET):
        ws = worksheets.get(ws_name)
        if ws:
            deferred = _format_worksheet_resilient(ws, ws_name, deferred)

    try:
        legacy_ws = sheet.worksheet(LEGACY_SHEET)
        _format_worksheet_resilient(legacy_ws, LEGACY_SHEET, deferred)
    except gspread.exceptions.WorksheetNotFound:
        pass


def _format_worksheet_resilient(ws, name, already_deferred):
    """Format one sheet, deferred to the quota reset at most once per run.

    Returns the updated already_deferred flag so the caller keeps the
    single-wait budget across worksheets.
    """
    try:
        _format_single_worksheet(ws)
        return already_deferred
    except Exception as e:
        pause = _quota_time_left()
        if pause > 0 and not already_deferred:
            # Defer-to-idle: the quota window is burned whole; sleep to it
            # once, then give formatting one fresh shot.
            print(f"   ⏳ {name}: Sheets write quota exhausted; deferring "
                  f"formatting to the reset (~{pause:.0f}s)")
            time.sleep(pause)
            _clear_quota_gate()
            try:
                _format_single_worksheet(ws)
                print(f"✅ {name} formatted after quota reset")
            except Exception as retry_exc:
                print(f"⚠️ Formatting {name} failed after quota wait "
                      f"(non-fatal): {retry_exc}")
            return True
        print(f"⚠️ Formatting {name} failed (non-fatal): {e}")
        return already_deferred


def _format_single_worksheet(ws):
    """Apply formatting: frozen header, column widths, score colors, hyperlinks.

    Every mutation routes through _sheets_backoff: formatting fires dozens
    of write calls, and a 429 from one step must not abort the whole sheet.
    """
    data = ws.get_all_values()
    if not data or len(data) < 1:
        return

    header = data[0]
    num_cols = len(header)
    num_rows = len(data)

    _sheets_backoff(ws.freeze, rows=1)

    col_names = {name.lower(): i for i, name in enumerate(header)}
    end_col = chr(ord("A") + num_cols - 1)

    # 1. Style header row
    _sheets_backoff(ws.format, f"A1:{end_col}1", {
        "backgroundColor": {"red": 0.12, "green": 0.16, "blue": 0.22},
        "textFormat": {"bold": True, "foregroundColor": {"red": 1, "green": 1, "blue": 1}, "fontSize": 11},
        "horizontalAlignment": "CENTER",
        "verticalAlignment": "MIDDLE",
    })

    if num_rows <= 1:
        return

    # 2. Style body — font, vertical alignment
    _sheets_backoff(ws.format, f"A2:{end_col}{num_rows}", {
        "textFormat": {"fontSize": 10},
        "verticalAlignment": "TOP",
    })

    # 3. Wrapped-text columns
    for col_name in ("summary", "job_title", "tech_stack", "match_reason", "company"):
        idx = col_names.get(col_name)
        if idx is not None:
            col_letter = chr(ord("A") + idx)
            _sheets_backoff(ws.format, f"{col_letter}2:{col_letter}{num_rows}",
                            {"wrapStrategy": "WRAP"})

    # 4. Style apply_url as a clickable link (keep original URL, just format as link)
    url_idx = col_names.get("apply_url")
    if url_idx is not None:
        url_letter = chr(ord("A") + url_idx)
        _sheets_backoff(ws.format, f"{url_letter}2:{url_letter}{num_rows}", {
            "textFormat": {
                "foregroundColor": {"red": 0.15, "green": 0.39, "blue": 0.92},
                "fontSize": 10,
                "underline": True,
            },
            "horizontalAlignment": "LEFT",
            "verticalAlignment": "MIDDLE",
        })

    # 5. Color-coded rows by match_score
    score_idx = col_names.get("match_score")
    if score_idx is not None:
        score_letter = chr(ord("A") + score_idx)
        score_values = ws.col_values(score_idx + 1)[1:]

        bands = {"top": [], "good": [], "potential": [], "reject": []}
        for i, s in enumerate(score_values):
            row_num = i + 2
            try:
                score = float(s) if s else -1
            except (ValueError, TypeError):
                continue
            if score >= 80:
                bands["top"].append(row_num)
            elif score >= 60:
                bands["good"].append(row_num)
            elif score >= 45:
                bands["potential"].append(row_num)
            else:
                bands["reject"].append(row_num)

        band_styles = [
            ("top",  {"red": 0.78, "green": 0.94, "blue": 0.84}),
            ("good",  {"red": 1.0, "green": 0.92, "blue": 0.61}),
            ("potential", {"red": 1.0, "green": 0.88, "blue": 0.70}),
            ("reject", {"red": 1.0, "green": 0.78, "blue": 0.81}),
        ]
        for band_name, bg in band_styles:
            rows = bands[band_name]
            if not rows:
                continue
            # Compress contiguous rows into ranges to minimise API calls
            ranges = []
            start = end = rows[0]
            for r in rows[1:]:
                if r == end + 1:
                    end = r
                else:
                    ranges.append((start, end))
                    start = end = r
            ranges.append((start, end))

            for start_row, end_row in ranges:
                rng = f"A{start_row}:{end_col}{end_row}"
                _sheets_backoff(ws.format, rng, {"backgroundColor": bg})
            # Bold + centre the score cell for each band row
            for row_num in rows:
                _sheets_backoff(ws.format, f"{score_letter}{row_num}", {
                    "textFormat": {"bold": True},
                    "horizontalAlignment": "CENTER",
                    "verticalAlignment": "MIDDLE",
                })

    # 6. Column widths (pixel approximations) via batch_update
    col_width_px = {
        "apply_url": 120, "summary": 350, "job_fingerprint": 130,
        "scraped_at": 130, "posted_date_iso": 100, "applied_at": 100,
        "match_reason": 250, "tech_stack": 250, "job_title": 200,
        "company": 180, "match_score": 60, "source": 100,
        "salary": 100, "timezone": 100, "status": 80, "notes": 200,
    }
    requests = []
    for col_name, width in col_width_px.items():
        idx = col_names.get(col_name)
        if idx is not None:
            requests.append({
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": ws.id,
                        "dimension": "COLUMNS",
                        "startIndex": idx,
                        "endIndex": idx + 1,
                    },
                    "properties": {"pixelSize": width},
                    "fields": "pixelSize",
                }
            })
    if requests:
        _sheets_backoff(ws.spreadsheet.batch_update, {"requests": requests})


def run_cleanup(days=30):
    """
    Standalone cleanup: remove old jobs from ALL sheets (including legacy).
    Can be called directly or via CLI: python tools/sheet_writer.py --cleanup [days]
    """
    print(f"\n[CLEANUP] Running standalone cleanup - removing jobs older than {days} days...")

    if not test_environment():
        print("[CLEANUP] Environment test failed")
        return

    sheet = get_sheet()
    worksheets = ensure_dashboard_tabs(sheet)

    # Clean main dashboard sheets
    for ws_name in (ALL_JOBS_SHEET, TOP_MATCHES_SHEET, GOOD_MATCHES_SHEET):
        ws = worksheets[ws_name]
        remove_old_jobs_from_sheet(ws, days=days)

    # Clean legacy sheet if it exists
    try:
        legacy_ws = sheet.worksheet(LEGACY_SHEET)
        remove_old_jobs_from_sheet(legacy_ws, days=days)
    except gspread.exceptions.WorksheetNotFound:
        print("[CLEANUP] Legacy sheet not found - skipping")

    # Apply formatting
    try:
        format_dashboard_worksheets(worksheets, sheet)
    except Exception as e:
        print(f"[CLEANUP] Formatting failed (non-fatal): {e}")

    print("[CLEANUP] Cleanup complete!")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cleanup":
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 30
        run_cleanup(days=days)
    else:
        # Test the connection
        print("🧪 TESTING GOOGLE SHEETS INTEGRATION")
        print("=" * 50)
        
        # Test 1: Environment and connection
        if test_connection():
            print("\n✅ Connection test passed!")
            
            # Test 2: Get current stats
            get_sheet_stats()
            
            # Test 3: Test duplicate detection (uncomment to test)
            # print("\n🧪 Testing duplicate detection...")
            # test_duplicate_detection()
            
        else:
            print("\n❌ Connection test failed!")
            print("Please check your environment variables and service account file.")
