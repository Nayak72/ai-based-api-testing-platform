"""Classify persisted observations and attach knowledge-grounded review guidance.

Guidance sources, recorded per finding with their method:

* ``contract_lookup``   – the normalized contract constraint the observation refers to;
* ``vector_retrieval`` / ``lexical_retrieval`` – passages from the central RAG service
  (``hybrid`` ranking is reported as vector retrieval with lexical re-ranking);
* ``section_lookup``    – the bundled ``review_guidance.md`` section, used as a cheap
  deterministic fallback when semantic retrieval is unavailable or finds nothing.

Knowledge is supporting context for remediation; it is never evidence that a defect exists.
"""

from __future__ import annotations

import hashlib
from importlib.resources import files
from time import perf_counter

from bson import ObjectId

from app.analyzer.findings import classify_results
from app.config import get_settings
from app.db.mongo import get_collection
from app.db.repositories import result_repository, run_repository

_METHOD_LABELS = {"hybrid": "vector_retrieval", "vector": "vector_retrieval", "lexical": "lexical_retrieval"}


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
                source = {"id": f"{resource.name}#{kind}@{version[:12]}", "text": passage.strip(),
                          "method": "section_lookup"}
                activity.update(status="references_validated", references=[source["id"]])
                finding["rag_sources"] = [source]
                break
        except (OSError, UnicodeError) as exc:
            activity.update(status="failed", warning=type(exc).__name__)
    activity["duration_ms"] = (perf_counter() - start) * 1000
    return activity


def remediation_query(finding: dict) -> str:
    """A sanitized, structured query: no request values, bodies, identities or URLs."""
    mismatch = str(finding.get("observed_mismatch") or "").split(":")[0].replace("_", " ")
    status = (finding.get("observed_behaviour") or {}).get("http_status")
    intents = " ".join(str(i).split(".")[-1].replace("_", " ") for i in finding.get("scenario_intents") or [])
    return (f"{finding.get('interpretation', '').replace('_', ' ')} {finding.get('finding_type', '').replace('_', ' ')} "
            f"{mismatch} HTTP {status or ''} {intents} remediation expected behaviour").strip()


async def semantic_guidance(finding: dict, service, cache: dict) -> dict | None:
    """Central RAG retrieval for one observation; ``None`` when it should fall back."""
    query = remediation_query(finding)
    if query in cache:
        outcome = cache[query]
        reused = True
    else:
        outcome = await service.retrieve(query, purpose="remediation", top_k=3)
        cache[query] = outcome
        reused = False
    if outcome.status != "retrieved":
        return {"activity": outcome.activity(stage="triage", include_passages=False, finding_id=finding["finding_id"],
                                             method_label=outcome.method), "sources": []}
    sources = [{**chunk.reference(500), "text": chunk.text.split("\n\n", 1)[-1][:800],
                "method": _METHOD_LABELS.get(outcome.method, outcome.method)} for chunk in outcome.chunks]
    activity = outcome.activity(stage="triage", include_passages=False, finding_id=finding["finding_id"])
    activity.update(method=_METHOD_LABELS.get(outcome.method, outcome.method), retrieval_method=outcome.method,
                    references=[source["id"] for source in sources], reused_context=reused,
                    cache_hit=True if reused else outcome.cache_hit)
    return {"activity": activity, "sources": sources}


