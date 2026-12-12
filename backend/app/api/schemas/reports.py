from datetime import datetime

from pydantic import BaseModel, Field


class ReportGenerateRequest(BaseModel):
    run_id: str
    format: str = Field("html", pattern="^(html|pdf|both)$")


class ReportGenerateResponse(BaseModel):
    message: str
    run_id: str
    format: str


class FormatAvailability(BaseModel):
    available: bool
    status: str
    reason: str | None = None


class ReportResponse(BaseModel):
    version: str | None = None
    report_data_hash: str | None = None
    analysis_revision: str | None = None
    outdated: bool = False
    outdated_reason: str | None = None
    fixture_privacy_version: int | None = None
    privacy_compatible: bool = False
    regeneration_eligible: bool = False
    regeneration_reason: str | None = None
    format_availability: dict[str, FormatAvailability] = Field(default_factory=dict)
    formats_available: list[str] = Field(default_factory=list)
    generation_errors: dict[str, str] = Field(default_factory=dict)
    generation_status: str | None = None
    id: str
    run_id: str
    user_id: str
    format: str
    html_path: str | None
    pdf_path: str | None
    generated_at: datetime
    file_size_bytes: int


class ReportListResponse(BaseModel):
    reports: list[ReportResponse]
    total: int
    page: int
    page_size: int
