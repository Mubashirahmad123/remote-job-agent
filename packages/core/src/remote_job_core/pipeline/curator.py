"""
agents/curator.py
Curates raw job data: dedup → filter → score → rank → save to sheet.
"""

import os
import json
import re
from datetime import datetime, date, timedelta
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# =============================================================================
# IMPORTS
# =============================================================================

import sys
from pathlib import Path
# Ensure project root is on sys.path for tools/ imports
_PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from remote_job_core.pipeline.scrapers.scrapper import is_allowed_location
from tools.sheet_writer import append_rows, get_all_rows, get_sheet, get_or_create_worksheet
from remote_job_core.materials.cv_parser import parse_cv, CVParseError
from remote_job_core.pipeline.deduplicator import load_seen_hashes, save_seen_hashes
from tools.yield_tracker import YieldTracker, count_by_source
from remote_job_core.materials.cv_library import get_library as _get_cv_library

# Try to import semantic matcher (Phase 2 feature)
try:
    from remote_job_core.materials.embedding_matcher import (
        score_semantic, CVEmbeddingCache, SENTENCE_AVAILABLE, FAISS_AVAILABLE,
    )
    SEMANTIC_AVAILABLE = SENTENCE_AVAILABLE and FAISS_AVAILABLE
except ImportError:
    SEMANTIC_AVAILABLE = False

# =============================================================================
# CONFIGURATION
# =============================================================================

MIN_SCORE = int(os.getenv("MIN_MATCH_SCORE", "70"))
SEMANTIC_WEIGHT = float(os.getenv("SEMANTIC_WEIGHT", "0.4"))
KEYWORD_WEIGHT = float(os.getenv("KEYWORD_WEIGHT", "0.6"))
CLEANUP_DAYS = int(os.getenv("CLEANUP_DAYS", "30"))

# Freshness boost
FRESHNESS_BOOST = {
    0: 20, 1: 10, 2: 5, 3: 5,
    4: 2, 5: 2, 6: 2, 7: 0,
}

# =============================================================================
# CV PROFILE LOADING
# =============================================================================

CV_PROFILE = None
CV_MATCHING_ENABLED = False

cv_path = os.getenv("CV_PATH", "").strip()
if cv_path:
    resolved_cv_path = Path(cv_path)
    if not resolved_cv_path.is_absolute():
        resolved_cv_path = Path(__file__).resolve().parents[1] / resolved_cv_path
    if resolved_cv_path.exists():
        try:
            CV_PROFILE = parse_cv(str(resolved_cv_path))
            CV_MATCHING_ENABLED = True
            print(f"✅ CV matching enabled (min score: {MIN_SCORE})")
        except CVParseError:
            # A configured CV that fails to parse is a hard stop, not a
            # degraded run. "Matching disabled" here would waste a full
            # scrape and silently drop every job with score 0 — the exact
            # 2026-10-03 incident pattern. Fail loudly at startup instead.
            raise
        except Exception as e:
            print(f"⚠️ CV matching disabled: {e}")
    else:
        print(f"⚠️ CV not found: {cv_path}")

# ------------------------------------------------------------------
# Multi-CV library (Feature 3: Personalisation)
# Activated when CV_DIR is set; falls back to single CV_PATH otherwise.
# ------------------------------------------------------------------
print("\n✨ Loading CV library...")
_CV_LIBRARY = _get_cv_library()
if not _CV_LIBRARY.is_empty:
    _CV_LIBRARY.summary()

# If CV_DIR provided CVs but no single CV_PATH gave a primary profile,
# use the first registered CV as the backward-compat CV_PROFILE.
if not CV_MATCHING_ENABLED and not _CV_LIBRARY.is_empty:
    _CV_LIBRARY._ensure_parsed(_CV_LIBRARY.cvs[0])
    _primary = _CV_LIBRARY.cvs[0]["profile"]
    if _primary:
        CV_PROFILE = _primary
        CV_MATCHING_ENABLED = True
        print(f"✅ CV matching enabled via CV_DIR (min score: {MIN_SCORE})")


# =============================================================================
# REJECTION ENGINE (delegated to cv_matcher.py)
# =============================================================================

# Reusable matcher instance (initialized once when CV is available)
_CV_MATCHER = None

