import os
from typing import Optional, Union
from urllib.parse import urlparse

import requests


from videodb._constants import (
    ApiPath,
)

from videodb.exceptions import (
    VideodbError,
)


# Upload methods this SDK can follow, advertised when asking for upload instructions.
UPLOAD_METHODS = "PUT, POST"


def _is_url(path: str) -> bool:
    parsed = urlparse(path)
    return all([parsed.scheme in ("http", "https"), parsed.netloc])


def _upload_instructions(_connection, name, collection_id, methods=None) -> dict:
    """Ask VideoDB where and how to send a file.

    Without ``methods`` the server answers with a bare ``upload_url`` for a form POST.
    With ``methods`` it may also return ``method``, ``headers``, ``fields`` and an ``upload_id``.
    """
    return _connection.get(
        path=f"{ApiPath.collection}/{collection_id}/{ApiPath.upload_url}",
        params={"name": name},
        headers={"X-Upload-Methods": methods} if methods else None,
    )


def _send(instructions: dict, name: str, content, content_type: str) -> None:
    """Send the file exactly as the instructions say."""
    method = (instructions.get("method") or "POST").upper()
    url = instructions.get("upload_url")
    if method == "PUT":
        response = requests.put(url, data=content, headers=instructions.get("headers") or {})
    elif method == "POST":
        files = {"file": (name, content, content_type)}
        response = requests.post(url, data=instructions.get("fields") or {}, files=files)
    else:
        raise VideodbError(f"Unsupported upload method: {method}")
    response.raise_for_status()


def upload_bytes(
    _connection,
    content: Union[str, bytes],
    name: str,
    content_type: str = "application/octet-stream",
    collection_id: Optional[str] = None,
) -> str:
    """Upload in-memory content using a presigned upload URL and return the object URL."""
    collection_id = collection_id or _connection.collection_id
    instructions = _upload_instructions(_connection, name, collection_id)
    try:
        _send(instructions, name, content, content_type)
    except requests.exceptions.RequestException as e:
        raise VideodbError("Error while uploading content", cause=e)

    return instructions.get("upload_url")


def upload_content(
    _connection,
    content: Union[str, bytes],
    name: str,
    content_type: str = "application/octet-stream",
    collection_id: Optional[str] = None,
) -> dict:
    """Upload in-memory content as the server instructs and return how to refer to it.

    Advertises the methods this SDK can follow. Returns ``{"upload_id": ...}`` when the server
    gave one (its signed URL only writes, so it is never sent back), else ``{"url": ...}`` with
    the form-POST URL of a server that only knows that form.
    """
    collection_id = collection_id or _connection.collection_id
    instructions = _upload_instructions(_connection, name, collection_id, methods=UPLOAD_METHODS)
    if isinstance(content, str):
        content = content.encode("utf-8")
    try:
        _send(instructions, name, content, content_type)
    except requests.exceptions.RequestException as e:
        raise VideodbError("Error while uploading content", cause=e)
    upload_id = instructions.get("upload_id")
    return {"upload_id": upload_id} if upload_id else {"url": instructions.get("upload_url")}


def upload(
    _connection,
    source: Optional[str] = None,
    media_type: Optional[str] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    callback_url: Optional[str] = None,
    file_path: Optional[str] = None,
    url: Optional[str] = None,
    collection_id: Optional[str] = None,
) -> dict:
    """Upload a file or URL.

    :param _connection: Connection object for API calls
    :param str source: Local path or URL of the file to be uploaded
    :param str media_type: MediaType object (optional)
    :param str name: Name of the file (optional)
    :param str description: Description of the file (optional)
    :param str callback_url: URL to receive the callback (optional)
    :param str file_path: Path to the file to be uploaded
    :param str url: URL of the file to be uploaded
    :param str collection_id: ID of the collection to upload to (optional)
    :return: Dictionary containing upload response data
    :rtype: dict
    """
    collection_id = collection_id or _connection.collection_id

    if source and (file_path or url):
        raise VideodbError("source cannot be used with file_path or url")

    if source and not file_path and not url:
        if _is_url(source):
            url = source
        else:
            file_path = source
    if file_path and not url and _is_url(file_path):
        url = file_path
        file_path = None

    if not file_path and url and not _is_url(url) and os.path.exists(url):
        file_path = url
        url = None

    if not file_path and not url:
        raise VideodbError("Either file_path or url is required")
    if file_path and url:
        raise VideodbError("Only one of file_path or url is allowed")

    source_ref = {"url": url}
    if file_path:
        name = os.path.splitext(os.path.basename(file_path))[0] if not name else name
        try:
            with open(file_path, "rb") as file:
                instructions = _upload_instructions(
                    _connection, name, collection_id, methods=UPLOAD_METHODS
                )
                _send(instructions, name, file, "application/octet-stream")
        except FileNotFoundError as e:
            raise VideodbError("File not found", cause=e)
        except requests.exceptions.RequestException as e:
            raise VideodbError("Error while uploading file", cause=e)
        # Register by upload ID when the server gave one; never send the signed URL back then.
        upload_id = instructions.get("upload_id")
        source_ref = {"upload_id": upload_id} if upload_id else {"url": instructions.get("upload_url")}

    upload_data = _connection.post(
        path=f"{ApiPath.collection}/{collection_id}/{ApiPath.upload}",
        data={
            **source_ref,
            "name": name,
            "description": description,
            "callback_url": callback_url,
            "media_type": media_type,
        },
    )
    return upload_data
