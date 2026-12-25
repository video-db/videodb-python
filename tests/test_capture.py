"""Capture wire contracts and asynchronous lifecycle; no hardware/network access."""

import asyncio
import json
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from videodb.capture import (
    CaptureClient,
    CaptureCommandError,
    AudioChannel,
    VideoChannel,
)
from videodb.client import Connection


def run(function):
    def test(*args, **kwargs):
        return asyncio.run(function(*args, **kwargs))

    test.__name__ = function.__name__
    return test


def client(**options):
    with patch("videodb.capture.get_capture_binary_path", return_value="/mock/capture"):
        c = CaptureClient(**options)
    c._proc = SimpleNamespace(returncode=None, wait=AsyncMock(return_value=0))
    c._capabilities = {"managedDeferredRecording": True, "instantStart": True}
    c._ensure_process = AsyncMock()

    async def command(name, params=None, timeout=30):
        if name == "startRecording":
            return (
                {"recordingId": "r", "mode": "deferred"}
                if params.get("mode")
                else {
                    "sessionId": params["sessionId"],
                    "status": "recording",
                    "recordingId": "r",
                }
            )
        if name == "stopRecording":
            return {"recordingId": "r", "status": "ready"}
        return {}

    c._send_command = AsyncMock(side_effect=command)
    c._write_command = AsyncMock(return_value={})
    return c


def event(c, name, **payload):
    c._handle_event({"type": "event", "event": name, "payload": payload})


async def start(c, **options):
    return await c.start_recording(
        owner="alice",
        collection_id="coll",
        upload_token="initial",
        channels=[AudioChannel("mic:default", "Mic")],
        **options,
    )


@run
async def test_session_identity_payload_and_native_error_retry():
    c = client(client_token="token")
    video = VideoChannel("display:1", "Display")
    video.is_primary = True
    result = await c.start_session("s", [video], resolution="1080p")
    assert result["recordingId"] == "r"
    params = c._send_command.call_args.args[1]
    assert params["resolution"] == "1080p"
    assert params["primary_video_channel_id"] == "display:1"
    assert "live" not in params
    await c.stop_session()
    assert not c.is_capturing
    c._send_command.side_effect = CaptureCommandError({"code": "INSUFFICIENT_STORAGE"})
    with pytest.raises(CaptureCommandError) as error:
        await c.start_session("s2", [video])
    assert error.value.code == "INSUFFICIENT_STORAGE"
    assert not c.is_capturing
    assert "s2" not in c._pending_sessions
    c._send_command.side_effect = None
    c._send_command.return_value = {"sessionId": "s2", "status": "recording"}
    assert "recordingId" not in await c.start_session("s2", [video])


@run
async def test_managed_authorization_live_false_and_validation():
    c = client()
    assert (await start(c, live=False, resolution="720p"))["recordingId"] == "r"
    params = c._send_command.call_args.args[1]
    assert params == {
        "mode": "deferred",
        "owner": "alice",
        "collectionId": "coll",
        "uploadToken": "initial",
        "live": False,
        "resolution": "720p",
        "channels": [{"channel_id": "mic:default", "type": "audio"}],
    }
    with pytest.raises(RuntimeError, match="active"):
        await start(c)
    await c.stop_recording()
    assert not c.is_capturing
    for live in (True, 0, "false"):
        with pytest.raises(ValueError, match="live=False"):
            await start(c, live=live)
    c._capabilities = {}
    with pytest.raises(RuntimeError, match="does not support"):
        await start(c)


@run
async def test_capabilities_copy_and_optional_fields():
    c = client()
    c._capabilities = {"resolutions": ["720p"], "recordingNotices": False}
    caps = await c.get_capabilities()
    caps["resolutions"].append("1080p")
    assert c._capabilities["resolutions"] == ["720p"]
    assert caps["managedDeferredRecording"] is False
    assert "instantStart" not in caps


@run
async def test_track_ids_and_native_errors_and_channel_helpers():
    c = client()
    await c.pause_tracks(["display:1", "mic:default", "system_audio"])
    c._send_command.assert_awaited_with(
        "pauseTracks", {"tracks": ["display:1", "mic:default", "system_audio"]}
    )
    await AudioChannel("mic:default", "Mic", c).resume()
    c._send_command.assert_awaited_with("resumeTracks", {"tracks": ["mic"]})
    for invalid in ([], ["bad"], ["mic:"], ["a: b"], [1], "mic"):
        with pytest.raises(ValueError):
            await c.pause_tracks(invalid)
    c._send_command.side_effect = CaptureCommandError({"code": "TRACK_NOT_SELECTED"})
    with pytest.raises(CaptureCommandError) as error:
        await c.resume_tracks(["display:2"])
    assert error.value.code == "TRACK_NOT_SELECTED"


@run
async def test_events_forwarded_without_inventing_live_readiness():
    c = client()
    for name in (
        "recording-live",
        "meeting-detected",
        "meeting-ended",
        "recording-notice",
        "window-suspended",
    ):
        event(c, name, recordingId="r", arbitrary="preserved")
        received = await c._event_queue.get()
        assert received["event"] == name
        assert received["payload"]["arbitrary"] == "preserved"