# Per-profile scorer cache: CVMatcher construction (skill extraction) is
# deterministic per profile, so reuse instances across jobs. Keyed by the
# selected CV path (or "primary" for the single-CV fallback). This removes
# the per-job construction cost in single-CV setups while staying correct
# for multi-CV routing (each picked profile gets its own cached matcher).
_MATCHER_CACHE = {}

def _get_cv_matcher():
    global _CV_MATCHER
    if _CV_MATCHER is None and CV_MATCHING_ENABLED and CV_PROFILE:
        from tools.cv_matcher import CVMatcher
        _CV_MATCHER = CVMatcher(CV_PROFILE)
    return _CV_MATCHER


def _get_matcher_for_profile(scoring_profile, cache_key):
    """Return a cached CVMatcher for the given profile (keyed by CV path)."""
    matcher = _MATCHER_CACHE.get(cache_key)
    if matcher is None or matcher.cv_profile != scoring_profile:
        from tools.cv_matcher import CVMatcher as _CVMatcher
        matcher = _CVMatcher(scoring_profile)
        _MATCHER_CACHE[cache_key] = matcher
    return matcher


def _should_reject(job: dict) -> tuple:
    """
    Delegate rejection check to cv_matcher.py's robust engine.
    Returns: (should_reject: bool, reason: str)
    """
    matcher = _get_cv_matcher()
    if not matcher:
        return False, ""
    return matcher.should_reject(job)


# =============================================================================
# FRESHNESS SCORING
# =============================================================================

def _calculate_freshness_boost(posted_date_iso: str) -> int:
    """Calculate time-based score boost."""
    if not posted_date_iso:
        return 0
    
    try:
        for fmt in ["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y", "%d/%m/%Y"]:
            try:
                posted = datetime.strptime(str(posted_date_iso)[:10], fmt).date()
                break
            except ValueError:
                continue
        else:
            return 0
        
        days_old = (date.today() - posted).days

        if days_old < 0:
            # Bug 4 (AUDIT 2026-10-18): a future-dated posting is garbage
            # data (bad board clock or parse), not an extra-fresh job — it
            # must not outrank genuinely fresh postings. A -1 skew is a
            # legitimate timezone artifact (posted late in a UTC+X board),
            # so treat exactly one day ahead as "today"; anything further
            # ahead gets no boost at all.
            return FRESHNESS_BOOST[0] if days_old >= -1 else 0
        elif days_old == 0:
            return FRESHNESS_BOOST[0]
        elif days_old == 1:
            return FRESHNESS_BOOST[1]
        elif days_old <= 3:
            return FRESHNESS_BOOST[2]
        elif days_old <= 6:
            # Bug 3 (AUDIT 2026-10-18): the map says day 7 -> 0; the old
            # `<= 7` branch awarded day-7 jobs FRESHNESS_BOOST[4] = +2.
            # Days 4-6 only, so day 7 falls through to the 0 it was given.
            return FRESHNESS_BOOST[4]
        elif days_old <= 30:
            return FRESHNESS_BOOST[7]
        else:
            return -10
            
    except (ValueError, TypeError):
        return 0


# =============================================================================
# SHEET CLEANUP
# =============================================================================

def cleanup_sheet(days: int = 30):
    """Remove jobs older than N days from ALL JOBS sheet."""
    try:
        sheet = get_sheet()
        worksheet = get_or_create_worksheet(sheet, "ALL JOBS")
        
        all_values = worksheet.get_all_values()
        if len(all_values) <= 1:
            return 0
        
        header = all_values[0]
        rows = all_values[1:]
        
        # Find date column
        date_col = None
        for idx, col_name in enumerate(header):
            if col_name.lower() in ["posted_date_iso", "date", "posted", "scraped_at", "created_at"]:
                date_col = idx
                break
        
        if date_col is None:
            print("   ⚠️ No date column found for cleanup")
            return 0
        
        cutoff = date.today() - timedelta(days=days)
        kept = [header]
        removed = 0
        
        for row in rows:
            if len(row) <= date_col:
                kept.append(row)
                continue
            
            date_str = row[date_col].strip()
            if not date_str:
                kept.append(row)
                continue
            
            try:
                parsed = None
                for fmt in ["%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y", "%d/%m/%Y"]:
                    try:
                        parsed = datetime.strptime(date_str[:10], fmt).date()
                        break
                    except ValueError:
                        continue
                
                if parsed and parsed >= cutoff:
                    kept.append(row)
                else:
                    removed += 1
            except Exception:
                kept.append(row)
        
        if removed > 0:
            worksheet.clear()
            worksheet.append_rows(kept)
            print(f"🧹 Cleaned up {removed} old jobs (> {days} days)")
            return removed
        
        return 0
        
    except Exception as e:
        print(f"⚠️ Cleanup error: {e}")
        return 0