async def review_run(run_id, user_id, *, analysis_job_id=None):
    run = await run_repository.get_by_id(ObjectId(run_id), ObjectId(user_id))
    if not run:
        raise ValueError("No matching assessment for this owner")
    results = await result_repository.all_by_run(run.id)
    observations = classify_results(results, user_id=str(user_id), session_id=run.config.session_id, run_id=str(run.id))
    collection = get_collection("assessment_findings")
    settings = get_settings()
    enabled = settings.rag_enabled
    service = None
    if enabled:
        from app.rag.service import get_rag_service
        service = get_rag_service()
    section_cache: dict[str, tuple] = {}
    retrieval_cache: dict = {}
    for observation in observations:
        activities = []
        if observation["interpretation"] == "confirmed_contract_violation":
            activities.append({"stage": "triage", "method": "contract_lookup", "purpose": "contract_interpretation",
                               "status": "references_validated", "references": [observation["contract_constraint_reference"]],
                               "cache_hit": None, "duration_ms": 0.0})
        semantic = await semantic_guidance(observation, service, retrieval_cache) if service is not None else None
        if semantic and semantic["sources"]:
            observation["rag_sources"] = semantic["sources"]
            activity = semantic["activity"]
        else:
            # Deterministic fallback: never presented as semantic retrieval.
            kind = observation["finding_type"]
            if kind in section_cache:
                previous, sources = section_cache[kind]
                observation["rag_sources"] = sources
                activity = {**previous, "cache_hit": True, "sources_queried": [], "duration_ms": 0.0}
            else:
                activity = review_guidance(observation, enabled)
                if enabled and activity["status"] == "references_validated":
                    activity["cache_hit"] = False
                    section_cache[kind] = (activity, observation["rag_sources"])
            if semantic:
                activity["fallback_from"] = semantic["activity"].get("retrieval_method") or semantic["activity"].get("method")
                activity["fallback_reason"] = semantic["activity"].get("status")
        activities.append(activity)
        observation["retrieval_activity"] = activity
        observation["knowledge_activity"] = activities
        refs = activity.get("references") or []
        observation["recommendation_detail"] = {
            "recommendation_id": "rec-" + observation["finding_id"],
            "related_finding_ids": [observation["finding_id"]],
            "summary": observation["recommendation"],
            "technical_guidance": observation["rag_sources"][0]["text"] if refs and observation["rag_sources"] else observation["remediation"],
            "applicability": observation["interpretation"],
            "priority": "review",
            "supporting_reference_ids": refs,
            "knowledge_method": activity.get("method"),
            "limitations": "Retrieved knowledge supports remediation guidance; it is not evidence of a defect. "
                           + observation["confidence_reason"],
        }
        await _persist(collection, run, user_id, observation)

    # Mark deterministic evidence review completed separately from AI analysis
    run_filter_base = {"_id": run.id, "user_id": user_id}
    if analysis_job_id is not None:
        run_filter_base.update(analysis_job_id=analysis_job_id)
    await get_collection("test_runs").update_one(
        run_filter_base,
        {"$set": {"evidence_review_status": "completed"}},
    )

    stats = {"calls": 0, "explained": 0, "failed_calls": 0, "error": None}
    run_ids = [str(run.id), run.id]
    owner_ids = [str(user_id), ObjectId(user_id)]
    await collection.update_many(
        {"run_id": {"$in": run_ids}, "user_id": {"$in": owner_ids},
         "interpretation": "environment_error", "ai_explanation": None},
        {"$set": {"ai_explanation_status": "not_required", "ai_explanation_error": None}},
    )
    if settings.ai_enabled and settings.ai_triage_enabled:
        from app.analyzer.explanations import explain_findings
        try:
            stats = await explain_findings(run, user_id, collection, service)
        except Exception as exc:
            stats.update(failed_calls=1, error=getattr(exc, "code", None) or type(exc).__name__)
    elif not settings.ai_enabled or not settings.ai_triage_enabled:
        await collection.update_many(
            {"run_id": {"$in": run_ids}, "user_id": {"$in": owner_ids},
             "ai_explanation": None, "interpretation": {"$nin": ["environment_error"]}},
            {"$set": {"ai_explanation_status": "disabled", "ai_explanation_error": None}},
        )

    findings = await collection.find(
        {"run_id": {"$in": [str(run.id), run.id]}, "user_id": {"$in": [str(user_id), ObjectId(user_id)]}},
        {"_id": 0},
    ).to_list(length=10000)

    # Run aggregate AI interpretation (prioritized, works for all-passing & standalone runs too)
    from app.analyzer.run_analysis import generate_and_persist_run_analysis
    from app.analyzer.explanations import _owned_fixture_values

    revision = str(analysis_job_id or getattr(run, "analysis_revision", None) or f"rev-{run.id}")
    try:
        fixtures = await _owned_fixture_values(run, user_id) or ()
    except Exception:
        fixtures = ()
    run_analysis_doc = await generate_and_persist_run_analysis(
        run,
        user_id,
        findings=findings,
        analysis_revision=revision,
        fixtures=fixtures,
    )
    ai_run_status = run_analysis_doc.get("analysis_status", "disabled")

    eligible = [f for f in findings if f.get("interpretation") != "environment_error"]
    explained = sum(bool(f.get("ai_explanation")) for f in eligible)
    if not eligible:
        analysis_status = ai_run_status if settings.ai_enabled else "completed"
    elif not settings.ai_enabled:
        analysis_status = "disabled"
    elif ai_run_status == "completed" and (not settings.ai_triage_enabled or explained == len(eligible)):
        analysis_status = "completed"
    elif stats["error"] == "budget_exhausted" or ai_run_status == "budget_exhausted":
        analysis_status = "partially_completed" if (explained or ai_run_status == "completed") else "budget_exhausted"
    elif stats["error"] == "provider_unavailable" or ai_run_status == "provider_unavailable":
        analysis_status = "partially_completed" if (explained or ai_run_status == "completed") else "provider_unavailable"
    elif stats["failed_calls"] or ai_run_status == "failed":
        analysis_status = "partially_completed" if (explained or ai_run_status == "completed") else "failed"
    else:
        analysis_status = "partially_completed"

    from datetime import UTC, datetime
    run_filter = {"_id": run.id, "user_id": user_id}
    if analysis_job_id is not None:
        run_filter.update(analysis_job_id=analysis_job_id, analysis_status="running")
    await get_collection("test_runs").update_one(run_filter, {"$set": {
        "analysis_status": analysis_status,
        "evidence_review_status": "completed",
        "ai_analysis_status": ai_run_status,
        "analysis_revision": revision,
        "analysis_total": len(eligible),
        "analysis_completed": explained,
        "analysis_error_count": stats["failed_calls"] + (1 if run_analysis_doc.get("error_code") else 0),
        "analysis_error": stats["error"] or run_analysis_doc.get("error_code"),
        "analysis_completed_at": datetime.now(UTC),
    }})
    return findings


