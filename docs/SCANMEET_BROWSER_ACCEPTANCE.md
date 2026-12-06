# ScanMeet browser and device acceptance

Do not equate Chromium with every Chromium-based product, an emulated mobile
viewport with a mobile device, or Playwright WebKit with Safari. Record exact
browser/OS/device versions, build SHA, local time, and PASS / UNSUPPORTED /
NOT TESTED. Never treat NOT TESTED as PASS.

| Target | Required for the private pilot matrix |
| --- | --- |
| Windows | Chrome, Firefox, Edge, Opera and Brave in a standard profile |
| Mac | Safari; Chrome and Firefox if used by the school |
| Apple mobile | Safari on iPhone and iPad, separately, on actual devices |
| Android | Chrome and Firefox on actual phone/tablet; Brave and Opera separately if supported by the device |
| Huawei | Huawei Browser on a real Huawei phone/tablet; record model and OS (EMUI or HarmonyOS, not inferred from the browser) |

For each target use two synthetic same-school participants across distinct
browsers, no real pupils. Authenticate, join lobby, verify an out-of-school
account cannot enter, admit the learner, verify audio and video both ways,
verify remote screen reception, device permission denial and recovery,
autoplay manual audio start, leave/rejoin and host end. On mobile include
rotation, background/foreground and an audio-only retry. Retain inline video
and explicit gesture for media controls. Do not request camera or microphone
while the user is joining with those controls off.

Test **sending** a share separately from **receiving** a share. The meeting
entrance checks the vendored SDK's capabilities rather than a user-agent allow
list. If Screen Capture API is absent, meeting hosts see an explanation and
can join and view another participant's share; there must be no fake screen
sharing or misleading attempt to send the screen. A compatible updated desktop
browser can present. Test audio in screen captures separately; video sharing is
not a promise about system audio.

A physical browser/device checklist is separate from local synthetic DOM,
engine CI, TLS certificates, exact signed staging, and school activation.

## Capture an ordinary join failure without leaking credentials

Read the fixed `data-sm-connection-phase` value on the room's `[data-sm-call]`
node, using a non-waiting selector. If the node disappeared, record that
separately without adding a second assertion that masks the original error.
Record only the phase (and build/time), never a ticket response body, a
WebSocket URL, names or an SDK error payload.

- `failed-sdk`, `unsupported`, and `failed-ticket` are before the media connection.
- `failed-signal` is before the SDK acknowledges its signal connection; it
  does not prove a particular DNS, TLS, or provider root cause.
- `failed-media` is after that acknowledgement and before the app marks
  media connected. Verify ICE/TURN separately.
- `connected` proves neither mic/camera publication nor a received screen.
  Client UI state is not signed release evidence.
