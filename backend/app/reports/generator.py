import asyncio
import hashlib
import json
from pathlib import Path

import structlog
from bson import ObjectId
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import get_settings
from app.db.models import ReportBase, TestRunInDB
from app.db.repositories import report_repository, result_repository, run_repository
from app.executor.metrics import latest_attempts
from app.safety.redaction import redact
from app.reports.data import AssessmentReportData, make_report_data, _fixture_content

logger = structlog.get_logger()


class ReportPrivacyError(Exception):
    """Privacy context could not be verified; never include fixture values."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class ReportGenerator:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reports_dir = Path(self.settings.reports_dir)
        self.reports_dir.mkdir(parents=True, exist_ok=True)

        templates_dir = Path(__file__).parent / "templates"
        self.jinja_env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            autoescape=select_autoescape(),
            trim_blocks=True,
            lstrip_blocks=True,
        )

    async def generate(self, run_id: ObjectId, user_id: ObjectId, format: str = "html") -> dict:
        report = await self.collect_data(run_id, user_id)
        run = report.run

        encoded = json.dumps(report.to_json(), ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        json_path = self.reports_dir / f"assessment_{run.id}_{report.report_id}.json"
        json_path.write_bytes(encoded)
        errors = {}
        html_path = None
        pdf_path = None

        if format in ("html", "both", "pdf"):
            html_path = await self._generate_html(report)

        if format in ("pdf", "both"):
            try:
                pdf_path = await asyncio.to_thread(self._generate_pdf_sync, html_path, run)
            except Exception as exc:
                errors["pdf"] = type(exc).__name__
                logger.warning("PDF generation failed; retaining HTML report", error=type(exc).__name__)

        if format in {"pdf", "both"} and not pdf_path:
            errors.setdefault("pdf", "PDF renderer unavailable")
        file_size = len(encoded)
        if html_path and Path(html_path).exists():
            file_size += Path(html_path).stat().st_size
        if pdf_path and Path(pdf_path).exists():
            file_size += Path(pdf_path).stat().st_size

        report_base = ReportBase(run_id=run_id, user_id=user_id, format=format, version=report.report_id,
            session_id=run.config.session_id,
            analysis_revision=(report.run_analysis or {}).get("analysis_revision") or getattr(run, "analysis_revision", None),
            json_path=str(json_path), report_data_hash=hashlib.sha256(encoded).hexdigest(),
            fixture_privacy_version=2,
            formats_available=["html", "json"] + (["pdf"] if pdf_path else []),
            generation_status="partial" if errors else "completed", generation_errors=errors)
        await report_repository.create(
            report_base,
            html_path=html_path,
            pdf_path=pdf_path,
            file_size_bytes=file_size,
        )

        logger.info("Report generated", run_id=str(run_id), html=html_path, pdf=pdf_path)
        return {"html_available": bool(html_path), "pdf_available": bool(pdf_path)}

    async def collect_data(self, run_id: ObjectId, user_id: ObjectId) -> AssessmentReportData:
        """Build the same owner-scoped data model for each report format."""
        run = await run_repository.get_by_id(run_id, user_id)
        if not run:
            logger.error("Run not found for report", run_id=str(run_id))
            raise ValueError("Run not found")

        from app.db.mongo import get_collection
        session_id = run.config.session_id
        session = None
        fixtures = ()
        if session_id:
            if not ObjectId.is_valid(session_id):
                raise ReportPrivacyError(409, "The associated session is unavailable; restore it before regenerating this report")
            try:
                session = await get_collection("sessions").find_one(
                    {"_id": ObjectId(session_id), "user_id": user_id},
                    {"specification_hash": 1, "suite_version": 1, "approved_suite_hash": 1,
                     "ai_config_snapshot": 1, "stages": 1, "generation_metrics": 1, "generation_strategy": 1,
                     "plan.knowledge_version": 1, "plan.retrieval_activity": 1, "plan.planning_metrics": 1,
                     "approved_execution_requirements": 1, "assessment_context.knowledge_version": 1, "path_fixtures": 1})
            except Exception:
                raise ReportPrivacyError(503, "Report privacy context is temporarily unavailable; try again") from None
            if session is None:
                raise ReportPrivacyError(409, "The associated session is unavailable; restore it before regenerating this report")
            raw_fixtures = session.get("path_fixtures") or {}
            if not isinstance(raw_fixtures, dict) or any(not isinstance(value, (str, int, float)) or isinstance(value, bool)
                                                         for value in raw_fixtures.values()):
                raise ReportPrivacyError(409, "The session fixture context cannot be verified; review it before regenerating")
            fixtures = tuple(str(value) for value in raw_fixtures.values() if str(value))
        results = await result_repository.all_by_run(run_id)
        findings = await get_collection("assessment_findings").find({
            "run_id": {"$in": [str(run.id), run.id]}, "user_id": {"$in": [str(user_id), user_id]},
        }).to_list(length=10000)
        data = make_report_data(run, results, findings, self.settings.report_disclaimer, fixtures)
        run_analysis = None
        analysis_collection = get_collection("run_analyses")
        if hasattr(analysis_collection, "find_one"):
            try:
                run_analysis = await analysis_collection.find_one(
                    {"run_id": str(run_id), "user_id": str(user_id)},
                    {"_id": 0},
                    sort=[("generated_at", -1)],
                )
            except TypeError:
                run_analysis = await analysis_collection.find_one(
                    {"run_id": str(run_id), "user_id": str(user_id)},
                    {"_id": 0},
                )
        if run_analysis is not None:
            data.run_analysis = _fixture_content(redact(run_analysis), fixtures)
        if session_id:
            if session:
                snapshot = session.get("ai_config_snapshot") or {}
                calls = await get_collection("ai_calls").find({"session_id": session_id},
                    {"_id": 0, "stage": 1, "actual_provider": 1, "actual_model": 1, "duration_ms": 1,
                     "tokens_used": 1, "fallback": 1, "status": 1}).to_list(length=10000)
                units = await get_collection("generation_units").find({"session_id": session_id},
                    {"_id": 0, "endpoint_id": 1, "category": 1, "status": 1, "retrieval_activity": 1, "validation": 1,
                     "ai_selected": 1, "coverage": 1, "timings": 1, "ai_calls": 1, "provider": 1, "model": 1,
                     "generation_cache_hits": 1, "generation_cache_lookups": 1, "retrieval_cache_hits": 1,
                     "retrieval_operations": 1, "workflows": 1, "strategy": 1, "error": 1}).to_list(length=10000)
                for unit in units:
                    for field in ("retrieval_activity", "workflows", "error", "coverage", "endpoint_id"):
                        if field in unit:
                            unit[field] = _fixture_content(unit[field], fixtures)
                plan = session.get("plan") or {}
                frozen_constraints = data.constraint_coverage
                data.assessment = redact({
                    "session_id": session_id, "specification_hash": session.get("specification_hash"),
                    "suite_version": session.get("suite_version"), "approved_suite_hash": session.get("approved_suite_hash"),
                    "approved_case_ids": run.config.test_case_ids, "ai_calls": calls, "generation_units": units,
                    "rag_enabled": snapshot.get("rag_enabled"), "embedding_model": snapshot.get("embedding_model"),
                    "generation_strategy": session.get("generation_strategy") or snapshot.get("generation_strategy"),
                    "configured_provider": snapshot.get("provider"), "configured_model": snapshot.get("model"),
                    "generation_metrics": session.get("generation_metrics"),
                    "knowledge_version": (session.get("assessment_context") or {}).get("knowledge_version")
                    or plan.get("knowledge_version"),
                    "planning_retrieval": _fixture_content(plan.get("retrieval_activity") or [], fixtures),
                    "planning_metrics": plan.get("planning_metrics"),
                    "execution_requirements": _fixture_content(session.get("approved_execution_requirements") or [], fixtures),
                    "approved_constraint_coverage": frozen_constraints,
                    "stages": {key: {field: stage.get(field) for field in ("status", "started_at", "finished_at")}
                               for key, stage in (session.get("stages") or {}).items() if isinstance(stage, dict)},
                })
        return data

    async def _generate_html(self, report: AssessmentReportData) -> str:
        template = self.jinja_env.get_template("report.html")
        run, results = report.run, report.results
        summary = report.summary

        results_by_category = {}
        endpoint_summary: dict[str, dict] = {}
        attention_results = []
        latest_ids = {r.id for r in latest_attempts(results)}
        for r in results:
            cat = r.category
            if cat not in results_by_category:
                results_by_category[cat] = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "blocked": 0, "details": []}
            results_by_category[cat]["details"].append(r)
            if r.id not in latest_ids:
                continue
            if r.status == "passed":
                results_by_category[cat]["passed"] += 1
            elif r.status == "failed":
                results_by_category[cat]["failed"] += 1
            elif r.status == "error":
                results_by_category[cat]["errors"] += 1
            elif r.status == "skipped":
                results_by_category[cat]["skipped"] += 1
            elif r.status == "blocked":
                results_by_category[cat]["blocked"] += 1

            endpoint = endpoint_summary.setdefault(r.endpoint_id, {
                "total": 0, "passed": 0, "failed": 0, "errors": 0,
                "blocked": 0, "duration_ms": 0, "response_count": 0,
            })
            endpoint["total"] += 1
            if r.response:
                endpoint["duration_ms"] += r.response.duration_ms or 0
                endpoint["response_count"] += 1
            if r.status == "passed":
                endpoint["passed"] += 1
            elif r.status == "failed":
                endpoint["failed"] += 1
            elif r.status == "error":
                endpoint["errors"] += 1
            elif r.status == "blocked":
                endpoint["blocked"] += 1
            if r.status in {"failed", "error", "blocked"}:
                attention_results.append(r)

        endpoint_rows = [
            {"endpoint": endpoint, **data, "avg_duration_ms": round(data["duration_ms"] / data["response_count"], 1) if data["response_count"] else None}
            for endpoint, data in endpoint_summary.items()
        ]
        endpoint_rows.sort(key=lambda item: (item["failed"] + item["errors"], item["blocked"]), reverse=True)

        html = template.render(
            run=run,
            summary=summary,
            results_by_category=results_by_category,
            endpoint_rows=endpoint_rows,
            attention_results=attention_results,
            persisted_result_count=len(results),
            result_integrity=run.result_integrity,
            owasp_coverage=run.owasp_coverage,
            disclaimer=report.disclaimer,
            run_analysis=report.run_analysis,
            generation_metrics=report.generation_metrics, assessment=report.assessment, retrieval_activity=report.retrieval_activity,
            findings=report.findings,
            finding_summary=report.finding_summary,
            check_coverage=report.check_coverage, constraint_coverage=report.constraint_coverage, knowledge_usage=report.knowledge_usage,
            correlation=report.correlation, interpretation_summary=report.interpretation_summary,
            generated_at=report.generated_at.isoformat(),
            # Embed the stylesheet so downloaded HTML is self-contained and
            # renders identically outside the server's filesystem.
            report_css=(Path(__file__).parent / "styles" / "report.css").read_text(encoding="utf-8"),
        )

        filename = f"assessment_{run.id}_{report.report_id}.html"
        filepath = self.reports_dir / filename
        filepath.write_text(html, encoding="utf-8")
        return str(filepath)

    def _generate_pdf_sync(self, html_path: str, run: TestRunInDB) -> str:
        try:
            from weasyprint import CSS, HTML
        except (ImportError, OSError) as e:
            logger.warning(
                "WeasyPrint (PDF generation) is unavailable. Install GTK libraries for Windows to enable PDF generation.",
                error=str(e),
            )
            return ""

        pdf_filename = Path(html_path).with_suffix(".pdf").name
        pdf_path = self.reports_dir / pdf_filename

        css_path = Path(__file__).parent / "styles" / "report.css"
        css = CSS(filename=str(css_path)) if css_path.exists() else None

        def deny_external_resources(url):
            raise ValueError("External report resources are disabled")

        html_doc = HTML(filename=html_path, url_fetcher=deny_external_resources)
        html_doc.write_pdf(str(pdf_path), stylesheets=[css] if css else None)

        return str(pdf_path)