@run
async def test_wait_before_after_completion_and_retrying():
    c = client()
    await start(c)
    wait = asyncio.create_task(c.wait_for_processing(recording_id="r", timeout=1))
    await asyncio.sleep(0)
    event(c, "processing-failed", recordingId="r", owner="alice", retrying=True)
    await asyncio.sleep(0)
    assert not wait.done()
    event(
        c,
        "processing-complete",
        recordingId="r",
        owner="alice",
        result={"videoId": "v"},
    )
    assert (await wait)["result"]["videoId"] == "v"
    assert (await c.wait_for_processing(recording_id="r"))["result"]["videoId"] == "v"
    assert "r" not in c._pending_recordings
    with pytest.raises(ValueError, match="Exactly one"):
        await c.wait_for_processing(recording_id="r", session_id="s")


@run
async def test_failure_and_timeout_preserve_recorder():
    c = client()
    await start(c)
    await c.stop_recording()
    with pytest.raises(asyncio.TimeoutError):
        await c.shutdown(wait_for_processing=True, timeout=0.01)
    assert c.initialized
    c._write_command.assert_not_called()
    event(
        c,
        "processing-failed",
        recordingId="r",
        owner="alice",
        errorCode="FAILED",
        retryable=True,
    )
    with pytest.raises(CaptureCommandError):
        await c.wait_for_processing(recording_id="r", timeout=0.1)
    await c.shutdown(wait_for_processing=False)
    assert not c.initialized


@run
async def test_default_shutdown_warns_and_stops_after_failed_delivery():
    c = client(client_token="token")
    event(c, "local-recording-ready", recordingId="bad", sessionId="s-bad")
    event(c, "local-recording-failed", recordingId="bad", sessionId="s-bad", error="x")
    with pytest.raises(CaptureCommandError):
        await c.shutdown(wait_for_processing=True)
    assert c.initialized
    event(c, "local-recording-ready", recordingId="good", sessionId="s-good")

    with pytest.warns(DeprecationWarning, match="0.6.0") as caught:
        closing = asyncio.ensure_future(c.shutdown())
        overlapping = asyncio.ensure_future(c.shutdown())
        await asyncio.sleep(0.01)
        # The failure of one recording does not end the wait for the other.
        c._write_command.assert_not_called()
        with pytest.raises(RuntimeError, match="in progress"):
            await c.shutdown(wait_for_processing=False)
        event(
            c, "processing-complete", recordingId="good", sessionId="s-good", result={}
        )
        await asyncio.gather(closing, overlapping)
    assert len(caught) == 1
    c._write_command.assert_awaited_once_with("shutdown", timeout=155)
    assert not c.initialized


@run
async def test_default_shutdown_never_raises():
    # A timeout alone does not ask for an error.
    c = client()
    await start(c)
    with pytest.warns(DeprecationWarning, match="timed out"):
        await c.shutdown(timeout=0.01)
    assert not c.initialized

    # Neither a stop nor a shutdown the recorder rejects reaches the caller.
    c = client(client_token="token")
    await c.start_session("s", [AudioChannel("mic:default", "Mic")])
    event(c, "processing-complete", recordingId="r", sessionId="s", result={})
    proc = c._proc
    proc.kill = Mock(side_effect=lambda: setattr(proc, "returncode", -9))
    c._send_command.side_effect = CaptureCommandError({"code": "INVALID_STATE"})
    c._write_command.side_effect = RuntimeError("gone")
    with pytest.warns(DeprecationWarning):
        await c.shutdown()
    proc.kill.assert_called_once()
    assert not c.initialized


@run
async def test_default_shutdown_does_not_wait_for_a_token_nobody_supplies():
    needed = {"recordingId": "r", "sessionId": "s"}
    with patch("videodb.capture.TOKEN_GRACE", 0.05):
        c = client(client_token="token")
        event(c, "recording-token-needed", **needed)
        with pytest.warns(DeprecationWarning, match="no recorder token"):
            await asyncio.wait_for(c.shutdown(), 2)
        assert not c.initialized

        # An app that relays the token itself still gets the full wait.
        c = client(client_token="token")
        event(c, "recording-token-needed", **needed)
        await c.relay_recording("r", "fresh")
        closing = asyncio.ensure_future(c.shutdown())
        await asyncio.sleep(0.15)
        assert not closing.done()
        event(c, "processing-complete", result={"videoId": "v"}, **needed)
        await closing

        # Asking to wait keeps waiting.
        c = client(client_token="token")
        event(c, "recording-token-needed", **needed)
        with pytest.raises(asyncio.TimeoutError):
            await c.shutdown(wait_for_processing=True, timeout=0.15)


@run
async def test_start_session_after_a_rejected_stop_and_while_active():
    c = client(client_token="token")
    mic = AudioChannel("mic:default", "Mic")
    await c.start_session("s", (mic,))  # any sequence, as in 0.5.4
    with pytest.raises(RuntimeError) as error:
        await c.start_session("s2", [mic])
    assert error.value.args[0]["code"] == "BUSY"

    reply = c._send_command.side_effect
    c._send_command.side_effect = CaptureCommandError({"code": "INVALID_TOKEN"})
    with pytest.raises(CaptureCommandError):
        await c.stop_session()
    c._send_command.side_effect = reply
    assert (await c.start_session("s2", [mic]))["sessionId"] == "s2"


