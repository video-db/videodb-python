# Capture

Record the screen, microphone and system audio from a desktop app, and get a VideoDB video back.
Use a live session when you need real-time streams. Record without one when you only need the finished video.

## Install and supported platforms

```bash
pip install 'videodb[capture]'
```

The `capture` extra installs the capture binary for your platform. SDK 0.5.5 needs capture binary 0.3.11 or newer.
A server that doesn't record only needs `pip install videodb`.

| Platform | Requirements |
|---|---|
| macOS | 13 or newer, Apple Silicon or Intel |
| Windows x64 | Window capture needs Windows 10 build 19041 or newer |
| Linux x64 (preview) | Ubuntu 22.04 or newer, PipeWire, and xdg-desktop-portal with a ScreenCast backend |

Linux ARM64 is not supported.

## Record a live session

Create the session and its token on your backend. Keep your API key there and send only the token to the app.

```python
import os
import videodb

conn = videodb.connect(api_key=os.environ["VIDEO_DB_API_KEY"])
coll = conn.get_collection()
session = coll.create_capture_session(end_user_id=user_id)
token = conn.generate_client_token(expires_in=3600, user_id=user_id)
# Send session.id and token to the app.
```

Then record in the app. Capture calls are async, so run the examples in this guide inside an async function.

```python
import asyncio
from videodb.capture import CaptureClient


async def print_events(client):
    async for event in client.events():
        print(event["event"], event["payload"])


async def record(session_id, token, user_stopped):
    # Delivery needs a fresh token after the stop. See "Fresh tokens" below.
    client = CaptureClient(token, client_name="my-app", get_recorder_token=get_recorder_token)
    events = asyncio.create_task(print_events(client))

    await client.request_permission("microphone")
    await client.request_permission("screen_capture")

    available = await client.list_channels()
    channels = [c for c in (available.displays.default, available.mics.default) if c]
    for channel in channels:
        channel.store = True
    await client.start_session(session_id, channels, resolution="1080p")

    await user_stopped.wait()  # Your asyncio.Event, set when the user stops.
    await client.stop_session()
    completed = await client.wait_for_processing(session_id=session_id)
    print(completed["result"]["videoId"])
    await client.shutdown()
    await events
```

A live session takes one screen or window plus audio, or audio only. Anything else fails with
`LOCAL_CHANNELS_UNSUPPORTED`.

`resolution` is `"720p"` (default) or `"1080p"`.

Pass a stable `client_name` for your app. Recovery only finds recordings made with the same `client_name`.

`request_permission()` returns `False` when the user refused. In this release it returns `True` while a dialog is still
open. On macOS a refused screen request also returns `True`, because the system doesn't tell the two apart.
Call `get_permission_status()` to check. It returns `granted`, `denied` or `undetermined`.
From 0.6.0 `request_permission()` returns `True` only when access is granted.

Microphone-only recording doesn't need screen access. On macOS, system audio needs the Screen Recording permission.
Without that permission, microphone-only recording on macOS has no echo cancellation.

### Choose what to keep

Set `store` to `True` on a channel if you want the recording later. `Channel` objects default to `False`.

`start_session()` returns a `delivery` value that says what happens to the recording:

