from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any

from openai import APIStatusError, AsyncOpenAI

from app.providers.base import ExtractorError, provider_error_message
from app.schema import (
    CONFIDENCE_KEY,
    CONFIDENCE_PROMPT,
    EVIDENCE_KEY,
    EVIDENCE_PROMPT,
    FieldDef,
    build_confidence_subschema,
    build_evidence_subschema,
)

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "gpt-4o-mini"
_DEFAULT_BASE_URL = "https://api.openai.com/v1"
_TIMEOUT_S = 60.0


def _build_openai_schema(
    schema: list[FieldDef],
    *,
    include_evidence: bool = False,
    include_confidence: bool = False,
) -> dict[str, Any]:
    """Build an OpenAI strict-mode JSON schema mirroring the field schema."""
    properties: dict[str, dict] = {}
    for f in schema:
        if f.type == "string":
            properties[f.name] = {"type": ["string", "null"]}
        else:
            properties[f.name] = {
                "type": ["array", "null"],
                "items": {"type": "string"},
            }
    required = [f.name for f in schema]
    if include_evidence:
        properties[EVIDENCE_KEY] = build_evidence_subschema(schema, strict=True)
        required.append(EVIDENCE_KEY)
    if include_confidence:
        properties[CONFIDENCE_KEY] = build_confidence_subschema(schema, strict=True)
        required.append(CONFIDENCE_KEY)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


class OpenAIProvider:
    name = "openai"

    def __init__(self) -> None:
        self._model = os.environ.get("OPENAI_MODEL", _DEFAULT_MODEL)
        self._base_url = os.environ.get("OPENAI_BASE_URL", _DEFAULT_BASE_URL)
        self._api_key = os.environ.get("OPENAI_API_KEY")
        self._client: AsyncOpenAI | None = None

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            if not self._api_key:
                raise ExtractorError(
                    "openai is missing its service API key. Ask an administrator to configure it, "
                    "or upload again with another model."
                )
            self._client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url)
        return self._client

    async def extract(self, image_png: bytes, schema: list[FieldDef]) -> dict | None:
        client = self._get_client()
        image_b64 = base64.standard_b64encode(image_png).decode("ascii")
        json_schema = _build_openai_schema(schema, include_evidence=True, include_confidence=True)
        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(
                    model=self._model,
                    max_tokens=4096,
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": "ExtractedFields",
                            "schema": json_schema,
                            "strict": True,
                        },
                    },
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                                },
                                {
                                    "type": "text",
                                    "text": (
                                        "Extract the listed fields from this PDF page. "
                                        "Return null for any field not present on this page; "
                                        "do not invent or infer values that are not present."
                                        + EVIDENCE_PROMPT
                                        + CONFIDENCE_PROMPT
                                    ),
                                },
                            ],
                        }
                    ],
                ),
                timeout=_TIMEOUT_S,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("openai extract failed: %s", e)
            if isinstance(e, APIStatusError):
                raise ExtractorError(provider_error_message(self.name, e.status_code)) from None
            return None

        try:
            content = response.choices[0].message.content
            if not isinstance(content, str):
                return None
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                return parsed
            return None
        except Exception as e:  # noqa: BLE001
            logger.warning("openai response parse failed: %s", e)
            return None
