"""Exercise the actual report HTML and PDF renderer on a controlled result."""
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId

from app.db.models import RunConfig, TestResultInDB, TestRunInDB
from app.reports.data import make_report_data


@pytest.mark.asyncio
async def test_actual_pdf_renderer_keeps_summary_and_redacts_evidence(monkeypatch, tmp_path):
    pytest.importorskip("weasyprint")
    if not shutil.which("pdftotext"):
        pytest.skip("Poppler pdftotext is required to inspect rendered content")
    from app.reports import generator

    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Controlled PDF fixture",
                      config=RunConfig())
    result = TestResultInDB(_id=ObjectId(), run_id=run.id, test_case_id=ObjectId(), endpoint_id="get_items",
        category="functional", status="failed", request_sent={"method": "GET",
        "url": "http://localhost/items?token=private-value", "headers": {}},
        response={"status_code": 500, "duration_ms": 12, "body": '{"password":"private-value"}'},
        assertions=[{"assertion": {"type": "status_code", "path": "", "operator": "eq", "value": 200},
                     "result": False, "outcome": "failed", "assertion_type": "status_code",
                     "path": "", "operator": "eq", "expected": 200, "actual": 500}])
    report = make_report_data(run, [result], [], "Controlled report fixture")
    renderer = generator.ReportGenerator()
    html = await renderer._generate_html(report)
    pdf = Path(renderer._generate_pdf_sync(html, run))
    assert pdf.read_bytes().startswith(b"%PDF-")
    extracted = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True, check=True).stdout
    assert "Controlled PDF fixture" in extracted and "Assessment overview" in extracted
    assert "private-value" not in extracted
