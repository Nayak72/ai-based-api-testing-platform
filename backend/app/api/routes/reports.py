import csv
import io
from pathlib import Path
from app.config import get_settings

import structlog
from bson import ObjectId
from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import FileResponse, JSONResponse, Response

from app.api.deps import CurrentUserId
from app.api.schemas.reports import (
    FormatAvailability,
    ReportGenerateRequest,
    ReportGenerateResponse,
    ReportListResponse,
    ReportResponse,
)
from app.db.repositories import report_repository, run_repository
from app.reports.generator import ReportGenerator, ReportPrivacyError

logger = structlog.get_logger()

router = APIRouter()


async def _report_availability(report) -> tuple[bool, str | None, dict[str, FormatAvailability]]:
    """Compute regeneration eligibility and format-specific availability without leaking unsafe files."""
    privacy_ok = getattr(report, "fixture_privacy_version", None) == 2
    regen_eligible = False
    regen_reason: str | None = None

    run = await run_repository.get_by_id(report.run_id, report.user_id)
    if not run:
        regen_reason = "Associated test run is missing."
    elif run.status not in ("completed", "completed_with_errors"):
        regen_reason = f"Run status '{run.status}' is not reportable."
    elif run.config.session_id:
        if not ObjectId.is_valid(str(run.config.session_id)):
            regen_reason = "The associated session reference is invalid; restore session context before regenerating."
        else:
            from app.db.mongo import get_collection
            session = await get_collection("sessions").find_one(
                {"_id": ObjectId(str(run.config.session_id)), "user_id": report.user_id},
                {"path_fixtures": 1},
            )
            if session is None:
                regen_reason = "The associated session is unavailable; restore it before regenerating this report."
            else:
                raw_fixtures = session.get("path_fixtures") or {}
                if not isinstance(raw_fixtures, dict) or any(
                    not isinstance(v, (str, int, float)) or isinstance(v, bool)
                    for v in raw_fixtures.values()
                ):
                    regen_reason = "The session fixture context cannot be verified."
                else:
                    regen_eligible = True
    else:
        regen_eligible = True

    root = Path(get_settings().reports_dir).resolve()
    gen_errors = getattr(report, "generation_errors", None) or {}
    formats: dict[str, FormatAvailability] = {}
    for fmt in ("html", "pdf", "json"):
        if not privacy_ok:
            formats[fmt] = FormatAvailability(
                available=False,
                status="regeneration_required" if regen_eligible else "missing_session_context",
                reason="This report predates fixture privacy checks. "
                       + ("Regenerate to obtain a protected copy." if regen_eligible else (regen_reason or "Session context unavailable.")),
            )
            continue
        recorded = getattr(report, f"{fmt}_path", None)
        filename = (f"assessment_{report.run_id}_{report.id}.{fmt}" if report.version
                    else f"run_{report.run_id}.{fmt}")
        file_path = root / filename
        exists = bool(recorded) and Path(recorded).resolve() == file_path and not file_path.is_symlink() and file_path.is_file()
        if exists:
            formats[fmt] = FormatAvailability(available=True, status="protected_available", reason=None)
        elif fmt in gen_errors:
            formats[fmt] = FormatAvailability(available=False, status="generation_failed", reason=str(gen_errors[fmt]))
        else:
            formats[fmt] = FormatAvailability(available=False, status="missing_artifact", reason=f"{fmt.upper()} artifact is not present")
    return regen_eligible, regen_reason, formats


async def _report_response(report):
    regen_eligible, regen_reason, format_availability = await _report_availability(report)
    privacy_ver = getattr(report, "fixture_privacy_version", None)
    run = await run_repository.get_by_id(report.run_id, report.user_id)
    run_rev = getattr(run, "analysis_revision", None) if run else None
    rep_rev = getattr(report, "analysis_revision", None)
    outdated = bool(run_rev and rep_rev != run_rev)
    outdated_reason = f"New analysis revision ({run_rev[:8]}) completed after this report was generated." if outdated else None
    return ReportResponse(
        id=str(report.id),
        run_id=str(report.run_id),
        user_id=str(report.user_id),
        format=report.format,
        html_path=report.html_path,
        pdf_path=report.pdf_path,
        generated_at=report.generated_at,
        version=report.version, report_data_hash=report.report_data_hash,
        analysis_revision=rep_rev,
        outdated=outdated,
        outdated_reason=outdated_reason,
        fixture_privacy_version=privacy_ver,
        privacy_compatible=(privacy_ver == 2),
        regeneration_eligible=regen_eligible,
        regeneration_reason=regen_reason,
        format_availability=format_availability,
        formats_available=report.formats_available, generation_status=report.generation_status,
        generation_errors=report.generation_errors, file_size_bytes=report.file_size_bytes,
    )