@run
async def test_only_recorder_delivery_leaves_a_session_to_wait_for():
    for delivery in ("server", "none", "recorder", None):
        c = client(client_token="token")
        reply = {"sessionId": "s", "status": "recording"}
        if delivery:
            reply["delivery"] = delivery
        pending = asyncio.get_running_loop().create_future()

        async def command(name, params=None, timeout=30, **options):
            if name == "startRecording":
                assert timeout > 300  # the recorder's own limit for a start
                return await pending
            return {}

        c._send_command.side_effect = command
        starting = asyncio.ensure_future(
            c.start_session("s", [AudioChannel("mic:default", "Mic")])
        )
        waiting = asyncio.ensure_future(c.wait_for_processing(session_id="s"))
        await asyncio.sleep(0)
        event(c, "recording-started", **reply)
        pending.set_result(reply)
        assert await starting == reply

        if delivery in ("server", "none"):
            for wait in (waiting, c.wait_for_processing(session_id="s")):
                with pytest.raises(RuntimeError, match="Nothing to wait for"):
                    await asyncio.wait_for(wait, 1)
        else:
            await asyncio.sleep(0.01)
            assert not waiting.done()
            event(c, "processing-complete", recordingId="r", sessionId="s", result={})
            await waiting
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            await asyncio.wait_for(c.shutdown(), 1)
        assert not c.initialized


@run
async def test_stop_or_shutdown_during_a_slow_live_start():
    for finish in ("stop_session", "shutdown"):
        for started in (True, False, "failed"):
            if (finish, started) == ("stop_session", "failed"):
                continue
            c = client(client_token="token")
            pending = asyncio.get_running_loop().create_future()

            async def command(name, params=None, timeout=30, **options):
                if name == "startRecording":
                    return await pending
                if started == "failed":
                    # The start failed by itself, so the recorder has nothing to stop.
                    pending.set_exception(CaptureCommandError({"code": "TIMEOUT"}))
                    raise CaptureCommandError({"code": "INVALID_STATE"})
                if started:
                    pending.set_result({"sessionId": "s", "delivery": "none"})
                else:
                    pending.set_exception(
                        CaptureCommandError({"code": "CAPTURE_INTERRUPTED"})
                    )
                return {"status": "stopped"}

            c._send_command.side_effect = command
            starting = asyncio.ensure_future(
                c.start_session("s", [AudioChannel("mic:default", "Mic")])
            )
            await asyncio.sleep(0)
            options = {"wait_for_processing": True} if finish == "shutdown" else {}
            await asyncio.wait_for(getattr(c, finish)(**options), 1)
            await asyncio.gather(starting, return_exceptions=True)
            assert not c.is_capturing
            assert not c._pending_sessions
            assert [call.args[0] for call in c._send_command.call_args_list] == [
                "startRecording",
                "stopRecording",
            ]


def test_command_error_keeps_the_raw_result():
    result = {"code": "BUSY", "message": "Busy", "details": {"retryable": True}}
    error = CaptureCommandError(result)
    assert error.args[0] == result
    assert str(error) == str(RuntimeError(result))
    assert (error.code, error.reason, error.retryable) == ("BUSY", "Busy", True)
    assert CaptureCommandError(None).args == ("Unknown error",)


@run
async def test_shutdown_kills_a_recorder_that_never_acknowledges():
    c = client()
    proc = c._proc

    def kill():
        proc.returncode = -9

    proc.kill = Mock(side_effect=kill)
    c._write_command = AsyncMock(side_effect=asyncio.TimeoutError)
    with pytest.raises(asyncio.TimeoutError):
        await c.shutdown(wait_for_processing=False)
    proc.kill.assert_called_once()
    assert not c.initialized


def test_client_built_outside_the_loop_and_events_wait_for_start():
    c = (
        client()
    )  # no running loop here, as in `client = CaptureClient(); asyncio.run(main())`
    c._proc = None

    async def main():
        waiting = asyncio.ensure_future(c.events().__anext__())
        await asyncio.sleep(1.2)
        assert not waiting.done()  # still waiting before the recorder has started
        event(c, "recording-live", sessionId="s")
        assert (await waiting)["event"] == "recording-live"
        async with c._capture_lock, c._listing_lock:
            c._changed.set()
            await c._changed.wait()

    asyncio.run(main())


@run
async def test_shutdown_waits_then_exits_and_releases_delayed_retry():
    for retrying in (False, True):
        c = client()
        await start(c)
        if retrying:
            event(c, "processing-failed", recordingId="r", owner="alice", retrying=True)
        else:
            event(
                c,
                "processing-complete",
                recordingId="r",
                owner="alice",
                result={"videoId": "v"},
            )
        await c.shutdown(timeout=0.1)
        c._write_command.assert_awaited_with("shutdown", timeout=155)
        assert not c.initialized


