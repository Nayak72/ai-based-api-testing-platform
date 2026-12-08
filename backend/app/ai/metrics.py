"""Aggregate durable, scope-filtered provider attempt records."""

async def provider_call_metrics_for_scope(scope: dict, stage: str, source: str) -> dict:
    """Aggregate durable attempt records, including failures and unresolved usage.

    Metrics are scoped to the supplied durable ledger identity and stage.
    """
    from app.db.mongo import get_collection

    attempts = completed = failed = retries = fallbacks = unresolved = unknown_usage = reserved = reported = known_usage = 0
    models = set()
    cursor = get_collection("ai_calls").find({**scope, "stage": stage},
        {"retry_count": 1, "fallback": 1, "status": 1, "actual_model": 1, "actual_provider": 1,
         "tokens_used": 1, "token_reservation": 1})
    async for call in cursor:
        attempts += 1
        completed += call.get("status") == "completed"
        failed += call.get("status") == "failed"
        unresolved += call.get("status") not in {"completed", "failed"}
        retries += (call.get("retry_count") or 0) > 0
        fallbacks += bool(call.get("fallback"))
        tokens = call.get("tokens_used")
        if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0:
            reported += tokens
            known_usage += 1
        else:
            unknown_usage += 1
            reservation = call.get("token_reservation")
            if isinstance(reservation, int) and not isinstance(reservation, bool) and reservation >= 0:
                reserved += reservation
        if call.get("actual_model"):
            models.add(f"{call.get('actual_provider')}/{call['actual_model']}")
    return {"provider_metrics_source": source, "provider_attempts": attempts,
            "completed_provider_calls": completed, "failed_provider_calls": failed,
            "unresolved_provider_calls": unresolved, "provider_retries": retries, "fallback_calls": fallbacks,
            # Keep historical aliases for consumers that used the initial V2.2 names.
            "provider_fallbacks": fallbacks, "provider_failed_attempts": failed,
            "ai_calls": completed, "actual_reported_tokens": reported if known_usage or not attempts else None,
            "unresolved_usage_attempts": unknown_usage, "unresolved_token_reservations": reserved,
            "tokens_total": None if unknown_usage else reported, "actual_models": sorted(models)}

