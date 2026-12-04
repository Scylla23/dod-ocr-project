from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.schema import FieldDef


class Provider(Protocol):
    name: str

    async def extract(self, image_png: bytes, schema: list["FieldDef"]) -> dict | None:
        """Return extracted fields, None on failure, or raise a safe ExtractorError."""
        ...


class ExtractorError(Exception):
    """Extraction failure with a message safe to show in the UI."""


def provider_error_message(provider: str, status: int | None = None) -> str:
    if status == 401:
        return (
            f"{provider} could not authenticate with its service API key. "
            "Ask an administrator to check the provider key, or upload again with another model."
        )
    return f"{provider} extraction failed. Retry the page or upload again with another model."
