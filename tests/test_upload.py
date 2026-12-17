from unittest.mock import MagicMock, patch

import pytest

from videodb import _upload
from videodb.exceptions import VideodbError


def _connection(instructions):
    connection = MagicMock()
    connection.collection_id = "c-default"
    connection.get.return_value = instructions
    connection.post.return_value = {"id": "m-1"}
    return connection


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"video-bytes")
    return str(path)


@pytest.fixture
def http():
    with patch.object(_upload.requests, "put") as put, patch.object(_upload.requests, "post") as post:
        yield put, post


def test_file_upload_advertises_methods(video, http):
    connection = _connection({"upload_url": "https://gcs/signed"})
    _upload.upload(connection, file_path=video)
    assert connection.get.call_args.kwargs["headers"] == {"X-Upload-Methods": "PUT, POST"}


def test_legacy_answer_posts_form_and_registers_url(video, http):
    put, post = http
    connection = _connection({"upload_url": "https://gcs/signed"})
    _upload.upload(connection, file_path=video)
    put.assert_not_called()
    assert post.call_args.args == ("https://gcs/signed",)
    assert post.call_args.kwargs["files"]["file"][0] == "clip"
    assert connection.post.call_args.kwargs["data"]["url"] == "https://gcs/signed"
    assert "upload_id" not in connection.post.call_args.kwargs["data"]


def test_put_answer_puts_bytes_and_registers_upload_id(video, http):
    put, post = http
    connection = _connection({
        "upload_url": "https://s3/signed", "method": "PUT",
        "headers": {"Content-Type": "application/octet-stream"}, "upload_id": "local-1",
    })
    _upload.upload(connection, file_path=video)
    post.assert_not_called()
    assert put.call_args.args == ("https://s3/signed",)
    assert put.call_args.kwargs["headers"] == {"Content-Type": "application/octet-stream"}
    data = connection.post.call_args.kwargs["data"]
    assert data["upload_id"] == "local-1"
    assert "url" not in data


def test_post_answer_sends_signed_fields(video, http):
    _, post = http
    connection = _connection({
        "upload_url": "https://s3/bucket", "method": "POST",
        "fields": {"key": "local_upload/u/local-1", "policy": "p"}, "upload_id": "local-1",
    })
    _upload.upload(connection, file_path=video)
    assert post.call_args.kwargs["data"] == {"key": "local_upload/u/local-1", "policy": "p"}


def test_unknown_method_is_refused(video, http):
    connection = _connection({"upload_url": "https://x", "method": "PATCH"})
    with pytest.raises(VideodbError):
        _upload.upload(connection, file_path=video)
    connection.post.assert_not_called()


def test_failed_write_does_not_register(video, http):
    put, _ = http
    put.return_value.raise_for_status.side_effect = _upload.requests.HTTPError("403")
    connection = _connection({"upload_url": "https://s3/signed", "method": "PUT", "upload_id": "local-1"})
    with pytest.raises(VideodbError):
        _upload.upload(connection, file_path=video)
    connection.post.assert_not_called()


def test_url_upload_is_unchanged(http):
    put, post = http
    connection = _connection({})
    _upload.upload(connection, url="https://example.com/a.mp4")
    connection.get.assert_not_called()
    put.assert_not_called()
    post.assert_not_called()
    assert connection.post.call_args.kwargs["data"]["url"] == "https://example.com/a.mp4"


def test_upload_bytes_keeps_legacy_contract(http):
    _, post = http
    connection = _connection({"upload_url": "https://gcs/signed"})
    assert _upload.upload_bytes(connection, "{}", "timeline_data.json", "application/json") == "https://gcs/signed"
    assert connection.get.call_args.kwargs["headers"] is None
    assert post.call_args.kwargs["files"]["file"] == ("timeline_data.json", "{}", "application/json")


def test_upload_content_follows_put_and_returns_upload_id(http):
    put, post = http
    connection = _connection({
        "upload_url": "https://s3/signed", "method": "PUT", "headers": {}, "upload_id": "local-1",
    })
    ref = _upload.upload_content(connection, '{"tracks": []}', "timeline_data.json", "application/json")
    assert connection.get.call_args.kwargs["headers"] == {"X-Upload-Methods": "PUT, POST"}
    post.assert_not_called()
    assert put.call_args.args == ("https://s3/signed",)
    assert put.call_args.kwargs["data"] == b'{"tracks": []}'
    assert ref == {"upload_id": "local-1"}


def test_upload_content_on_a_legacy_server_posts_and_returns_url(http):
    put, post = http
    connection = _connection({"upload_url": "https://gcs/signed"})
    ref = _upload.upload_content(connection, "{}", "timeline_data.json", "application/json")
    put.assert_not_called()
    assert post.call_args.args == ("https://gcs/signed",)
    assert ref == {"url": "https://gcs/signed"}


def test_upload_bytes_stays_on_the_form_post_link(http):
    # LUTs and long prompts are sent back as URLs, so they must not get a write-only S3 link.
    connection = _connection({"upload_url": "https://gcs/signed"})
    _upload.upload_bytes(connection, "x", "lut.cube")
    assert connection.get.call_args.kwargs["headers"] is None