| Channels with `store=True` | `delivery` | Result |
|---|---|---|
| All | `recorder` | You get a video after the stop. It needs a [fresh token](#fresh-tokens-and-recovery-after-a-restart) |
| Some | `server` | The server keeps only the stored channels. Call `session.export()` on your backend to get the video |
| None | `none` | Live streams only. Nothing is kept |

With `recorder`, recording starts at once. Wait for `recording-live` before you use the live streams.

With `server` and `none`, `start_session()` returns once the live streams are ready. This can take a few minutes.
These sessions send no `recording-live` and no recording notices. `shutdown()` doesn't wait for them, and
`wait_for_processing()` raises at once.

If the screen isn't stored and only audio is, there is no exported video today.

Capture binaries before 0.3.11 don't send `delivery`. Treat those sessions as `recorder`.

**Upgrading from 0.5.4:** with capture binaries 0.3.3 to 0.3.10, live sessions were saved even with `store` off.
From 0.3.11 they are not. Set `store=True` on every channel to keep getting the video.

## Record without a live session

This mode creates no live streams. It needs a recorder token from your backend, and a connection when it starts.

```python
# Backend: check that the user may record into this collection first.
authorization = conn.generate_recorder_token(collection_id, user_id)
# Send authorization["token"] and authorization["collectionId"] to the app.
```

```python
from videodb.capture import AudioChannel, CaptureClient, VideoChannel

client = CaptureClient(client_name="my-app")
started = await client.start_recording(
    owner=user_id,
    collection_id=authorization["collectionId"],
    upload_token=authorization["token"],
    channels=[
        VideoChannel("display:1", "Display"),
        AudioChannel("mic:default", "Microphone"),
        AudioChannel("system_audio:default", "System audio"),
    ],
)

# Later, when the user stops:
stopped = await client.stop_recording()
if stopped["status"] == "ready":
    completed = await client.wait_for_processing(recording_id=started["recordingId"])
    print(completed["result"]["videoId"])
await client.shutdown()
```

Choose at most one display or window, plus the default microphone and system audio if you want them.
Audio-only recordings work too. The result is still a video, with a black picture.

`stop_recording()` returns when the recording is finalized and queued for upload. The video is not ready yet.
If you stop before anything was recorded, `status` is `"cancelled"` and nothing is uploaded.

To record a window, call `get_windows()` and use a returned `channelId`. Check `supported` first, mainly on Linux.
`switch_window()` changes the window. `set_window_enabled(False)` shows gray instead of the window.

`pause_tracks()` and `resume_tracks()` take the channel IDs you started with, or `mic`, `system_audio` and `screen`.
A paused screen keeps its last picture.

## Fresh tokens and recovery after a restart

A live session with `delivery` set to `recorder` needs a fresh token after it stops. Any token can expire before an
upload finishes.
Pass `get_recorder_token` and the client asks for a new one when needed.

```python
from videodb.capture import CaptureClient


async def get_recorder_token(request):
    # Your backend checks ownership, then issues a new token for the same user.
    return await fetch_fresh_token(request)


client = CaptureClient(client_name="my-app", get_recorder_token=get_recorder_token)

# After a restart, list the user's recordings to resume their uploads.
for recording in await client.list_recordings(user_id):
    if recording["stage"] in ("ready", "uploaded", "processing"):
        await client.wait_for_processing(recording_id=recording["recordingId"])
```

The request has a `recordingId`. It also has `owner` and `collectionId`, or a `sessionId` for a live session.
Use `generate_recorder_token()` for the first kind and `generate_client_token(expires_in, user_id)` for live sessions.

Always return a new token, because a repeated one is rejected. Return `None` for a recording the user doesn't own.
Check ownership on your backend for every request.

The client asks for up to three tokens per recording, then emits `recording-token-error` and stops.
List the recordings again to restart it. Change the limit with `max_token_refresh_attempts`.
Without a live session, upload progress resets the count.

For live sessions, use `list_local_recordings()`. It returns every user's sessions, so check ownership of each `sessionId`.

To handle tokens yourself, leave out `get_recorder_token`. Listen for `recording-token-needed` and call
`relay_recording(recording_id, upload_token, owner=owner)`. Leave out `owner` for live sessions.

If the app closed while a recording was starting, it is listed with the stage `authorizing`.
To continue, pass its `recordingId` as `recording_id` to `start_recording()` with the same owner and collection, and a fresh token.

## Shutdown

`shutdown()` stops any active recording, waits for uploads and processing, then stops the recorder.
It waits up to 15 minutes for each recording. Change that with `timeout`, in seconds.

If processing fails or times out, `shutdown()` issues a `DeprecationWarning` and stops the recorder.
The recording is kept, and its upload can resume on the next launch.
The same happens if your app hasn't supplied a token within 10 seconds of `recording-token-needed`.

Pass `wait_for_processing=True` to get an exception instead. The recorder then keeps running so you can recover.
This becomes the default in 0.6.0.

Uploads waiting to retry don't block it. They resume the next time you list recordings.

```python
# Quit now and finish the uploads on the next launch.
await client.shutdown(wait_for_processing=False)
```

## Events and recording notices

Start reading events before you record. Read `client.events()` in one background task.

| Event | Meaning |
|---|---|
| `recording-started` | Recording is running |
| `recording-live` | The live streams are ready. Live sessions with `delivery` `recorder` only |
| `recording-ready`, `local-recording-ready` | The recording is finalized, without or with a live session |
| `recording-token-needed`, `recording-token-error` | A fresh token is needed, or could not be used |
| `processing-progress` | `percent` (0 to 99) and `etaSeconds`, which can be `None` |
| `processing-complete` | The video is ready in `result` |
| `processing-failed`, `recording-relay-failed` | Delivery failed, without or with a live session |
| `recording-failed`, `local-recording-failed` | The recording failed, without or with a live session |
| `recording-notice` | A condition the user should know about started or cleared |
| `meeting-detected`, `meeting-ended` | A meeting started or ended on this device |

Only `processing-complete` means the video is ready. If a failure has `retrying` set to `True`, delivery is still going on.

A recording can be delivered with `partial` set to `True`, for example when its video ended early.
`partialReason` is `video_format_changed`, `video_dropout`, `writer_failed` or a newer value. Show it to the user.

Notices tell the user about problems during a recording. Live sessions send them only when `delivery` is `recorder`.
Show one when `active` is `True` and remove it when `False`.

```python
async for event in client.events():
    if event["event"] != "recording-notice":
        continue
    notice = event["payload"]
    if notice["active"]:
        show_notice(notice["code"], notice["severity"])
    else:
        hide_notice(notice["code"])
```

Call `get_notices()` for the notices that are active right now.

| Code | Meaning |
|---|---|
| `LOW_STORAGE`, `STORAGE_STOPPED` | Disk space is low, or too low and the recording stopped |
| `LOW_BATTERY`, `BATTERY_STOPPED` | Battery is low, or at 5% and the recording stopped |
| `MIC_SILENT`, `AUDIO_IDLE` | The microphone is silent, or there has been no sound for a while |
| `SYSTEM_OVERLOADED` | The computer can't keep up |
| `LIVE_UNAVAILABLE` | Live streams are not available, and recording continues |

Ignore codes you don't know. A recording stopped by low battery is still delivered.

## Audio activity and microphone holders

```python
activity = await client.get_audio_activity()
holders = await client.get_mic_holders()
```

Both calls only read state. They work before and during a recording.

`get_audio_activity()` returns `recording`, `mic` and `systemAudio`. A source that isn't recorded is `None`.
Each source has `quietSignalSeconds`, `quietSoundSeconds` and `paused`. Both times are `None` while it is paused.

`get_mic_holders()` returns the apps using the microphone in `mic.apps`, and the camera in `camera.inUse` and `camera.apps`.
`observedAt` is the time of the reading.

The first call starts the detection and returns `available` set to `False` with `warming_up` in `limits`. Call again after about
2 seconds. It can take up to 30 seconds on macOS.

`limits` explains missing data: `mic_unavailable`, `camera_unavailable`, `camera_device_wide` or `slow_observation`.
Ignore values you don't know.

## Errors

A command the recorder rejects raises `CaptureCommandError` with a `code`. Some errors also set `retryable`.
`reason` is the plain message.

```python
from videodb.capture import CaptureCommandError

try:
    await client.start_session(session_id, channels)
except CaptureCommandError as error:
    print(error.code, error.reason)
```

In this release `str(error)` and `error.args[0]` hold the raw result, as in earlier versions. From 0.6.0 they hold the plain
message. Use `code` and `reason` to be ready for that.

| Code | Meaning |
|---|---|
| `INSUFFICIENT_STORAGE`, `INSUFFICIENT_BATTERY` | Too little disk space or battery to start |
| `LOCAL_CHANNELS_UNSUPPORTED` | A live session takes one screen or window plus audio, or audio only |
| `INVALID_RESOLUTION` | Use `720p` or `1080p` |
| `NETWORK_ERROR` | The recording could not start because of the network |
| `NATIVE_START_FAILED` | Capture did not start, for example because a window sent no picture |
| `CAPTURE_INTERRUPTED` | Capture was interrupted, for example by a stop while it was starting |
| `BUSY` | A recording is already active |
| `RECORDING_BUSY` | The recording is already being delivered, so try again shortly |
| `TOKEN_REFRESH_FAILED` | No fresh token was accepted, so list the recordings again |

Several recorders can run under one OS account. Binaries older than 0.3.10 report `INSTANCE_ALREADY_RUNNING` instead.

`wait_for_processing()` raises on a final failure, on a timeout (15 minutes by default) or if the recorder exits.
A timeout doesn't cancel the upload. Set `timeout`, in seconds, to wait longer.

## Python and Node names

Both SDKs share the same recorder and the same behavior. Python uses snake_case arguments and timeouts in seconds.
Node uses camelCase arguments and `timeoutMs` in milliseconds. Result and event keys are camelCase in both.

| Python | Node | What it does |
|---|---|---|
| `CaptureClient(client_token, client_name=..., get_recorder_token=...)` | `new CaptureClient({ sessionToken, clientName, getRecorderToken })` | Creates the client |
| `events()` | `on(name, listener)` | Receives recorder events |
| `request_permission(kind)` | `requestPermission(kind)` | Asks for an OS permission |
| `get_permission_status(kind)` | `getPermissionStatus(kind)` | Reads a permission without prompting |
| `get_capabilities()` | `getCapabilities()` | Reports what the installed recorder supports |
| `list_channels()` | `listChannels()` | Lists microphones, displays and system audio |
| `start_session(capture_session_id, channels, resolution=...)` | `startSession({ sessionId, channels, resolution })` | Starts a live session |
| `stop_session()` | `stopSession()` | Stops a live session |
| `start_recording(owner=..., collection_id=..., upload_token=..., channels=...)` | `startRecording({ owner, collectionId, uploadToken, channels })` | Starts a recording without live streams |
| `stop_recording(timeout=...)` | `stopRecording({ timeoutMs })` | Stops it and waits for the recording to be finalized |
| `wait_for_processing(recording_id=...)` or `(session_id=...)` | `waitForProcessing({ recordingId })` or `({ sessionId })` | Waits for the video |
| `list_recordings(owner)` | `listRecordings({ owner })` | Lists an owner's recordings and resumes delivery |
| `list_local_recordings()` | `listLocalRecordings()` | Lists live-session recordings |
| `relay_recording(recording_id, upload_token, owner=...)` | `relayRecording({ recordingId, uploadToken, owner })` | Submits a fresh token |
| `pause_tracks(tracks)`, `resume_tracks(tracks)` | `pauseTracks(tracks)`, `resumeTracks(tracks)` | Pauses and resumes sources |
| `get_windows()` | `getWindows()` | Lists windows that can be recorded |
| `switch_window(channel_id)` | `switchWindow({ channelId })` | Changes the recorded window |
| `set_window_enabled(enabled)` | `setWindowEnabled({ enabled })` | Hides or shows the window picture |
| `get_notices()` | `getNotices()` | Returns the active notices |
| `get_audio_activity()` | `getAudioActivity()` | Reports quiet time per audio source |
| `get_mic_holders()` | `getMicHolders()` | Reports apps using the microphone and camera |
| `shutdown(wait_for_processing=..., timeout=...)` | `shutdown({ waitForProcessing, timeoutMs })` | Stops the recorder |
| `conn.generate_client_token(expires_in, user_id)` | `conn.generateClientToken(expiresIn, userId)` | Backend token for live sessions |
| `conn.generate_recorder_token(collection_id, user_id, expires_in)` | `conn.generateRecorderToken({ collectionId, userId, expiresIn })` | Backend token for recordings without a live session |

Two defaults differ. `request_permission()` returns a boolean in Python and a status string in Node.
`Channel` objects in Python default to `store=False`, while plain channel configurations default to `true` in both SDKs.
Set `store` yourself to be sure.