@run
async def test_owner_scoped_listing_buffers_early_events():
    provider = AsyncMock(return_value="fresh")
    c = client(get_recorder_token=provider)

    async def command(name, params=None, timeout=30):
        if name == "listRecordings":
            event(
                c,
                "recording-token-needed",
                recordingId="r",
                owner="alice",
                collectionId="coll",
            )
            event(
                c,
                "recording-token-needed",
                recordingId="other",
                owner="bob",
                collectionId="coll",
            )
            return {
                "recordings": [{"recordingId": "r", "owner": "alice", "stage": "ready"}]
            }
        return {"status": "accepted"}

    c._send_command.side_effect = command
    await c.list_recordings("alice")
    await asyncio.gather(*list(c._token_tasks.values()))
    assert provider.await_count == 1
    assert provider.call_args.args[0]["forceRefresh"] is True
    assert "other" not in c._owners
    with pytest.raises(ValueError, match="Matching owner"):
        await c.relay_recording("r", "token", owner="bob")


@run
async def test_start_adopts_only_own_early_events():
    c = client()

    async def command(name, params=None, timeout=30):
        event(
            c,
            "processing-complete",
            recordingId="r",
            owner="alice",
            result={"videoId": "v"},
        )
        event(
            c,
            "processing-complete",
            recordingId="other",
            owner="alice",
            result={"videoId": "other"},
        )
        return {"recordingId": "r", "mode": "deferred"}

    c._send_command.side_effect = command
    await start(c)
    assert (await c.wait_for_processing(recording_id="r"))["result"]["videoId"] == "v"
    assert "recording:other" not in c._outcomes


@run
async def test_token_coalescing_cached_rejection_and_privacy():
    gate = asyncio.Event()

    async def provider(request):
        await gate.wait()
        return "secret"

    c = client(get_recorder_token=AsyncMock(side_effect=provider))
    await start(c)
    for _ in range(2):
        event(
            c,
            "recording-token-needed",
            recordingId="r",
            owner="alice",
            collectionId="coll",
        )
    gate.set()
    await asyncio.gather(*list(c._token_tasks.values()))
    assert c._token_provider.await_count == 1
    event(
        c, "recording-token-needed", recordingId="r", owner="alice", collectionId="coll"
    )
    await asyncio.gather(*list(c._token_tasks.values()))
    with pytest.raises(CaptureCommandError, match="fresh recorder token") as error:
        await c.wait_for_processing(recording_id="r")
    assert "secret" not in str(error.value)


@run
async def test_token_refresh_reset_requires_measured_progress():
    c = client(
        get_recorder_token=AsyncMock(side_effect=["one", "two", "three"]),
        max_token_refresh_attempts=1,
    )
    await start(c)
    event(c, "recording-token-needed", recordingId="r", owner="alice")
    await asyncio.gather(*list(c._token_tasks.values()))
    event(c, "processing-progress", recordingId="r", owner="alice", etaSeconds=None)
    assert c._refresh_attempts["r"] == 1
    event(c, "processing-progress", recordingId="r", owner="alice", etaSeconds=3)
    event(c, "recording-token-needed", recordingId="r", owner="alice")
    await asyncio.gather(*list(c._token_tasks.values()))
    assert c._token_provider.await_count == 2


@run
async def test_late_provider_does_not_restart_shutdown_process():
    gate = asyncio.Event()

    async def provider(request):
        await gate.wait()
        return "fresh"

    c = client(get_recorder_token=provider)
    await start(c)
    event(c, "recording-token-needed", recordingId="r", owner="alice")
    tasks = list(c._token_tasks.values())
    await asyncio.sleep(0)
    await c.shutdown(wait_for_processing=False)
    gate.set()
    await asyncio.gather(*tasks)
    assert not any(
        call.args[0] == "relayRecording" for call in c._send_command.call_args_list
    )


@run
async def test_stop_timeout_late_ready_allows_next_capture():
    c = client()
    await start(c)
    c._send_command.side_effect = asyncio.TimeoutError()
    with pytest.raises(asyncio.TimeoutError):
        await c.stop_recording(timeout=0.01)
    assert c.is_capturing
    event(c, "recording-ready", recordingId="r", owner="alice")
    assert not c.is_capturing


@run
async def test_native_window_and_permission_contracts():
    c = client()
    c._send_command.side_effect = None
    c._send_command.return_value = {"supported": False, "windows": []}
    with patch("videodb.capture.sys.platform", "linux"):
        assert not (await c.get_windows())["supported"]
        c._send_command.assert_awaited_with("getWindows")
    await c.switch_window("window:opaque", "window:none")
    c._send_command.assert_awaited_with(
        "switchWindow", {"channelId": "window:opaque", "sourceChannelId": "window:none"}
    )
    await c.set_window_enabled(False)
    c._send_command.assert_awaited_with("setWindowEnabled", {"enabled": False})
    c._send_command.return_value = {"status": "granted"}
    assert await c.get_permission_status("screen_capture") == "granted"
    assert await c.request_permission("accessibility") is True
    with pytest.raises(ValueError):
        await c.get_permission_status("invalid")