def _render_report_csv(payload: dict) -> str:
    """Render sanitized JSON report data into a flat, machine-readable CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "record_type", "id", "endpoint_id", "category", "status", "http_status",
        "duration_ms", "confirmation_status", "interpretation", "title_or_summary",
    ])
    for res in payload.get("results") or []:
        resp = res.get("response") or {}
        writer.writerow([
            "test_result",
            res.get("id", ""),
            res.get("endpoint_id", ""),
            res.get("category", ""),
            res.get("status", ""),
            resp.get("status_code", ""),
            resp.get("duration_ms", ""),
            "",
            "",
            res.get("error") or "",
        ])
    for f in payload.get("findings") or []:
        writer.writerow([
            "finding",
            f.get("finding_id", ""),
            f.get("endpoint_id", ""),
            f.get("category", ""),
            f.get("classification", ""),
            (f.get("observed_behaviour") or {}).get("http_status", ""),
            "",
            f.get("confirmation_status", ""),
            f.get("interpretation", ""),
            f.get("title") or f.get("description") or "",
        ])
    return buf.getvalue()


@router.get("/runs/{run_id}/json")
async def export_report_json(run_id: str, user_id: CurrentUserId):
    """Export owner-scoped persisted results and findings using the HTML data model."""
    try:
        run_obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")
    generator = ReportGenerator()
    try:
        data = await generator.collect_data(run_obj_id, user_id)
    except ReportPrivacyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    except ValueError:
        raise HTTPException(status_code=404, detail="Run not found")
    return JSONResponse(data.to_json(), headers={"Content-Disposition": f'attachment; filename="run_{run_obj_id}.json"'})


@router.get("/runs/{run_id}/csv")
async def export_report_csv(run_id: str, user_id: CurrentUserId):
    """Export owner-scoped persisted results and findings as CSV using the shared report model."""
    try:
        run_obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")
    generator = ReportGenerator()
    try:
        data = await generator.collect_data(run_obj_id, user_id)
    except ReportPrivacyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    except ValueError:
        raise HTTPException(status_code=404, detail="Run not found")
    return Response(
        content=_render_report_csv(data.to_json()),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="run_{run_obj_id}.csv"'},
    )


@router.post("", response_model=ReportGenerateResponse, status_code=status.HTTP_200_OK)
async def generate_report(
    user_id: CurrentUserId,
    request: ReportGenerateRequest,
):
    try:
        run_obj_id = ObjectId(request.run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")

    run = await run_repository.get_by_id(run_obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    if run.status not in ("completed", "completed_with_errors"):
        raise HTTPException(status_code=400, detail="Run must be in a reportable terminal state")

    generator = ReportGenerator()
    # Generation is deliberately awaited. Returning before the file has been
    # replaced allowed the client to reopen the previous report artifact.
    try:
        formats = await generator.generate(run_obj_id, user_id, request.format)
    except ReportPrivacyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    message = "Report generated"
    if request.format in {"pdf", "both"} and not formats["pdf_available"]:
        message = "PDF unavailable; HTML report retained"
    return {"message": message, "run_id": request.run_id, "format": request.format}


@router.get("", response_model=ReportListResponse)
async def list_reports(
    user_id: CurrentUserId,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    skip = (page - 1) * page_size
    reports = await report_repository.list_by_user(user_id, skip, page_size)
    total = await report_repository.collection.count_documents({"user_id": user_id})

    return ReportListResponse(
        reports=[
            await _report_response(r)
            for r in reports
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{report_id}", response_model=ReportResponse)
async def get_report(report_id: str, user_id: CurrentUserId):
    try:
        obj_id = ObjectId(report_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid report ID")

    report = await report_repository.get_by_id(obj_id)
    if not report or report.user_id != user_id:
        raise HTTPException(status_code=404, detail="Report not found")

    return await _report_response(report)


@router.get("/{report_id}/download")
async def download_report(report_id: str, user_id: CurrentUserId, format: str = Query("html", pattern="^(html|pdf|json|csv)$")):
    try:
        obj_id = ObjectId(report_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid report ID")

    report = await report_repository.get_by_id(obj_id)
    if not report or report.user_id != user_id:
        raise HTTPException(status_code=404, detail="Report not found")

    if report.fixture_privacy_version != 2:
        raise HTTPException(status_code=409, detail="This report predates current fixture privacy checks. Regenerate it to download a protected copy; the original remains preserved.")

    if format == "csv":
        import json as _json
        root = Path(get_settings().reports_dir).resolve()
        json_recorded = getattr(report, "json_path", None)
        json_name = (f"assessment_{report.run_id}_{report.id}.json" if report.version else f"run_{report.run_id}.json")
        json_path = root / json_name
        if json_recorded and Path(json_recorded).resolve() == json_path and json_path.is_file():
            payload = _json.loads(json_path.read_text(encoding="utf-8"))
        else:
            payload = (await ReportGenerator().collect_data(report.run_id, user_id)).to_json()
        return Response(
            content=_render_report_csv(payload),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="assessment_{report.run_id}_{report.id}.csv"'},
        )

    recorded = getattr(report, f"{format}_path")
    root = Path(get_settings().reports_dir).resolve()
    filename = (f"assessment_{report.run_id}_{report.id}.{format}" if report.version
                else f"run_{report.run_id}.{format}")
    file_path = root / filename
    if not recorded or Path(recorded).resolve() != file_path or file_path.is_symlink() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Report file not found")
    media_type = {"html": "text/html", "pdf": "application/pdf", "json": "application/json"}[format]
    return FileResponse(path=file_path, media_type=media_type, filename=filename)


@router.get("/runs/{run_id}", response_model=ReportResponse)
async def get_latest_report_for_run(run_id: str, user_id: CurrentUserId):
    try:
        run_obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")

    run = await run_repository.get_by_id(run_obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    report = await report_repository.get_by_run(run_obj_id)
    if not report:
        raise HTTPException(status_code=404, detail="No report found for this run")

    return await _report_response(report)
