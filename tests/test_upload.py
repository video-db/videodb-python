from types import SimpleNamespace

import pytest
import requests

from videodb import _upload
from videodb.editor import Lut


def test_part_is_streamed_and_resent_in_full(monkeypatch):
    """A part sent as bytes must fit in the connect timeout, which fails on slow connections."""
    sent = []

    def put(url, data, timeout):
        assert not isinstance(data, (bytes, str))
        sent.append(data.read())
        if len(sent) == 1:
            raise requests.exceptions.ConnectionError("dropped")
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(_upload.requests, "put", put)
    monkeypatch.setattr(_upload.time, "sleep", lambda _: None)
    links = SimpleNamespace(get=lambda number, stale=None: "https://example.com/part")

    _upload._put_part(links, 1, lambda: b"part")

    assert sent == [b"part", b"part"]


def test_lut_upload_returns_a_url_and_generate_stream_uses_the_upload_id(monkeypatch, tmp_path):
    path = tmp_path / "grade.cube"
    path.write_text("LUT_3D_SIZE 2")
    ok = SimpleNamespace(raise_for_status=lambda: None)
    monkeypatch.setattr(_upload.requests, "put", lambda *args, **kwargs: ok)
    monkeypatch.setattr(_upload.requests, "post", lambda *args, **kwargs: ok)
    connection = SimpleNamespace(
        collection_id="default",
        get=lambda path, params, headers=None: (
            {"method": "PUT", "upload_url": "https://s3/f", "upload_id": "local-1"}
            if headers
            else {"upload_url": "https://gcs/f"}
        ),
    )

    lut = Lut(str(path))
    lut._upload(connection)
    assert lut.to_json() == {"upload_id": "local-1", "intensity": 1.0}

    with pytest.warns(DeprecationWarning, match="0.6.0"):
        assert lut.upload(connection) == "https://gcs/f"
    assert lut.to_json() == {"src": "https://gcs/f", "intensity": 1.0}