# =============================================================================
# JOB FINGERPRINT
# =============================================================================

def _generate_fingerprint(job: dict) -> str:
    """Generate unique fingerprint for deduplication.

    Single source of truth: delegates to tools.deduplicator.job_fingerprint
    (lowercased, URL-normalized, full MD5). Kept as a wrapper so existing
    imports keep working.
    """
    from tools.deduplicator import job_fingerprint as _dedup_fp
    return _dedup_fp(job)


# =============================================================================
# SANITIZATION
# =============================================================================

STRING_FIELDS = [
    "job_title", "company", "summary", "timezone", "tech_stack",
    "apply_url", "salary", "posted_date_iso", "source", "location",
    "job_type", "match_reason"
]


def sanitize_string_fields(raw_jobs: list) -> None:
    """Coerce job string fields in place: None → '', lists → 'a, b', scalars → str().

    LLM extraction occasionally ignores requested field types (e.g.
    ``"tech_stack": ["Python", "AWS"]``), while dedup, matching and Sheets
    writing all call ``.strip()``/``.split()`` on these fields and crash on
    non-strings. Runs before any consumer touches a raw job.
    """
    for job in raw_jobs:
        if not isinstance(job, dict):
            continue
        for field in STRING_FIELDS:
            value = job.get(field)
            if value is None:
                job[field] = ""
            elif isinstance(value, (list, tuple)):
                job[field] = ", ".join(
                    str(item).strip() for item in value if item is not None
                )
            elif not isinstance(value, str):
                job[field] = str(value)


# =============================================================================
# MAIN CURATION
# =============================================================================

