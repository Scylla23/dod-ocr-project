from pathlib import Path
from unittest.mock import patch

import pytest
from anthropic import AsyncAnthropic
from httpx import AsyncClient, MockTransport, Response
from openai import AsyncOpenAI

from app import session_store
from app.providers import PROVIDERS

FIXTURE = Path(__file__).parent / "fixtures" / "EC_1105-2-2.pdf"


@pytest.fixture(autouse=True)
def reset_store():
    session_store.store.clear()
    yield
    session_store.store.clear()


@pytest.fixture
def fake_extract():
    async def _fake(image: bytes, schema, *, provider_name=None, provider=None):
        return {f.name: None for f in schema} | {
            "title": "Test Doc",
            "document_number": "EC 1105-2-2",
            "references": ["AR 1-1"],
        }
    with patch("app.routes.extractor.extract_page", side_effect=_fake):
        yield


def _upload(client, provider=None):
    return client.post(
        "/upload",
        files={"file": ("sample.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"provider": provider} if provider else None,
    )


def test_upload_rejects_non_pdf(client):
    r = client.post("/upload", files={"file": ("x.txt", b"hello", "text/plain")})
    assert r.status_code == 400


def test_upload_rejects_empty(client):
    r = client.post("/upload", files={"file": ("x.pdf", b"", "application/pdf")})
    assert r.status_code == 400


def test_upload_rejects_corrupt(client):
    r = client.post("/upload", files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 400


def test_upload_returns_session(client, fake_extract):
    r = _upload(client)
    assert r.status_code == 200
    body = r.json()
    assert body["page_count"] == 1
    assert body["values"]["title"] == "Test Doc"
    assert body["values"]["document_number"] == "EC 1105-2-2"
    assert body["values"]["references"] == ["AR 1-1"]
    assert body["original_extracted"]["title"] == "Test Doc"


def test_upload_records_extraction_errors(client):
    async def _fail(image, schema, *, provider_name=None, provider=None):
        return None
    with patch("app.routes.extractor.extract_page", side_effect=_fail):
        r = _upload(client)
    assert r.json()["extraction_errors"] == [1]
    assert r.json()["values"]["title"] == ""


@pytest.mark.parametrize(
    ("provider", "sdk", "error"),
    [
        ("anthropic", AsyncAnthropic, {"type": "authentication_error"}),
        ("openai", AsyncOpenAI, {"code": "invalid_api_key", "type": "invalid_request_error"}),
    ],
)
def test_extraction_reports_invalid_service_key(client, provider, sdk, error):
    def reject_key(request):
        return Response(401, json={"error": {**error, "message": "synthetic private detail"}})

    sdk_client = sdk(
        api_key="synthetic-test-key",
        http_client=AsyncClient(transport=MockTransport(reject_key)),
    )
    with patch.object(PROVIDERS[provider], "_get_client", return_value=sdk_client):
        upload = _upload(client, provider=provider)
        assert upload.status_code == 200
        session = upload.json()
        assert session["extraction_errors"] == [1]
        assert session["values"]["title"] == ""
        sid = session["session_id"]
        assert client.get(f"/sessions/{sid}/pdf").status_code == 200
        retry = client.get(f"/sessions/{sid}/extract-page/stream", params={"page": 1})
        non_streaming_retry = client.post(f"/sessions/{sid}/extract-page", json={"page": 1})

    assert retry.status_code == 200
    assert "event: error" in retry.text
    assert "event: done" not in retry.text
    assert non_streaming_retry.status_code == 502
    message = session["extraction_error_message"]
    assert provider in message.lower()
    assert "API key" in message
    assert "administrator" in message
    assert message in retry.text
    assert message == non_streaming_retry.json()["detail"]
    assert "synthetic private detail" not in upload.text + retry.text + non_streaming_retry.text


def test_get_pdf_returns_bytes(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.get(f"/sessions/{sid}/pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


def test_patch_set_scalar(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.patch(
        f"/sessions/{sid}/values",
        json={"op": "set", "field": "title", "value": "Manual"},
    )
    assert r.status_code == 200
    assert r.json()["value"] == "Manual"


def test_patch_revert_returns_to_original(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    client.patch(f"/sessions/{sid}/values",
                 json={"op": "set", "field": "title", "value": "Manual"})
    r = client.patch(f"/sessions/{sid}/values",
                     json={"op": "revert", "field": "title"})
    assert r.json()["value"] == "Test Doc"


def test_add_custom_field(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.post(f"/sessions/{sid}/fields", json={"name": "keywords"})
    assert r.status_code == 200
    names = [f["name"] for f in r.json()["schema"]]
    assert "keywords" in names


def test_add_duplicate_field_returns_409(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.post(f"/sessions/{sid}/fields", json={"name": "title"})
    assert r.status_code == 409


def test_delete_removable_field(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.delete(f"/sessions/{sid}/fields/references")
    assert r.status_code == 200
    assert "references" not in [f["name"] for f in r.json()["schema"]]


def test_delete_non_removable_field_400(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.delete(f"/sessions/{sid}/fields/title")
    assert r.status_code == 400


def test_extract_page_re_merge_only_fills_empty_scalars(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    # Manually clear title, then re-extract — should refill from extractor.
    client.patch(f"/sessions/{sid}/values",
                 json={"op": "set", "field": "title", "value": ""})
    r = client.post(f"/sessions/{sid}/extract-page", json={"page": 1})
    assert r.json()["values"]["title"] == "Test Doc"


def test_extract_page_does_not_overwrite_user_scalar(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    client.patch(f"/sessions/{sid}/values",
                 json={"op": "set", "field": "title", "value": "Mine"})
    r = client.post(f"/sessions/{sid}/extract-page", json={"page": 1})
    assert r.json()["values"]["title"] == "Mine"


def test_unknown_session_404(client):
    r = client.get("/sessions/nope/pdf")
    assert r.status_code == 404


def test_upload_rejects_oversize_via_content_length(client):
    # 50MB + 1 byte; content-length will be set automatically by httpx
    big = b"%PDF-1.4\n" + b"\x00" * (50 * 1024 * 1024)
    r = client.post("/upload", files={"file": ("big.pdf", big, "application/pdf")})
    assert r.status_code == 413


def test_extract_page_502_on_failure(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    async def _fail(image, schema, *, provider_name=None, provider=None):
        return None
    with patch("app.routes.extractor.extract_page", side_effect=_fail):
        r = client.post(f"/sessions/{sid}/extract-page", json={"page": 1})
    assert r.status_code == 502


def test_text_length_endpoint(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.get(f"/sessions/{sid}/page/1/text-length")
    assert r.status_code == 200
    assert r.json()["length"] > 100


def test_text_length_out_of_range(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.get(f"/sessions/{sid}/page/99/text-length")
    assert r.status_code == 400


def test_patch_invalid_op_returns_400(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    # set on a list field is rejected by apply_op
    r = client.patch(
        f"/sessions/{sid}/values",
        json={"op": "set", "field": "references", "value": "X"},
    )
    assert r.status_code == 400


def test_add_field_invalid_name_returns_400(client, fake_extract):
    sid = _upload(client).json()["session_id"]
    r = client.post(f"/sessions/{sid}/fields", json={"name": "bad name!"})
    assert r.status_code == 400


def test_providers_endpoint(client):
    r = client.get("/providers")
    assert r.status_code == 200
    body = r.json()
    assert "anthropic" in body["providers"]
    assert "openai" in body["providers"]
    assert body["default"] in ("anthropic", "openai")


def test_upload_with_unknown_provider_returns_400(client):
    r = client.post(
        "/upload",
        files={"file": ("x.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"provider": "bogus"},
    )
    assert r.status_code == 400


def test_upload_with_valid_provider_succeeds(client, fake_extract):
    r = client.post(
        "/upload",
        files={"file": ("x.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"provider": "openai"},
    )
    assert r.status_code == 200
    sid = r.json()["session_id"]
    # Ensure the upload succeeded and we have a valid session
    assert sid is not None


def test_extract_page_uses_session_provider(client, fake_extract):
    sid = client.post(
        "/upload",
        files={"file": ("x.pdf", FIXTURE.read_bytes(), "application/pdf")},
        data={"provider": "openai"},
    ).json()["session_id"]
    # Clear title, then re-extract — should still use the patched extract_page (provider-agnostic mock)
    client.patch(f"/sessions/{sid}/values", json={"op": "set", "field": "title", "value": ""})
    r = client.post(f"/sessions/{sid}/extract-page", json={"page": 1})
    assert r.status_code == 200
    assert r.json()["values"]["title"] == "Test Doc"


def test_serialize_session_includes_confidences(client, fake_extract):
    r = _upload(client)
    body = r.json()
    assert "confidences" in body
    assert isinstance(body["confidences"], dict)
    # All schema fields present in confidences map
    for f in body["schema"]:
        assert f["name"] in body["confidences"]


def test_demo_session_has_hardcoded_confidences(client):
    r = client.post("/demo/session")
    assert r.status_code == 200
    body = r.json()
    confs = body["confidences"]
    assert confs["title"] == 0.98
    assert confs["document_type"] == 0.95
    assert confs["document_number"] == 0.97
    assert confs["effective_date"] == 0.92
    assert confs["summary"] == 0.78


def test_extract_page_with_unknown_provider_400(client, fake_extract):
    sid = client.post(
        "/upload",
        files={"file": ("x.pdf", FIXTURE.read_bytes(), "application/pdf")},
    ).json()["session_id"]
    r = client.post(
        f"/sessions/{sid}/extract-page",
        json={"page": 1, "provider": "bogus"},
    )
    assert r.status_code == 400
