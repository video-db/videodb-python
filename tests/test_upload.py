from types import SimpleNamespace

import requests

from videodb import _upload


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
