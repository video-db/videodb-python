from unittest.mock import MagicMock, patch

from videodb import editor


def _timeline(instructions):
    connection = MagicMock()
    connection.collection_id = "c-default"
    connection.get.return_value = instructions
    connection.post.return_value = {"stream_url": "s", "player_url": "p"}
    timeline = editor.Timeline(connection)
    return timeline, connection


def _generate_large(timeline, connection):
    with patch.object(editor, "MAX_PAYLOAD_SIZE", 1), \
            patch("videodb._upload.requests") as requests:
        timeline.generate_stream()
    return requests, connection.post.call_args.kwargs["data"]


def test_large_timeline_is_put_and_sent_by_upload_id():
    timeline, connection = _timeline({
        "upload_url": "https://s3/signed", "method": "PUT", "headers": {}, "upload_id": "local-1",
    })
    requests, body = _generate_large(timeline, connection)
    requests.put.assert_called_once()
    assert body == {"timeline_upload_id": "local-1"}


def test_large_timeline_on_a_legacy_server_is_sent_by_url():
    timeline, connection = _timeline({"upload_url": "https://gcs/signed"})
    requests, body = _generate_large(timeline, connection)
    requests.post.assert_called_once()
    assert body == {"timeline_url": "https://gcs/signed"}