def curate(raw_jobs: list, tracker=None) -> dict:
    """
    Curates raw job data: dedup → filter → score → rank → save.
    Pass a YieldTracker to share per-board yield data with scrape_all().
    """
    own_tracker = tracker is None
    if own_tracker:
        tracker = YieldTracker()
    tracker.stage("curated_in", count_by_source(raw_jobs))
    # One health line so runs can never be mistaken for shadow-enabled
    # when MATCHING_SHADOW_PROFILE was unset (the 2026-10-30 failure mode).
    from tools.matching_shadow import log_shadow_config
    log_shadow_config()
    # Phase 1 per-job ledger: dedup/rejection/low-match drops each get one
    # append-only row under the scrape's run id (when it exists) so the
    # funnel reconciles end to end and the 110-style low matches become
    # queryable with their reason.
    from tools.pipeline_ledger import PipelineLedger
    # Run id resolution order: shared tracker (same process) -> the id
    # stamped on the jobs by scrape_all (separate processes, the CLI path)
    # -> a fresh id (curate called on jobs from somewhere else).
    _run_id = getattr(tracker, "run_id", None)
    if not _run_id:
        for job in raw_jobs:
            if isinstance(job, dict) and job.get("ledger_run_id"):
                _run_id = job["ledger_run_id"]
                break
    ledger = PipelineLedger(run_id=_run_id)
    print(f"\n{'='*60}")
    print(f"🔍 CURATING {len(raw_jobs)} RAW JOBS")
    print(f"{'='*60}")

        # === SANITIZE: force string fields to real strings ===
    sanitize_string_fields(raw_jobs)

    if not raw_jobs:
        return {
            "status": "error",
            "message": "No jobs to curate",
            "stats": {"original_jobs": 0, "unique_jobs_added": 0},
            "top_jobs": []
        }

    # Phase 1 funnel entry (2026-11-05): when neither the tracker nor the
    # jobs carry a scrape run id, curate() IS the entry point of this
    # ledger run — no scrape recorded raw_fetched for it. Recording the
    # input here keeps the run reconcilable; without it every standalone
    # invocation (main.py's process_jobs_tool on a hand-rolled file,
    # the pre-fix pytest leak) wrote terminal rows under a run with zero
    # raw rows (live half-run 8ee3d614ae4d, 2026-11-05 05:58 UTC).
    if not getattr(tracker, "run_id", None) and not any(
            isinstance(job, dict) and job.get("ledger_run_id") for job in raw_jobs):
        ledger.record_jobs(raw_jobs, "raw_fetched")
        print(f"   📒 Ledger: standalone curation; recorded {len(raw_jobs)} "
              f"raw_fetched row(s) under run {ledger.run_id}")

    # ── Step 0: Cleanup old jobs ──
    print(f"\n🧹 Running cleanup (>{CLEANUP_DAYS} days)...")
    cleanup_sheet(CLEANUP_DAYS)

    # ── Step 1: Load existing data ──
    print("\n📊 Loading existing sheet data...")
    existing_rows = get_all_rows()
    
    existing_urls = set()
    existing_fingerprints = set()
    
    if existing_rows and len(existing_rows) > 1:
        header = existing_rows[0]
        try:
            url_idx = header.index("apply_url")
        except ValueError:
            url_idx = 5
        
        fp_idx = None
        for i, h in enumerate(header):
            if "fingerprint" in h.lower():
                fp_idx = i
                break
        
        for row in existing_rows[1:]:
            if row and len(row) > url_idx and row[url_idx]:
                existing_urls.add(row[url_idx].split("?")[0].strip())
            if fp_idx and len(row) > fp_idx and row[fp_idx]:
                existing_fingerprints.add(row[fp_idx])
        
        print(f"   Found {len(existing_urls)} existing URLs")
    else:
        print("   Sheet empty or fetch failed")

    # ── Step 2: URL deduplication ──
    print("\n🔄 URL deduplication...")
    seen_urls = set(existing_urls)
    unique_jobs = []
    duplicates = 0
    missing_url = 0
    url_dropped = []
    missing_url_jobs = []

    for job in raw_jobs:
        url = (job.get("apply_url") or "").split("?")[0].strip()
        if not url:
            # Bug 1 (AUDIT 2026-10-18): these jobs were dropped without a
            # trace — the run's own math (155 - 15 = 140 expected, 136
            # counted) proved 4 jobs vanished silently. Counted now.
            missing_url += 1
            missing_url_jobs.append(job)
            continue
        if url in seen_urls:
            duplicates += 1
            url_dropped.append(job)
            continue
        seen_urls.add(url)
        unique_jobs.append(job)
    ledger.record_jobs(missing_url_jobs, "dedup_missing_url", reason_code="no_apply_url")
    ledger.record_jobs(url_dropped, "dedup_url_dup", reason_code="apply_url_seen")

    print(f"   Original: {len(raw_jobs)} | Duplicates: {duplicates} | Missing URL: {missing_url} | Unique: {len(unique_jobs)}")

    # ── Step 2b: Cross-board (title+company) deduplication ──
    # Bug 2 (AUDIT 2026-10-18): the URL-bearing fingerprint cannot catch
    # the same opening posted on two boards — different URLs by
    # construction — so "Software Engineer I, Fullstack (Search)" x2 and
    # "Software Engineer, AI Coding Tasks" x4+ survived dedup. Second pass
    # keyed on (title, company) alone; jobs with a missing half of the key
    # are never collapsed (see title_company_key).
    print("\n🔄 Cross-board deduplication (title+company)...")
    from tools.deduplicator import title_company_key
    seen_title_company = set()
    cross_board_dupes = 0
    still_unique = []
    cross_board_dropped = []
    for job in unique_jobs:
        key = title_company_key(job)
        if key and key in seen_title_company:
            cross_board_dupes += 1
            cross_board_dropped.append(job)
            continue
        if key:
            seen_title_company.add(key)
        still_unique.append(job)
    ledger.record_jobs(cross_board_dropped, "dedup_cross_board", reason_code="title_company_dup")
    unique_jobs = still_unique
    print(f"   Cross-board duplicates: {cross_board_dupes} | Remaining: {len(unique_jobs)}")

    # ── Step 3: Fingerprint deduplication ──
    # NOTE: non-mutating check here. seen_hashes is only updated for jobs
    # that actually pass scoring (Step 6), so rejected/low-match jobs can
    # be re-scored on a later run after matcher improvements.
    print("\n🔄 Fingerprint deduplication...")
    from tools.deduplicator import job_fingerprint
    seen_hashes = load_seen_hashes()
    before_fp = len(unique_jobs)
    still_new = []
    fp_dropped = []
    for job in unique_jobs:
        fp = job.get("job_fingerprint") or job_fingerprint(job)
        if fp in seen_hashes or fp in existing_fingerprints:
            fp_dropped.append(job)
            continue
        job["job_fingerprint"] = fp
        still_new.append(job)
    unique_jobs = still_new
    fp_duplicates = before_fp - len(unique_jobs)
    ledger.record_jobs(fp_dropped, "dedup_fingerprint", reason_code="seen_fingerprint")
    print(f"   Fingerprint duplicates: {fp_duplicates} | Remaining: {len(unique_jobs)}")
    tracker.stage("post_dedup", count_by_source(unique_jobs))

    # Opt-in shadow evaluation BEFORE legacy filters: unknown/rejected legacy
    # inputs must remain observable. It cannot modify the jobs or live selection.
    try:
        from tools.matching_shadow import run_optional_shadow
        run_optional_shadow(unique_jobs)
    except Exception as exc:
        # Do not leak profile paths, content or extracted private facts.
        print(f"   ⚠️ Matching shadow failed ({type(exc).__name__}); live selection unchanged")

    # ── Country / Location filter ──
    print("\n🌍 Country filter...")
    country_kept, country_dropped = [], []
    for job in unique_jobs:
        (country_kept if is_allowed_location(job) else country_dropped).append(job)
    country_blocked = len(country_dropped)
    unique_jobs = country_kept
    # A job dropped here reached no other terminal stage: record it, or the
    # funnel never sums back to fetched.
    ledger.record_jobs(country_dropped, "country_drop", reason_code="is_allowed_location False")
    print(f"   Filtered by country: {country_blocked} | Remaining: {len(unique_jobs)}")
    tracker.stage("post_country", count_by_source(unique_jobs))

    if not unique_jobs:
        return {
            "status": "warning",
            "message": "All jobs were duplicates or filtered by country",
            "stats": {
                "original_jobs": len(raw_jobs),
                "url_duplicates": duplicates,
                "missing_url": missing_url,
                "cross_board_dupes": cross_board_dupes,
                "fp_duplicates": fp_duplicates,
                "unique_jobs_added": 0
            },
            "top_jobs": []
        }

    # ── Step 4: Rejection engine + scoring ──
    # C1 (AUDIT 2026-10-18): the gate is one honest score in either mode.
    # Re-enabling sentence-transformers/faiss-cpu was rejected deliberately
    # (heavy torch dependency for a personal deploy); the recalibration is
    # instead fixing the structural scorer bugs that made keyword-only
    # scores artificially low — the linear coverage inversion (C2 in
    # tools/cv_matcher.py) and the stub summaries fed to the scorer
    # (C3 in agents/scrapper.py). The active mode is logged so a future
    # threshold change is a conscious decision against a visible baseline.
    if SEMANTIC_AVAILABLE and CV_MATCHING_ENABLED:
        print(f"\n🔍 Rejection engine + CV scoring (min: {MIN_SCORE}, blended keyword+semantic)...")
    else:
        print(f"\n🔍 Rejection engine + CV scoring (min: {MIN_SCORE}, keyword-only)...")
    
    # New run = retry prior failures; successful embeddings persist on disk.
    embedding_cache = CVEmbeddingCache() if SEMANTIC_AVAILABLE else None
    if not SEMANTIC_AVAILABLE and CV_MATCHING_ENABLED:
        print("   Semantic matching unavailable (optional dependencies missing); using keyword-only scoring")

    rejected = 0
    rejected_reasons = {}
    low_match = 0
    scored_jobs = []
    
    for job in unique_jobs:
        if not job.get("job_fingerprint"):
            job["job_fingerprint"] = _generate_fingerprint(job)
        job["status"] = "NEW"
        
        # === REJECTION CHECK (uses cv_matcher.py) ===
        should_reject, reject_reason = _should_reject(job)
        if should_reject:
            rejected += 1
            key = reject_reason.split(":")[0] if ":" in reject_reason else "other"
            rejected_reasons[key] = rejected_reasons.get(key, 0) + 1
            print(f"   ❌ REJECTED: {job.get('job_title', '')[:50]} — {reject_reason[:60]}")
            ledger.record_jobs(
                [job], "legacy_rejected",
                reason_code=f"{key}: {reject_reason[:160]}")
            continue
        
        # === CV SCORING (uses cv_matcher.py) ===
        keyword_score = 0
        semantic_score = 0
        semantic_computed = False
        match_reason = "No CV matching"

        # --- Multi-CV: pick the best CV for this specific job ---
        selected_cv_path = ""
        selected_cv_name = ""
        scoring_profile = CV_PROFILE  # fallback to global primary profile
        picked_score_result = None

        if not _CV_LIBRARY.is_empty:
            # C5 (AUDIT 2026-10-18): reuse the score computed during CV
            # selection instead of re-scoring the same job with the same
            # CV a second time. The duck-typed fallback keeps fake library
            # objects that only expose pick_best (tests) working.
            if hasattr(_CV_LIBRARY, "pick_best_scored"):
                picked_path, picked_profile, picked_score_result = _CV_LIBRARY.pick_best_scored(job)
            else:
                picked_path, picked_profile, _ = _CV_LIBRARY.pick_best(job)
            if picked_path and picked_profile:
                selected_cv_path = picked_path
                selected_cv_name = Path(picked_path).name
                scoring_profile = picked_profile

        if CV_MATCHING_ENABLED and scoring_profile:
            if picked_score_result is None:
                scorer = _get_matcher_for_profile(scoring_profile, selected_cv_path or "primary")
                picked_score_result = scorer.score(job)
            score_result = picked_score_result
            keyword_score = score_result.get("score", 0)
            match_reason = score_result.get("match_reason", "")
            # Review item (2026-10-21, score transparency): the per-job
            # breakdown travels with the job, so "why 28 and not 70" is
            # answerable from the saved result without re-scoring.
            job["score_breakdown"] = score_result.get("breakdown")

            # Use the very same CV selected above, never another CV's cache.
            # With no library selection, only the configured primary is valid.
            semantic_cv_path = selected_cv_path or cv_path
            if embedding_cache is not None and semantic_cv_path:
                try:
                    embeddings = embedding_cache.get(semantic_cv_path)
                    if embeddings:
                        computed_score = score_semantic(job, embeddings)
                        if computed_score is not None:
                            semantic_score = computed_score
                            semantic_computed = True
                        else:
                            embedding_cache.warn_once(
                                Path(semantic_cv_path),
                                "scoring unavailable; using keyword-only scoring",
                            )
                except Exception as e:
                    print(f"   ⚠️ Semantic scoring failed for {job.get('job_title', '')[:40]}: {e}")

        # Freshness boost (ranking only — never gates the threshold)
        freshness = _calculate_freshness_boost(job.get("posted_date_iso", ""))

        # Combine scores with renormalization: when semantic didn't run
        # (disabled, no embeddings, or exception), keyword score carries
        # full weight instead of being dragged down by 0.4 * 0. A real
        # computed 0.0 still blends in — it's informative, not missing.
        semantic_active = semantic_computed
        if semantic_active:
            total_w = KEYWORD_WEIGHT + SEMANTIC_WEIGHT
            base_score = ((KEYWORD_WEIGHT * keyword_score) + (SEMANTIC_WEIGHT * semantic_score)) / total_w if total_w else keyword_score
        else:
            base_score = keyword_score

        final_score = base_score + freshness

        job["match_score"] = round(base_score, 1)
        job["ranking_score"] = round(final_score, 1)
        job["keyword_score"] = round(keyword_score, 1)
        job["semantic_score"] = round(semantic_score, 1) if semantic_computed else ""
        job["semantic_computed"] = semantic_computed
        job["match_reason"] = match_reason
        job["freshness_boost"] = freshness
        # Attach selected CV so downstream steps (auto_applier, gemini_tools) can use it
        job["selected_cv_path"] = selected_cv_path
        job["selected_cv"] = selected_cv_name

        if base_score < MIN_SCORE:
            low_match += 1
            # C4 (AUDIT 2026-10-18): match_reason was computed and stored
            # but never printed, so "No recognizable tech skills in job"
            # (stub summaries — C3) and "No core stack overlap" hid behind
            # bare numbers. Printing it makes a scoring-input problem
            # visible in the run log itself.
            print(f"   ⚠️ LOW MATCH ({base_score:.0f}{freshness:+d}): {job.get('job_title', '')[:50]} — {match_reason}")
            ledger.record_jobs(
                [job], "legacy_low_match", reason_code=match_reason[:200],
                score_of=lambda j: (j.get("match_score", 0), j.get("score_breakdown")))
            continue

        print(f"   ✅ MATCH ({base_score:.0f}{freshness:+d}): {job.get('job_title', '')[:50]}")
        ledger.record_jobs(
            [job], "legacy_passed", reason_code=match_reason[:200],
            score_of=lambda j: (j.get("match_score", 0), j.get("score_breakdown")))
        scored_jobs.append(job)
    
    print(f"\n📊 Scoring results:")
    print(f"   Rejected: {rejected} | Low match: {low_match} | Passed: {len(scored_jobs)}")
    
    if rejected_reasons:
        print(f"\n🚫 Rejection breakdown:")
        for reason, count in sorted(rejected_reasons.items(), key=lambda x: -x[1])[:5]:
            print(f"   {reason}: {count}")

    # Phase 1: the per-run funnel must sum exactly to the fetched total.
    try:
        report = ledger.reconcile()
        label = "OK" if report["complete"] else "INCOMPLETE"
        stage_summary = " | ".join(f"{stage}:{count}"
                                   for stage, count in sorted(report["stages"].items()))
        print(f"\n📒 Funnel reconciliation [{label}]: raw_fetched="
              f"{report['raw_fetched']} terminal_sum={report['terminal_sum']}")
        print(f"   {stage_summary}")
        if not report["complete"]:
            if report["missing_terminal"]:
                print(f"   ⚠️ {len(report['missing_terminal'])} job(s) with no terminal row")
            if report["duplicated_terminal"]:
                print(f"   ⚠️ {len(report['duplicated_terminal'])} job(s) with 2+ terminal rows")
            if report.get("split_terminal"):
                # Copies of one posting disagreeing on a verdict (e.g. one
                # copy location-dropped, another scored): contradictory
                # filter inputs between duplicate rows. Informational — the
                # per-row funnel still sums exactly.
                print(f"   ℹ️ {len(report['split_terminal'])} posting(s) with split "
                      "verdicts across duplicate copies (contradictory filter inputs)")
    except Exception as exc:
        print(f"   ⚠️ Ledger reconciliation failed ({type(exc).__name__}); findings unchanged")

    if not scored_jobs:
        return {
            "status": "warning",
            "message": "No jobs passed filtering",
            "stats": {
                "original_jobs": len(raw_jobs),
                "url_duplicates": duplicates,
                "missing_url": missing_url,
                "cross_board_dupes": cross_board_dupes,
                "fp_duplicates": fp_duplicates,
                "rejected": rejected,
                "low_match": low_match,
                "unique_jobs_added": 0
            },
            "top_jobs": []
        }

    # ── Step 5: Ranking ──
    print("\n🏆 Ranking jobs...")
    
    def rank_score(job):
        score = 0
        match = job.get("ranking_score", job.get("match_score"))
        if match and isinstance(match, (int, float)):
            score += match * 2
        if job.get("salary") and str(job.get("salary")).strip():
            score += 10
        if job.get("company") and job.get("company") not in ["Unknown", ""]:
            score += 5
        if job.get("tech_stack") and str(job.get("tech_stack")).strip():
            score += 5
        title = job.get("job_title", "")
        if 10 <= len(title) <= 80:
            score += 3
        return score
    
    ranked_jobs = sorted(scored_jobs, key=rank_score, reverse=True)

    # Review fix (2026-10-21, item 4): three different numbers travel with a
    # job and must never be mistaken for one another —
    #   match_score   : CV-match quality ONLY (what the MIN_SCORE gate uses).
    #   ranking_score : match_score + freshness (freshness never gates).
    #   rank_score    : the ordering composite below (salary/company/stack/
    #                   title-length tie-breaks) — display order, NOT a CV
    #                   match measure. Stored on the job so the dashboard
    #                   can label it honestly instead of implying the rank
    #                   reflects fit.
    for job in ranked_jobs:
        job["rank_score"] = rank_score(job)

    print(f"   Top 3 jobs:")
    for i, job in enumerate(ranked_jobs[:3], 1):
        ms = job.get("match_score", "N/A")
        print(f"   {i}. {job.get('job_title', '')} at {job.get('company', '')} "
              f"(Match: {ms} | Rank: {job.get('rank_score')})")

    # ── Step 6: Save to sheet ──
    print(f"\n💾 Saving {len(ranked_jobs)} jobs to Google Sheet...")
    try:
        append_rows(ranked_jobs)
        for job in ranked_jobs:
            if job.get("job_fingerprint"):
                seen_hashes.add(job["job_fingerprint"])
        save_seen_hashes(seen_hashes)
        tracker.stage("saved", count_by_source(ranked_jobs))
        if own_tracker:
            tracker.save()
            tracker.print_table()

        success_msg = f"Added {len(ranked_jobs)} jobs to sheet"
        print(f"✅ {success_msg}")
        
        return {
            "status": "success",
            "message": success_msg,
            "stats": {
                "original_jobs": len(raw_jobs),
                "url_duplicates": duplicates,
                "missing_url": missing_url,
                "cross_board_dupes": cross_board_dupes,
                "fp_duplicates": fp_duplicates,
                "rejected": rejected,
                "low_match": low_match,
                "unique_jobs_added": len(ranked_jobs)
            },
            "top_jobs": ranked_jobs[:5]
        }
        
    except Exception as e:
        print(f"❌ Save failed: {e}")
        return {
            "status": "error",
            "message": f"Save failed: {e}",
            "stats": {"original_jobs": len(raw_jobs), "unique_jobs_found": len(ranked_jobs)},
            "top_jobs": ranked_jobs[:5]
        }


