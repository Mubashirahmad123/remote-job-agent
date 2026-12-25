"""POST /api/apply/{fp} — Phase 2a fill-only (review mode terminal state).

Gate placement (submit unreachable, not merely unrequested):
  - any `mode` other than "review" -> 400 (never dispatch).
  - dream tier -> 422 via DreamTierForbidden (well-formed but forbidden).
  - CV with no real experience or skills -> 422, and no package is made.
  - unknown fingerprint -> 404.
  - already packaged -> 409 AlreadyPackaged (regenerate is the override).
  - concurrent duplicate fill -> 409 FillInProgress (claim-first, see
    api/fill_claims.py — two rapid clicks must not double-generate).
  - AUTO_APPLY_CONFIRM is never read here or in api.apply — env cannot
    re-enable submit over HTTP. See api/safety.py SUBMIT_ENABLED=False.
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from api import apply as apply_service
from api import safety
from api.deps import action_budget, require_actor, require_apply_token, require_submit_actor, require_token
from api.errors import failure, missing
from api.mappers import to_job_out
from api.schemas import ApplyIntentOut, ApplyIntentRequest, ApplyQueueOut, ApplyRequest, ApplySubmitOut, ApplySubmitRequest
from tools.resume_errors import InsufficientCVDataError

router = APIRouter(tags=["apply"])


@router.post("/api/apply/{job_fingerprint}")
def apply_review(
    job_fingerprint: str,
    body: ApplyRequest | None = None,
    _: None = Depends(require_token),
    __: None = Depends(action_budget("action")),
    actor: str = Depends(require_actor),
) -> dict:
    raw = body.mode if (body is not None and body.mode is not None) else "review"
    mode = raw.strip().lower()
    if mode != "review":
        raise HTTPException(status_code=400, detail="Only mode='review' is supported (fill-only)")
    regenerate = bool(body.regenerate) if body is not None else False
    try:
        # `actor` is threaded to the artifact row so a review package records
        # who generated it — the service default ("automation") is only correct
        # for the CLI/scheduler, never for a dashboard click.
        return apply_service.fill_review(
            job_fingerprint, actor=actor, regenerate=regenerate
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Job not found")
    except apply_service.AlreadyPackaged as e:
        # 409, not an error: the job IS packaged, and the deliberate regenerate
        # action is how a caller rebuilds it. This is what stops a double click
        # from burning a second resume/cover-letter pass.
        raise HTTPException(
            status_code=409,
            detail=(
                f"Job '{e.job_fingerprint}' already has a package"
                + (f" at {e.package_path}" if e.package_path else "")
                + ". Use the per-job Regenerate action to rebuild it deliberately."
            ),
        )
    except apply_service.FillInProgress as e:
        # 409, not an error: a fill for this job is already running (rapid
        # double-click, second tab). The in-flight request is the one that
        # will deliver the package — this caller must skip, not race it.
        raise HTTPException(
            status_code=409,
            detail=(
                f"A fill for job '{e.job_fingerprint}' is already in progress"
                + (f" (started at {e.claimed_at})" if e.claimed_at else "")
                + ". Skip it for now — the running fill will produce the package."
            ),
        )
    except (apply_service.DreamTierForbidden, InsufficientCVDataError) as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise failure("Apply fill", e)


@router.get("/api/apply/packages")
def list_packages(_: None = Depends(require_token)) -> dict:
    """Fingerprints that already have an apply package (dashboard memory)."""
    from api import apply_state

    fingerprints = sorted(apply_state.list_packaged_fingerprints())
    return {"fingerprints": fingerprints, "count": len(fingerprints)}


@router.get("/api/apply/queue", response_model=ApplyQueueOut)
def apply_queue(
    _: None = Depends(require_token),
    threshold: float = Query(0, ge=0, le=100),
    limit: int = Query(3, ge=1, le=10),
    tab: str = Query("ALL JOBS"),
) -> ApplyQueueOut:
    """Next-best jobs for Fill & Review, excluding already-processed ones."""
    try:
        result = apply_service.select_queue_jobs(
            threshold=threshold, limit=limit, tab=tab
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise failure("Apply queue", e)
    return ApplyQueueOut(
        jobs=[to_job_out(j) for j in result["jobs"]],
        eligible_total=result["eligible_total"],
        excluded=result["excluded"],
        threshold=result["threshold"],
        limit=result["limit"],
    )


@router.post("/api/apply/{job_fingerprint}/intent", response_model=ApplyIntentOut)
def apply_intent(
    job_fingerprint: str,
    body: ApplyIntentRequest | None = None,
    _: None = Depends(require_apply_token),
    __: None = Depends(action_budget("action")),
    actor: str = Depends(require_actor),
) -> dict:
    raw_mode = body.mode if body is not None else "review"
    if raw_mode.strip().lower() != "review":
        raise HTTPException(status_code=400, detail="Intent requires mode='review'")
    if not safety.submit_enabled():
        raise HTTPException(status_code=403, detail="Submit is disabled by kill-switch (SUBMIT_ENABLED=False)")
    try:
        return apply_service.create_greenhouse_intent(job_fingerprint, actor=actor)
    except LookupError:
        raise HTTPException(status_code=404, detail="Job not found")
    except apply_service.SubmitUnavailable as error:
        raise HTTPException(status_code=422, detail=str(error))
    except apply_service.SubmitRejected as error:
        if error.status_code == 409:
            return JSONResponse(
                status_code=409,
                content={"detail": error.detail, "retry_after": error.retry_after},
            )
        raise HTTPException(status_code=error.status_code, detail=error.detail)
    except Exception as error:
        raise failure("Apply intent", error)


@router.post("/api/apply/{job_fingerprint}/submit", response_model=ApplySubmitOut)
def apply_submit(
    job_fingerprint: str,
    body: ApplySubmitRequest | None = None,
    _: None = Depends(require_apply_token),
    __: None = Depends(action_budget("action")),
    actor: str = Depends(require_submit_actor),
) -> dict:
    if not safety.submit_enabled():
        raise HTTPException(status_code=403, detail="Submit is disabled by kill-switch (SUBMIT_ENABLED=False)")
    try:
        outcome = apply_service.submit_greenhouse(
            path_fingerprint=job_fingerprint,
            confirm=body.confirm if body is not None else None,
            body_fingerprint=body.job_fingerprint if body is not None else None,
            intent_token=body.intent_token if body is not None else None,
            typed_title=body.typed_title if body is not None else None,
            actor=actor,
        )
        if outcome.get("status") == "dry_run":
            # Returned as a raw response so the full rehearsal report survives
            # the ApplySubmitOut model, which only carries the three fields a
            # real submit reports. 200 with status="dry_run" — never
            # "submitted", so no caller can read a rehearsal as a submission.
            return JSONResponse(status_code=200, content=outcome)
        return outcome
    except LookupError:
        raise HTTPException(status_code=404, detail="Job not found")
    except apply_service.SubmitUnavailable as error:
        raise HTTPException(status_code=422, detail=str(error))
    except apply_service.DreamTierForbidden as error:
        raise HTTPException(status_code=422, detail=str(error))
    except apply_service.SubmitRejected as error:
        if error.status_code == 409:
            return JSONResponse(
                status_code=409,
                content={"detail": error.detail, "retry_after": error.retry_after},
            )
        raise HTTPException(status_code=error.status_code, detail=error.detail)
    except Exception as error:
        raise failure("Greenhouse submit", error)


_MEDIA_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_MAGIC = {
    "image/png": lambda head: head.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": lambda head: head.startswith(b"\xff\xd8\xff"),
    # WebP = RIFF container with "WEBP" at byte 8.
    "image/webp": lambda head: head[:4] == b"RIFF" and head[8:12] == b"WEBP",
}


def _screenshot_media_type(path: Path) -> str:
    """Media type that matches the file CONTENT, not just its name.

    AUDIT B9 (2026-10-28): suffix alone let a text file named `.png` be
    served as image/png — the review UI would present non-image bytes as
    the operator's visual evidence. The image type is now confirmed by
    magic bytes; anything else degrades to application/octet-stream
    (download, never inline render). Unreadable files degrade the same way
    instead of guessing.
    """
    expected = _MEDIA_BY_SUFFIX.get(path.suffix.lower())
    if expected is None:
        return "application/octet-stream"
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        return "application/octet-stream"
    return expected if _MAGIC[expected](head) else "application/octet-stream"


@router.get("/api/apply/{job_fingerprint}/review-status")
def review_status(job_fingerprint: str, run_id: str | None = None,
                  _: None = Depends(require_token)):
    """Poll a fill-only result without resubmitting or starting new work."""
    from api import apply_state
    from api.review_runs import read_run
    connection = apply_state.connect()
    try:
        return read_run(connection, job_fingerprint, run_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Review run not found")
    except ValueError:
        raise HTTPException(status_code=409, detail="Review run was replaced by a newer attempt")
    finally:
        connection.close()


@router.get("/api/apply/{job_fingerprint}/screenshot")
def apply_screenshot(job_fingerprint: str, _: None = Depends(require_token)):
    """Serve the stored before-submit screenshot by artifact ID.

    Same auth as POST /api/apply/{fp} (open local-dev, Bearer when
    API_TOKEN is set). Lookup is by fingerprint only — never a raw
    client path. 404 when no fill ran yet (package-only) or the file
    is gone, so the frontend can show an honest empty state.
    """
    try:
        path = apply_service.get_review_screenshot_path(job_fingerprint)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except FileNotFoundError:
        # str(FileNotFoundError) IS the absolute path, so it would tell the
        # caller exactly where artifacts live inside the container.
        raise missing("Screenshot")
    media_type = _screenshot_media_type(path)
    return FileResponse(str(path), media_type=media_type, filename=path.name)