@run
async def test_request_permission_reports_refusals_but_not_open_dialogs():
    c = client()
    # The recorder acknowledges every request, even a refusal or an open dialog.
    for native, status, expected, warned in (
        ("denied", "denied", False, 0),
        ("granted", "granted", True, 0),
        ("notDetermined", "undetermined", True, 1),
        ("unknown", "undetermined", True, 1),
    ):
        c._send_command.side_effect = lambda name, params, timeout, native=native: (
            {"requested": True} if name == "requestPermission" else {"status": native}
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert await c.request_permission("microphone") is expected
        assert [w.category for w in caught] == [DeprecationWarning] * warned
        assert all("0.6.0" in str(w.message) for w in caught)
        assert await c.get_permission_status("microphone") == status
    # The recorder waits up to 30 seconds for the user before it replies.
    assert all(call.kwargs["timeout"] > 60 for call in c._send_command.await_args_list)


@run
async def test_ipc_fast_reply_registered_before_drain():
    c = client()
    c._write_command = CaptureClient._write_command.__get__(c)

    def write(raw):
        payload = json.loads(raw.decode().split("|", 1)[1])
        assert payload["commandId"] in c._futures
        c._futures[payload["commandId"]].set_result({"ok": True})

    c._proc.stdin = SimpleNamespace(write=write, drain=AsyncMock())
    assert await c._write_command("ping") == {"ok": True}
    assert not c._futures


@run
async def test_ipc_timeout_and_process_exit_reject_pending_commands():
    c = client()
    c._write_command = CaptureClient._write_command.__get__(c)
    c._proc.stdin = SimpleNamespace(write=Mock(), drain=AsyncMock())
    with pytest.raises(asyncio.TimeoutError):
        await c._write_command("ping", timeout=0.01)
    assert not c._futures
    pending = asyncio.get_running_loop().create_future()
    c._futures["pending"] = pending
    c._proc.stdout = SimpleNamespace(readline=AsyncMock(return_value=b""))
    await c._read_stdout_loop(c._proc)
    with pytest.raises(RuntimeError, match="Recorder exited"):
        await pending


def test_token_endpoints_preserve_existing_signature():
    c = Connection.__new__(Connection)
    c.post = Mock(return_value={"token": "fresh", "collection_id": "resolved"})
    assert c.generate_client_token(60) == "fresh"
    assert c.post.call_args.kwargs["data"] == {"expires_in": 60}
    c.generate_client_token(60, "alice")
    assert c.post.call_args.kwargs["data"]["user_id"] == "alice"
    assert c.generate_recorder_token("default", "alice")["collectionId"] == "resolved"
    assert c.post.call_args.kwargs["data"] == {
        "collection_id": "default",
        "user_id": "alice",
        "expires_in": 3600,
    }
    with pytest.raises(ValueError):
        c.generate_recorder_token("", "alice")
    c.post.return_value = {"token": "fresh"}
    with pytest.raises(RuntimeError, match="resolved collection"):
        c.generate_recorder_token("default", "alice")


def test_real_subprocess_initialization_serialization_and_shutdown(tmp_path):
    """Exercise real pipes with a fake recorder, without capture or network access."""
    import sys

    script = tmp_path / "capture"
    script.write_text(
        "#!"
        + sys.executable
        + "\n"
        + """import json, sys
initialized = False
for line in sys.stdin:
    command = json.loads(line.split('|', 1)[1])
    name = command['command']
    if name == 'init':
        if initialized:
            raise RuntimeError('duplicate init')
        if command['params'].get('clientName') != 'call-md':
            raise RuntimeError('clientName missing from init')
        initialized = True
        result = {'capabilities': {'instantStart': True}}
    elif name in ('getAudioActivity', 'getMicHolders'):
        result = {'initialized': initialized}
    elif name == 'shutdown':
        result = {}
    elif not initialized:
        raise RuntimeError('command before init')
    elif name == 'getNotices':
        result = {'notices': []}
    else:
        result = {}
    print('videodb_recorder|' + json.dumps({'type': 'response', 'commandId': command['commandId'], 'status': 'success', 'result': result}), flush=True)
    if name == 'shutdown':
        break
"""
    )
    script.chmod(0o755)

    async def scenario():
        with patch("videodb.capture.get_capture_binary_path", return_value=str(script)):
            c = CaptureClient(client_name="call-md")
        assert await asyncio.gather(c.get_audio_activity(), c.get_mic_holders()) == [
            {"initialized": False},
            {"initialized": False},
        ]
        results = await asyncio.gather(
            c.get_capabilities(), c.get_notices(), c.get_capabilities()
        )
        assert results == [
            {"managedDeferredRecording": False, "instantStart": True},
            {"notices": []},
            {"managedDeferredRecording": False, "instantStart": True},
        ]
        await c.shutdown()
        assert not c.initialized
        assert not c._futures
        assert all(task.done() for task in c._readers)
        # A query-only process shuts down without ever sending init.
        assert await c.get_audio_activity() == {"initialized": False}
        await c.shutdown()
        assert not c.initialized
        assert all(task.done() for task in c._readers)

    asyncio.run(asyncio.wait_for(scenario(), 5))


@run
async def test_parallel_starts_allow_only_one_active_recording():
    c = client()
    results = await asyncio.gather(start(c), start(c), return_exceptions=True)
    assert sum(isinstance(result, RuntimeError) for result in results) == 1
    assert c._send_command.await_count == 1


@run
async def test_listed_completion_and_legacy_session_completion():
    c = client(client_token="token")
    c._send_command.side_effect = None
    c._send_command.return_value = {
        "recordings": [
            {
                "recordingId": "r",
                "owner": "alice",
                "stage": "complete",
                "result": {"videoId": "v"},
            }
        ]
    }
    await c.list_recordings("alice")
    assert (await c.wait_for_processing(recording_id="r"))["result"]["videoId"] == "v"
    event(c, "local-recording-ready", recordingId="legacy", sessionId="s")
    event(
        c,
        "processing-complete",
        recordingId="legacy",
        sessionId="s",
        result={"videoId": "legacy-v"},
    )
    assert (await c.wait_for_processing(session_id="s"))["result"][
        "videoId"
    ] == "legacy-v"


@run
async def test_invalid_managed_channels_and_owner_never_reach_binary():
    c = client()
    for channels in (
        [],
        [{"channel_id": "camera:0", "type": "video"}],
        [{"channel_id": "mic:other", "type": "audio"}],
        [VideoChannel("display:1", "one"), VideoChannel("display:2", "two")],
    ):
        with pytest.raises(ValueError):
            await c.start_recording(
                owner="alice", collection_id="c", upload_token="t", channels=channels
            )
    with pytest.raises(ValueError):
        await c.start_recording(
            owner="",
            collection_id="c",
            upload_token="t",
            channels=[AudioChannel("mic:default", "Mic")],
        )
    c._send_command.assert_not_called()


@run
async def test_activity_queries_preserve_all_native_shapes_without_init():
    from pathlib import Path

    fixtures = json.loads(
        (Path(__file__).parent / "activity-fixtures.json").read_text()
    )
    for command, method in [
        ("getAudioActivity", "get_audio_activity"),
        ("getMicHolders", "get_mic_holders"),
    ]:
        for reply in fixtures[command]:
            c = client()
            c._write_command.return_value = reply
            assert await getattr(c, method)() is reply
            c._ensure_process.assert_awaited_once_with(initialize=False)
            c._write_command.assert_awaited_once_with(command)
            c._send_command.assert_not_awaited()
            assert not c.is_capturing


@run
async def test_stop_during_start_both_modes():
    for mode in ("managed", "session"):
        c = client(client_token="live")
        pending = asyncio.get_running_loop().create_future()

        async def command(name, params=None, timeout=30, **options):
            if name == "startRecording":
                return await pending
            if name == "stopRecording":
                pending.set_exception(
                    CaptureCommandError({"code": "CAPTURE_INTERRUPTED"})
                )
                return {"recordingId": "r", "status": "ready"}

        c._send_command.side_effect = command
        starting = asyncio.create_task(
            start(c)
            if mode == "managed"
            else c.start_session("s", [AudioChannel("mic:default", "Mic")])
        )
        await asyncio.sleep(0)
        stopping = c.stop_recording() if mode == "managed" else c.stop_session()
        await asyncio.wait_for(stopping, 1)
        with pytest.raises(CaptureCommandError) as error:
            await starting
        assert error.value.code == "CAPTURE_INTERRUPTED"
        assert not c.is_capturing
        assert [call.args[0] for call in c._send_command.call_args_list] == [
            "startRecording",
            "stopRecording",
        ]


@run
async def test_0310_notices_start_errors_and_retention():
    c = client()
    for code in [
        "SYSTEM_OVERLOADED",
        "LOW_BATTERY",
        "BATTERY_STOPPED",
        "LIVE_UNAVAILABLE",
    ]:
        for active in [True, False]:
            event(c, "recording-notice", code=code, active=active, batteryPercent=5)
            assert c._event_queue.get_nowait()["payload"] == {
                "code": code,
                "active": active,
                "batteryPercent": 5,
            }
    for code in ["INSUFFICIENT_BATTERY", "NETWORK_ERROR", "NATIVE_START_FAILED"]:
        c._send_command.side_effect = CaptureCommandError(
            {"code": code, "details": {"retryable": True, "batteryPercent": 5}}
        )
        with pytest.raises(CaptureCommandError) as error:
            await start(c)
        assert error.value.code == code
        assert error.value.retryable is True
        assert error.value.details["batteryPercent"] == 5
        assert not c.is_capturing
    jobs = [
        {
            "recordingId": "busy",
            "owner": "alice",
            "stage": "finalizing",
            "busy": True,
            "retryable": True,
        },
        {
            "recordingId": "done",
            "owner": "alice",
            "stage": "complete",
            "result": {"videoId": "v"},
            "fileRetained": False,
        },
    ]
    c._send_command.side_effect = None
    c._send_command.return_value = {"recordings": jobs}
    assert await c.list_recordings("alice") == jobs
    assert (await c.wait_for_processing(recording_id="done"))["fileRetained"] is False
    c._send_command.side_effect = CaptureCommandError(
        {"code": "RECORDINGS_UNAVAILABLE", "details": {"retryable": True}}
    )
    with pytest.raises(CaptureCommandError) as error:
        await c.list_recordings("alice")
    assert error.value.details["retryable"] is True


@run
async def test_busy_relay_reuses_token_and_completed_retention():
    c = client()
    c._send_command.side_effect = [
        CaptureCommandError({"code": "RECORDING_BUSY", "details": {"retryable": True}}),
        {
            "recordingId": "r",
            "status": "complete",
            "result": {"videoId": "v"},
            "fileRetained": False,
        },
    ]
    assert (await c.relay_recording("r", "fresh", owner="alice"))[
        "fileRetained"
    ] is False
    assert [call.args[1]["uploadToken"] for call in c._send_command.call_args_list] == [
        "fresh",
        "fresh",
    ]
    assert (await c.wait_for_processing(recording_id="r"))["fileRetained"] is False


@run
async def test_native_token_error_drops_inflight_refresh_then_answers_next_request():
    pending = asyncio.get_running_loop().create_future()

    async def provide(request):
        return await pending

    provider = AsyncMock(side_effect=provide)
    c = client(get_recorder_token=provider)
    await start(c)
    await c.stop_recording()
    needed = {
        "recordingId": "r",
        "owner": "alice",
        "collectionId": "coll",
        "sessionId": "s",
    }

    def relays():
        return [
            call.args[1]["uploadToken"]
            for call in c._send_command.call_args_list
            if call.args[0] == "relayRecording"
        ]

    event(c, "recording-token-needed", **needed)
    await asyncio.sleep(0)
    event(c, "recording-token-error", **needed, error="rejected", fileRetained=True)
    pending.set_result("stale")
    await asyncio.sleep(0)
    assert relays() == []
    # The recorder asks again (after a listing); that request is answered.
    provider.side_effect = None
    provider.return_value = "fresh"
    event(c, "recording-token-needed", **needed)
    await asyncio.gather(*list(c._token_tasks.values()))
    assert provider.call_count == 2
    assert relays() == ["fresh"]


@run
async def test_listing_after_token_error_restarts_budget_and_rejects_used_tokens():
    for mode in ("managed", "session"):
        c = client(
            get_recorder_token=AsyncMock(
                side_effect=["fresh-1", "fresh-2", "fresh-3", "fresh-1"]
            ),
            max_token_refresh_attempts=1,
        )
        request = (
            {"recordingId": "r", "owner": "alice", "collectionId": "coll"}
            if mode == "managed"
            else {"recordingId": "r", "sessionId": "s"}
        )

        async def command(name, params=None, timeout=30):
            if name == "startRecording":
                return {"recordingId": "r", "mode": "deferred"}
            if name == "stopRecording":
                return {"recordingId": "r", "status": "ready"}
            if name == "listRecordings":
                return {
                    "recordings": [{"recordingId": "r", "owner": "alice", "stage": "ready"}]
                }
            if name == "listLocalRecordings":
                return {"recordings": [{"recordingId": "r", "sessionId": "s"}]}
            return {"recordingId": "r", "status": "accepted"}

        c._send_command.side_effect = command

        async def listing():
            if mode == "managed":
                await c.list_recordings("alice")
            else:
                await c.list_local_recordings()

        async def ask():
            event(c, "recording-token-needed", **request)
            await asyncio.gather(*list(c._token_tasks.values()))

        def relays():
            return [
                call.args[1]["uploadToken"]
                for call in c._send_command.call_args_list
                if call.args[0] == "relayRecording"
            ]

        if mode == "managed":
            await start(c)
            await c.stop_recording()
        await ask()
        # The recorder's own retry is over budget; it then reports the rejection.
        await ask()
        assert relays() == ["fresh-1"]
        event(c, "recording-token-error", **request, error="rejected")
        await listing()
        await ask()
        assert relays() == ["fresh-1", "fresh-2"]
        await listing()
        await ask()
        assert relays() == ["fresh-1", "fresh-2", "fresh-3"]
        # A token already used is never sent again, even with a fresh budget.
        await listing()
        await ask()
        assert relays() == ["fresh-1", "fresh-2", "fresh-3"]
        assert c._token_provider.await_count == 4


@run
async def test_stop_during_start_is_timed_from_start_settlement():
    for mode in ("managed", "session"):
        c = client(client_token="live")
        pending = asyncio.get_running_loop().create_future()
        stops = []

        async def command(name, params=None, timeout=30, **options):
            if name == "startRecording":
                return await pending
            stops.append((timeout, options.get("start_settled")))
            return {"status": "stopped"}

        c._send_command.side_effect = command
        starting = asyncio.create_task(
            start(c)
            if mode == "managed"
            else c.start_session("s", [AudioChannel("mic:default", "Mic")])
        )
        await asyncio.sleep(0)
        stopping = asyncio.create_task(
            c.stop_recording() if mode == "managed" else c.stop_session()
        )
        for _ in range(3):
            await asyncio.sleep(0)
        [(timeout, settled)] = stops
        assert timeout == 155
        assert isinstance(settled, asyncio.Event) and not settled.is_set()
        pending.set_exception(CaptureCommandError({"code": "CAPTURE_INTERRUPTED"}))
        with pytest.raises(CaptureCommandError):
            await starting
        assert settled.is_set()
        await asyncio.wait_for(stopping, 1)


@run
async def test_ipc_stop_timeout_starts_when_start_settles():
    c = client()
    c._write_command = CaptureClient._write_command.__get__(c)
    c._proc.stdin = SimpleNamespace(write=Mock(), drain=AsyncMock())
    settled = asyncio.Event()
    stop = asyncio.create_task(
        c._write_command("stopRecording", timeout=0.05, start_settled=settled)
    )
    await asyncio.sleep(0.15)
    assert not stop.done()
    settled.set()
    await asyncio.sleep(0.02)
    assert not stop.done()
    with pytest.raises(asyncio.TimeoutError):
        await stop
    assert not c._futures


@run
async def test_stop_cancelling_start_returns_typed_cancelled_result():
    c = client()
    pending = asyncio.get_running_loop().create_future()

    async def command(name, params=None, timeout=30, **options):
        if name == "startRecording":
            return await pending
        pending.set_exception(CaptureCommandError({"code": "CAPTURE_INTERRUPTED"}))
        return {"status": "stopped"}

    c._send_command.side_effect = command
    starting = asyncio.create_task(start(c))
    await asyncio.sleep(0)
    result = await asyncio.wait_for(c.stop_recording(), 1)
    with pytest.raises(CaptureCommandError) as error:
        await starting
    assert error.value.code == "CAPTURE_INTERRUPTED"
    assert result == {"status": "cancelled"}
    assert "recordingId" not in result
    assert not c.is_capturing
    await asyncio.wait_for(c.shutdown(), 1)


@run
async def test_stop_before_first_picture_carries_started_id_without_pending_delivery():
    c = client()
    await start(c)
    c._send_command.side_effect = None
    c._send_command.return_value = {"status": "stopped"}
    assert await c.stop_recording() == {"status": "cancelled", "recordingId": "r"}
    assert not c.is_capturing
    assert "r" not in c._pending_recordings
    event(
        c,
        "recording-failed",
        recordingId="r",
        owner="alice",
        errorCode="CAPTURE_INTERRUPTED",
        retryable=False,
        fileRetained=False,
    )
    with pytest.raises(CaptureCommandError) as error:
        await c.wait_for_processing(recording_id="r", timeout=1)
    assert error.value.code == "CAPTURE_INTERRUPTED"
    await asyncio.wait_for(c.shutdown(), 1)


@run
async def test_cancelled_stop_passes_through_ids_from_newer_recorder():
    c = client()
    await start(c)
    c._send_command.side_effect = None
    c._send_command.return_value = {
        "status": "stopped",
        "recordingId": "r2",
        "sessionId": "s",
    }
    assert await c.stop_recording() == {
        "status": "cancelled",
        "recordingId": "r2",
        "sessionId": "s",
    }


@run
async def test_recording_state_error_rejects_pending_init():
    c = client()
    future = asyncio.get_running_loop().create_future()
    c._futures["init"] = future
    event(c, "error", code="RECORDING_STATE_ERROR", message="Storage unavailable")
    with pytest.raises(CaptureCommandError) as error:
        await future
    assert error.value.code == "RECORDING_STATE_ERROR"


@run
async def test_out_of_order_wire_replies_and_retry_details():
    c = client()
    c._write_command = CaptureClient._write_command.__get__(c)
    output = asyncio.StreamReader()
    writes = []
    proc = SimpleNamespace(
        returncode=None,
        stdout=output,
        stdin=SimpleNamespace(
            write=lambda raw: writes.append(json.loads(raw.decode().split("|", 1)[1])),
            drain=AsyncMock(),
        ),
    )
    c._proc = proc
    reader = asyncio.create_task(c._read_stdout_loop(proc))
    first = asyncio.create_task(c._write_command("startRecording"))
    second = asyncio.create_task(c._write_command("stopRecording"))
    await asyncio.sleep(0)
    for wire, status, result in [
        (writes[1], "success", {"status": "stopped"}),
        (writes[0], "error", {"code": "NETWORK_ERROR", "details": {"retryable": True}}),
    ]:
        output.feed_data(
            (
                "videodb_recorder|"
                + json.dumps(
                    {
                        "type": "response",
                        "commandId": wire["commandId"],
                        "status": status,
                        "result": result,
                    }
                )
                + "\n"
            ).encode()
        )
    assert await second == {"status": "stopped"}
    with pytest.raises(CaptureCommandError) as error:
        await first
    assert error.value.code == "NETWORK_ERROR" and error.value.retryable is True
    output.feed_eof()
    await reader
    assert not c._futures


@run
async def test_terminal_failure_retention_and_exhausted_busy():
    for retained in [True, False]:
        c = client()
        await start(c)
        await c.stop_recording()
        event(
            c,
            "processing-failed",
            recordingId="r",
            owner="alice",
            errorCode="PROCESSING_FAILED",
            retryable=False,
            fileRetained=retained,
        )
        payload = c._event_queue.get_nowait()["payload"]
        assert payload["fileRetained"] is retained
        with pytest.raises(CaptureCommandError):
            await c.wait_for_processing(recording_id="r")
    c = client()
    c._send_command.side_effect = CaptureCommandError(
        {"code": "RECORDING_BUSY", "details": {"retryable": True}}
    )
    with pytest.raises(CaptureCommandError) as error:
        await c.relay_recording("r", "fresh", owner="alice")
    assert error.value.code == "RECORDING_BUSY"
    assert c._send_command.call_count == 3
    assert "r" in c._retrying