# =============================================================================
# TEST
# =============================================================================

def test_curator():
    """Test curator with realistic sample data."""
    sample_jobs = [
        {
            "job_title": "Junior Frontend Developer",
            "company": "TechCorp",
            "salary": "$60,000",
            "tech_stack": "React, JavaScript",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/1",
            "summary": "Build UI components with React",
            "posted_date_iso": date.today().isoformat()
        },
        {
            "job_title": "Tier III Service Desk Engineer",
            "company": "Unio Digital",
            "salary": "$50,000",
            "tech_stack": "Windows, Active Directory",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/2",
            "summary": "Provide technical support",
            "posted_date_iso": date.today().isoformat()
        },
        {
            "job_title": "Senior Lead Architect",
            "company": "BigCorp",
            "salary": "$150,000",
            "tech_stack": "Java, Spring",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/3",
            "summary": "Lead the architecture team",
            "posted_date_iso": date.today().isoformat()
        },
        {
            "job_title": "Full Stack Developer",
            "company": "StartupXYZ",
            "salary": "",
            "tech_stack": "Node.js, React, PostgreSQL",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/4",
            "summary": "Build web applications",
            "posted_date_iso": (date.today() - timedelta(days=2)).isoformat()
        },
        {
            "job_title": "Backend Developer",
            "company": "GoodCo",
            "salary": "$80,000",
            "tech_stack": "Python, Django, AWS",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/5",
            "summary": "API development",
            "posted_date_iso": date.today().isoformat()
        },
        {
            "job_title": "Salesforce Developer",
            "company": "CRM Inc",
            "salary": "$70,000",
            "tech_stack": "Apex, Visualforce",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/6",
            "summary": "Customize Salesforce",
            "posted_date_iso": date.today().isoformat()
        },
        {
            "job_title": "Manufacturing Engineer",
            "company": "FactoryCo",
            "salary": "$65,000",
            "tech_stack": "CAD, SolidWorks",
            "timezone": "Remote",
            "apply_url": "https://example.com/job/7",
            "summary": "Welding and fabrication",
            "posted_date_iso": date.today().isoformat()
        }
    ]
    
    print("🧪 Testing curator with realistic data...")
    result = curate(sample_jobs)
    print(f"\n{'='*60}")
    print(f"RESULT: {result['status']}")
    print(f"Stats: {result['stats']}")
    print(f"Top jobs ({len(result.get('top_jobs', []))}):")
    for j in result.get('top_jobs', []):
        print(f"   ✅ {j['job_title']} (Score: {j.get('match_score', 'N/A')})")


if __name__ == "__main__":
    test_curator()