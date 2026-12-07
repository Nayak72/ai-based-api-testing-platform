import asyncio
from pathlib import Path

import structlog
from bson import ObjectId
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import get_settings
from app.db.models import ReportBase, TestRunInDB
from app.db.repositories import report_repository, result_repository, run_repository
from app.reports.data import ReportData, make_report_data

logger = structlog.get_logger()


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

        html_path = None
        pdf_path = None

        if format in ("html", "both", "pdf"):
            html_path = await self._generate_html(report)

        if format in ("pdf", "both"):
            try:
                pdf_path = await asyncio.to_thread(self._generate_pdf_sync, html_path, run)
            except Exception as exc:
                logger.warning("PDF generation failed; retaining HTML report", error=type(exc).__name__)

        file_size = 0
        if html_path and Path(html_path).exists():
            file_size += Path(html_path).stat().st_size
        if pdf_path and Path(pdf_path).exists():
            file_size += Path(pdf_path).stat().st_size

        report_base = ReportBase(run_id=run_id, user_id=user_id, format=format)
        await report_repository.create(
            report_base,
            html_path=html_path,
            pdf_path=pdf_path,
            file_size_bytes=file_size,
        )

        logger.info("Report generated", run_id=str(run_id), html=html_path, pdf=pdf_path)
        return {"html_available": bool(html_path), "pdf_available": bool(pdf_path)}

    async def collect_data(self, run_id: ObjectId, user_id: ObjectId) -> ReportData:
        """Build the same owner-scoped data model for each report format."""
        run = await run_repository.get_by_id(run_id, user_id)
        if not run:
            logger.error("Run not found for report", run_id=str(run_id))
            raise ValueError("Run not found")

        results = await result_repository.list_by_run(run_id, limit=10000)
        from app.db.mongo import get_collection
        findings = await get_collection("assessment_findings").find({"run_id": str(run.id), "user_id": str(user_id)}).to_list(length=10000)
        return make_report_data(run, results, findings, self.settings.report_disclaimer)

    async def _generate_html(self, report: ReportData) -> str:
        template = self.jinja_env.get_template("report.html")
        run, results = report.run, report.results
        summary = report.summary

        results_by_category = {}
        endpoint_summary: dict[str, dict] = {}
        attention_results = []
        for r in results:
            cat = r.category
            if cat not in results_by_category:
                results_by_category[cat] = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "blocked": 0, "details": []}
            results_by_category[cat]["details"].append(r)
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
            if r.response.status_code:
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
            findings=report.findings,
            finding_summary=report.finding_summary,
            generated_at=report.generated_at.isoformat(),
            # Embed the stylesheet so downloaded HTML is self-contained and
            # renders identically outside the server's filesystem.
            report_css=(Path(__file__).parent / "styles" / "report.css").read_text(encoding="utf-8"),
        )

        filename = f"run_{run.id}.html"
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

        pdf_filename = f"run_{run.id}.pdf"
        pdf_path = self.reports_dir / pdf_filename

        css_path = Path(__file__).parent / "styles" / "report.css"
        css = CSS(filename=str(css_path)) if css_path.exists() else None

        def deny_external_resources(url):
            raise ValueError("External report resources are disabled")

        html_doc = HTML(filename=html_path, url_fetcher=deny_external_resources)
        html_doc.write_pdf(str(pdf_path), stylesheets=[css] if css else None)

        return str(pdf_path)
