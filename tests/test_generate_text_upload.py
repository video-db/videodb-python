from unittest.mock import MagicMock, patch

from videodb.collection import Collection


def _generate(answer, prompt):
    connection = MagicMock()
    connection.collection_id = "c-1"
    connection.get.return_value = answer
    collection = Collection(connection, "c-1")
    with patch("videodb._upload.requests"):
        collection.generate_text(prompt)
    return connection.post.call_args.kwargs["data"]


def test_long_prompt_is_put_and_sent_by_upload_id():
    data = _generate({"upload_url": "https://s3/s", "method": "PUT", "headers": {}, "upload_id": "local-p"},
                     "x" * 2_000_000)
    assert data["prompt_upload_id"] == "local-p"
    assert "prompt" not in data and "prompt_url" not in data


def test_long_prompt_on_a_legacy_server_is_sent_by_url():
    data = _generate({"upload_url": "https://gcs/s"}, "x" * 2_000_000)
    assert data["prompt_url"] == "https://gcs/s"
    assert "prompt" not in data


def test_short_prompt_is_sent_inline():
    data = _generate({}, "hello")
    assert data["prompt"] == "hello"
