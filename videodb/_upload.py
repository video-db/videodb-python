import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Union
from urllib.parse import urlparse

import requests


from videodb._constants import (
    ApiPath,
)

from videodb.exceptions import (
    VideodbError,
)


# Upload methods this SDK can follow, advertised when asking for upload instructions.
UPLOAD_METHODS = "PUT, POST, MULTIPART"
# How this SDK sends parts. The server decides part size, part count and links per call.
PARALLEL_PARTS = 4
PART_RETRIES = 5
PART_TIMEOUT = (30, 300)
LINK_REFRESH_MARGIN = timedelta(minutes=2)


def _is_url(path: str) -> bool:
    parsed = urlparse(path)
    return all([parsed.scheme in ("http", "https"), parsed.netloc])


def _upload_instructions(_connection, name, collection_id, methods=None, size=None) -> dict:
    """Ask VideoDB where and how to send a file.

    Without ``methods`` the server answers with a bare ``upload_url`` for a form POST.
    With ``methods`` it may also return ``method``, ``headers``, ``fields`` and an ``upload_id``.
    With ``size`` (bytes) a big file may get ``method: MULTIPART`` with part links.
    """
    params = {"name": name}
    if size is not None:
        params["size"] = size
    return _connection.get(
        path=f"{ApiPath.collection}/{collection_id}/{ApiPath.upload_url}",
        params=params,
        headers={"X-Upload-Methods": methods} if methods else None,
    )


class _PartLinks:
    """Part links from the server, refreshed in batches when missing, expiring or refused."""

    def __init__(self, _connection, instructions: dict):
        self._connection = _connection
        self._upload_id = instructions["upload_id"]
        self._count = instructions["part_count"]
        self._links = {}
        self._lock = threading.Lock()
        self._add(instructions.get("parts") or [])

    def get(self, number: int, stale: Optional[str] = None) -> str:
        with self._lock:
            link = self._links.get(number)
            if link is None or link["url"] == stale or link["expires_at"] - LINK_REFRESH_MARGIN <= _now():
                wanted = [number] + [
                    n for n in range(number + 1, self._count + 1) if n not in self._links
                ][: self._batch - 1]
                data = self._connection.post(
                    path=f"{ApiPath.upload}/{self._upload_id}/{ApiPath.parts}",
                    data={"part_numbers": wanted},
                )
                self._add(data.get("parts") or [])
            return self._links[number]["url"]

    def _add(self, parts):
        self._batch = max(getattr(self, "_batch", 1), len(parts))
        for part in parts:
            self._links[part["part_number"]] = {
                "url": part["url"],
                "expires_at": _parse_time(part.get("expires_at")),
            }


def _now():
    return datetime.now(timezone.utc)


def _parse_time(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return _now() + timedelta(minutes=10)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _put_part(links: _PartLinks, number: int, read: Callable[[], bytes]) -> None:
    """PUT one part, retrying network errors and 5xx, with a fresh link when one is refused."""
    body = read()
    url, last_error = None, None
    for attempt in range(PART_RETRIES):
        url = links.get(number, stale=url if last_error == 403 else None)
        try:
            # A stream, not bytes: the socket timeout then covers each block, not the whole part.
            response = requests.put(url, data=io.BytesIO(body), timeout=PART_TIMEOUT)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_error = e
        else:
            if response.ok:
                return
            if response.status_code != 403 and response.status_code < 500 and response.status_code != 429:
                response.raise_for_status()
            last_error = response.status_code
        if last_error != 403:
            time.sleep(min(2**attempt, 30))
    raise VideodbError(f"Part {number} failed after {PART_RETRIES} attempts: {last_error}")


def _send_multipart(_connection, instructions: dict, read_range: Callable[[int, int], bytes]) -> None:
    """Send every part as the server planned, then complete; cancel the upload on failure."""
    upload_id = instructions["upload_id"]
    part_size = instructions["part_size"]
    links = _PartLinks(_connection, instructions)
    numbers = range(1, instructions["part_count"] + 1)
    try:
        with ThreadPoolExecutor(PARALLEL_PARTS) as pool:
            futures = [
                pool.submit(_put_part, links, n,
                            lambda n=n: read_range((n - 1) * part_size, part_size))
                for n in numbers
            ]
            try:
                for future in futures:
                    future.result()
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
        _connection.post(path=f"{ApiPath.upload}/{upload_id}/{ApiPath.complete}")
    except BaseException:
        try:
            _connection.delete(path=f"{ApiPath.upload}/{upload_id}")
        except Exception:
            pass
        raise


def _file_range(file_path: str) -> Callable[[int, int], bytes]:
    def read(start: int, length: int) -> bytes:
        with open(file_path, "rb") as f:
            f.seek(start)
            return f.read(length)

    return read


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
    if isinstance(content, str):
        content = content.encode("utf-8")
    instructions = _upload_instructions(
        _connection, name, collection_id, methods=UPLOAD_METHODS, size=len(content)
    )
    try:
        if (instructions.get("method") or "").upper() == "MULTIPART":
            _send_multipart(_connection, instructions, lambda start, length: content[start:start + length])
        else:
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
            instructions = _upload_instructions(
                _connection, name, collection_id, methods=UPLOAD_METHODS,
                size=os.path.getsize(file_path),
            )
            if (instructions.get("method") or "").upper() == "MULTIPART":
                _send_multipart(_connection, instructions, _file_range(file_path))
            else:
                with open(file_path, "rb") as file:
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