async def _persist(collection, run, user_id, observation: dict) -> None:
    """Upsert by stable finding ID without overwriting reviewer decisions."""
    key = {"run_id": {"$in": [str(run.id), run.id]},
           "user_id": {"$in": [str(user_id), ObjectId(user_id)]}, "finding_id": observation["finding_id"]}
    editable = {**key, "$or": [{"review_state": "unreviewed"},
                               {"review_state": {"$exists": False}, "confirmation_status": {"$nin": ["confirmed", "dismissed"]}}]}
    fields = {k: v for k, v in observation.items() if k not in {"created_at", "evidence_result_ids", "supporting_case_ids"}}
    existing = await collection.find_one(key, {"_id": 1})
    if existing:
        await collection.update_one(editable, {"$set": fields, "$addToSet": {
            "evidence_result_ids": {"$each": observation["evidence_result_ids"]},
            "supporting_case_ids": {"$each": observation["supporting_case_ids"]}}})
        # Reviewed findings still accumulate new supporting evidence, never a new verdict.
        await collection.update_one({**key, "review_state": "reviewed"}, {"$addToSet": {
            "evidence_result_ids": {"$each": observation["evidence_result_ids"]}}})
    else:
        await collection.update_one(key, {"$setOnInsert": observation}, upsert=True)


async def manual_review(run_id, user_id, analysis_job_id=None):
    import asyncio

    collection = get_collection("test_runs")
    key = {"_id": run_id, "user_id": user_id}
    from datetime import UTC, datetime

    heartbeat_task = None
    try:
        if analysis_job_id is not None:
            from app.job_recovery import heartbeat, utcnow

            claimed = await collection.update_one(
                {"_id": run_id, "user_id": user_id, "analysis_job_id": analysis_job_id,
                 "analysis_status": {"$in": ["pending", "running"]}},
                {"$set": {"analysis_status": "running", "analysis_heartbeat": utcnow()}},
            )
            if not claimed.matched_count:
                return
            key.update(analysis_job_id=analysis_job_id, analysis_status="running")
            heartbeat_task = asyncio.create_task(heartbeat(collection, key, "analysis_heartbeat", asyncio.current_task()))
        if analysis_job_id is None:
            await review_run(run_id, user_id)
        else:
            await review_run(run_id, user_id, analysis_job_id=analysis_job_id)
        return
    except asyncio.CancelledError:
        await collection.update_one(key, {"$set": {"analysis_status": "failed", "analysis_error": "cancelled",
                                                     "analysis_error_count": 1, "analysis_completed_at": datetime.now(UTC)}})
        raise
    except Exception as exc:
        fields = {"analysis_status": "failed", "analysis_error": type(exc).__name__, "analysis_error_count": 1}
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
    fields["analysis_completed_at"] = datetime.now(UTC)
    await collection.update_one(key, {"$set": fields})
