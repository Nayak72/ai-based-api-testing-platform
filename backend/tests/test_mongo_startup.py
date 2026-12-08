"""Startup verifies MongoDB connectivity without exposing connection secrets."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from pymongo.errors import ConfigurationError, OperationFailure, ServerSelectionTimeoutError


@pytest.mark.asyncio
async def test_connection_is_published_only_after_successful_ping(monkeypatch):
    from app.db import mongo

    ping = AsyncMock()
    database = object()
    client = MagicMock(admin=SimpleNamespace(command=ping))
    client.__getitem__.return_value = database
    monkeypatch.setattr(mongo, "get_settings", lambda: SimpleNamespace(mongodb_uri="mongodb://fixture", mongodb_db="fixture"))
    monkeypatch.setattr(mongo, "AsyncIOMotorClient", Mock(return_value=client))
    monkeypatch.setattr(mongo, "_client", None)
    monkeypatch.setattr(mongo, "_db", None)

    await mongo.connect_to_mongo()
    ping.assert_awaited_once_with("ping")
    assert mongo.get_database() is database
    await mongo.close_mongo_connection()
    client.close.assert_called_once()
    with pytest.raises(RuntimeError, match="not initialized"):
        mongo.get_database()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,phrase", [
    (ConfigurationError("private-credential"), "DNS/SRV"),
    (ServerSelectionTimeoutError("private-credential"), "unreachable"),
    (OperationFailure("private-credential"), "credentials"),
])
async def test_connection_failure_is_safe_and_does_not_leave_a_client(monkeypatch, failure, phrase):
    from app.db import mongo

    client = Mock(admin=SimpleNamespace(command=AsyncMock(side_effect=failure)))
    monkeypatch.setattr(mongo, "get_settings", lambda: SimpleNamespace(mongodb_uri="mongodb://private-credential@fixture", mongodb_db="fixture"))
    monkeypatch.setattr(mongo, "AsyncIOMotorClient", Mock(return_value=client))
    monkeypatch.setattr(mongo, "_client", None)
    monkeypatch.setattr(mongo, "_db", None)

    with pytest.raises(RuntimeError, match=phrase) as error:
        await mongo.connect_to_mongo()
    assert "private-credential" not in str(error.value)
    assert error.value.__suppress_context__
    client.close.assert_called_once()
    assert mongo._client is None and mongo._db is None
