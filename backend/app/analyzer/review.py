"""Classify persisted observations and look up review guidance without contacting a target."""

from __future__ import annotations

import hashlib
from importlib.resources import files
from time import perf_counter

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.analyzer.findings import classify_results
from app.config import get_settings
from app.db.mongo import get_collection
from app.db.repositories import result_repository, run_repository


def review_guidance(finding, enabled):
    """Look up an exact section in the bundled methodology by classification."""
    start = perf_counter()
    kind = finding["finding_type"]
    activity = {
        "stage": "triage",
        "purpose": "manual_review_guidance",
        "method": "section_lookup",
        "status": "disabled",
        "sources_queried": [],
        "references": [],
        "cache_hit": None,
    }
    if enabled:
        resource = files("app.analyzer").joinpath("review_guidance.md")
        activity["sources_queried"] = [resource.name]
        try:
            content = resource.read_text(encoding="utf-8")
            version = hashlib.sha256(content.encode()).hexdigest()
            activity["knowledge_version"] = version
            activity["status"] = "no_relevant_context"
            for section in content.split("## ")[1:]:
                title, _, passage = section.partition("\n")
                if title.strip() != kind:
                    continue
                source = {"id": f"{resource.name}#{kind}@{version[:12]}", "text": passage.strip()}
                activity.update(status="references_validated", references=[source["id"]])
                finding["rag_sources"] = [source]
                break
        except (OSError, UnicodeError) as exc:
            activity.update(status="failed", warning=type(exc).__name__)
    activity["duration_ms"] = (perf_counter() - start) * 1000
    return activity


async def review_run(run_id, user_id):
    run = await run_repository.get_by_id(ObjectId(run_id), ObjectId(user_id))
    if not run:
        raise ValueError("No matching assessment for this owner")
    results = await result_repository.all_by_run(run.id)
    observations = classify_results(results, user_id=str(user_id), session_id=run.config.session_id, run_id=str(run.id))
    collection = get_collection("assessment_findings")
    enabled = get_settings().rag_enabled
    guidance = {}
    for observation in observations:
        kind = observation["finding_type"]
        if kind in guidance:
            start = perf_counter()
            previous, sources = guidance[kind]
            observation["rag_sources"] = sources
            activity = {
                **previous,
                "cache_hit": True,
                "sources_queried": [],
                "duration_ms": (perf_counter() - start) * 1000,
            }
        else:
            activity = review_guidance(observation, enabled)
            if enabled and activity["status"] == "references_validated":
                activity["cache_hit"] = False
                guidance[kind] = (activity, observation["rag_sources"])
        observation["retrieval_activity"] = activity
        refs = activity["references"]
        observation["recommendation_detail"] = {
            "recommendation_id": "rec-" + observation["finding_id"],
            "related_finding_ids": [observation["finding_id"]],
            "summary": observation["recommendation"],
            "technical_guidance": observation["rag_sources"][0]["text"] if refs else observation["remediation"],
            "applicability": observation["finding_type"],
            "priority": "review",
            "supporting_reference_ids": refs,
            "limitations": observation["confidence_reason"],
        }
        key = {"run_id": str(run.id), "user_id": str(user_id), "result_id": observation["result_id"]}
        # The review state is part of the write filter so re-analysis cannot race a reviewer.
        editable = {**key, "confirmation_status": {"$nin": ["confirmed", "dismissed"]}}
        fields = {k: v for k, v in observation.items() if k != "created_at"}
        if await collection.find_one(key, {"_id": 1}):
            await collection.update_one(editable, {"$set": fields})
        else:
            try:
                await collection.update_one(key, {"$setOnInsert": observation}, upsert=True)
            except DuplicateKeyError:
                pass
    return await collection.find({"run_id": str(run.id), "user_id": str(user_id)}, {"_id": 0}).to_list(length=10000)


async def manual_review(run_id, user_id):
    collection = get_collection("test_runs")
    key = {"_id": run_id, "user_id": user_id}
    from datetime import UTC, datetime

    try:
        findings = await review_run(run_id, user_id)
        fields = {
            "analysis_status": "completed",
            "analysis_total": len(findings),
            "analysis_completed": len(findings),
            "analysis_error_count": 0,
        }
    except Exception as exc:
        fields = {"analysis_status": "failed", "analysis_error": type(exc).__name__, "analysis_error_count": 1}
    fields["analysis_completed_at"] = datetime.now(UTC)
    await collection.update_one(key, {"$set": fields})
