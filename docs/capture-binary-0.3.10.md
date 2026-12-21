# Capture 0.3.10 published binary pins

Recorder source: `dev` `b856e1237825d1d0701cbbe863039ef2717f54ce`.
The original producer archives and checksum files are published at
`https://artifacts.videodb.io/capture/v0.3.10/`. All four public downloads match
the hashes below, and all public checksum files match the producer files.
Verification time: `2026-12-21T05:55:09.160367+00:00`.
Both SDK pin branches are pushed; SDK package versions remain Node 0.4.3 and
Python 0.5.5. No SDK package release or new PR was performed.

| Archive | SHA-256 |
| --- | --- |
| `capture-darwin-arm64.tar.gz` | `2c388a0c86c1e6f39e4395b3a63c800167051d035ecdf230830eca1c4c46105f` |
| `capture-darwin-x64.tar.gz` | `2c388a0c86c1e6f39e4395b3a63c800167051d035ecdf230830eca1c4c46105f` |
| `capture-win32-x64.tar.gz` | `340a439de35f85534435a35023f1e3391a7ea9da8f65fdb1abde9cba8e1f817d` |
| `capture-linux-x64.tar.gz` | `957f5989a2054ba3906f1cceeda74a655d27020724dcf3e1ea622baf99969ad0` |

Node pins these archive hashes in both package configuration and the runtime
installer. Python pins `videodb-capture-bin==0.3.10`; that separate wheel package
must be built and published from these artifacts before installing the capture
extra. Archive hashes are provenance, not wheel hashes or pip integrity checks.
Only the S3 archives and checksum files have been published. Python binary wheels
and npm/PyPI SDK packages have not been published by this update.

## Host compatibility

This update follows every row in the producer's `release-0.3.10/CHANGES-0.3.10.md`.
The commands and JSON envelopes have not changed.

- Notices retain activation/clearing edges, unknown codes and `batteryPercent`.
  New codes include `SYSTEM_OVERLOADED`, `LOW_BATTERY`, `BATTERY_STOPPED`, and
  live loss (`LIVE_UNAVAILABLE`) during capture. Battery stop still follows normal
  delivery; wait for `processing-complete`. `INSUFFICIENT_BATTERY` rejects start.
- Replies remain correlated by command ID. A stop can be sent while managed or
  live start is pending; interrupted start preserves `CAPTURE_INTERRUPTED`.
- A macOS window with no first frame rejects with `NATIVE_START_FAILED` and emits
  `recording-failed` with `CAPTURE_INTERRUPTED`. Wake the display or change target.
  Deferred `NETWORK_ERROR` retains `details.retryable`; reconnect and explicitly
  retry with the same recording ID. Storage refusal text is forwarded unchanged.
- Multiple clients may coexist. Use a separate server session per live recording
  and a stable, distinct `clientName` (Python `client_name`) per application.
  The first init fixes identity; create a new client to change it. Register event
  listeners or the token provider before calling any method that initializes.
  List deferred recordings by owner to adopt recovery work for that owner.
- Native `recording-token-error` is forwarded with identity, error and retention
  fields. It stops automatic token refresh, including an in-flight provider.
  Resume explicitly with `relayRecording` / `relay_recording` and a fresh token.
- Busy listings preserve `stage: finalizing`, `busy: true`, `retryable: true`.
  Keep them pending and list again. `RECORDINGS_UNAVAILABLE` retains its details,
  including retryability and `STATE_UNAVAILABLE` information.
- `RECORDING_BUSY` relay replies are retried up to twice after 250/500 ms using
  the same token. Exhausted busy and other retryable errors remain inspectable;
  retry later. They do not consume additional token refresh attempts.
- Both `fileRetained: true` and `false` survive events, listings, completed relay
  replies and cached processing outcomes. Retention is separate from retryability.
  After three confirmed processing failures, native delivery stops across restarts:
  show `retryable: false` with `fileRetained: true` and do not automatically retry.
- `RECORDING_STATE_ERROR` is preserved on init/startup storage failure. Legacy
  instance-lock errors are still understood for older manually installed binaries;
  0.3.10 no longer imposes a singleton process.
- Windows recovered silence, short-uptime fixes, software encoder pacing and
  capture-timeline/idle-screen keyframes need no new SDK commands. Partial status
  and unknown partial reasons remain intact. Platform device validation belongs
  to the producer; SDK tests cover protocol and lifecycle behavior with mocks.

## SDK validation

- Node: 192 tests pass; build and public type tests pass. ESLint on changed
  source files reports the same 15 findings as the release base (no new findings).
- Python: 36 tests pass on Python 3.9 and 3.12; Ruff passes. SDK sdist and wheel
  build and pass `twine check`; wheel metadata pins capture-bin 0.3.10.
- All four producer archives match the supplied hashes and Node installer pins.
  Public downloads and checksum files were verified after publication. Native
  hardware capture was not repeated by the SDK/distribution task.
