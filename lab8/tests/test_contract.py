"""Contract tests: responses of the configured Telegram endpoint (mock or real) match the official contract.

The same schemas (lab8/contract/telegram-bot-api.yaml) are applied in both modes — this is what makes the
mock a faithful stand-in for the real service.
"""

from __future__ import annotations

import os
from pathlib import Path

import jsonschema
import pytest
import requests
import yaml
from conftest import MOCK, MODE, TG_BASE, mock_chat_id, secret

CONTRACT = yaml.safe_load((Path(__file__).resolve().parents[1] / "contract" / "telegram-bot-api.yaml").read_text())


def schema(name: str) -> dict:
    # Inline $refs to components for jsonschema.
    return {"$ref": f"#/components/schemas/{name}", "components": CONTRACT["components"]}


def call(method: str, payload: dict | None = None, token: str | None = None) -> requests.Response:
    return requests.post(
        f"{TG_BASE}/bot{token or secret('telegram_bot_token')}/{method}", json=payload or {}, timeout=30
    )


def test_get_me_matches_contract():
    response = call("getMe")
    assert response.status_code == 200
    jsonschema.validate(response.json(), schema("GetMeResponse"))
    assert response.json()["result"]["is_bot"] is True


def test_wrong_token_is_401_error_object():
    response = call("getMe", token="123456789:" + "x" * 35)
    assert response.status_code == 401
    jsonschema.validate(response.json(), schema("Error"))
    assert response.json()["description"] == "Unauthorized"


def test_send_message_to_unknown_chat_is_400_chat_not_found():
    response = call("sendMessage", {"chat_id": 1, "text": "contract test"})
    assert response.status_code == 400
    jsonschema.validate(response.json(), schema("Error"))
    assert "chat not found" in response.json()["description"]


def test_send_message_matches_contract():
    if MODE == "mock":
        chat_id = mock_chat_id()  # a chat exists only after the user wrote to the bot
        requests.post(
            f"{MOCK}/__mock/updates", json={"chat_id": chat_id, "text": "hello"}, timeout=10
        ).raise_for_status()
    else:
        chat_id = int(os.environ.get("TELEGRAM_TEST_CHAT_ID") or pytest.skip("TELEGRAM_TEST_CHAT_ID is not set"))
    response = call("sendMessage", {"chat_id": chat_id, "text": "StudyMate LR8: contract test"})
    assert response.status_code == 200, response.text
    jsonschema.validate(response.json(), schema("SendMessageResponse"))
    assert response.json()["result"]["chat"]["id"] == chat_id
