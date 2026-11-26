# Known gaps

What the adversarial review of 2026-10-13 graded S3 and left, plus what has
not been tried against a live service yet.

## Not verified live

- **Yandex "My Wave"** starts a RADIO queue that names its rotor session
  (`_start_wave`), the shape the library documents for a queue the service
  extends by itself. Whether the active device accepts a wave queue set by a
  remote has not been tried.
- **Pear Desktop "play now"** waits for the inserted track to appear in
  `GET /queue` and then jumps to it; measured against the app's source, not
  against a running app.
- Every adapter's sign-in, like, queue and play against a real account — see
  Astra's `VERIFICATION.md`, "Music services through plugins".

## S3

- Status and refusal details are English; the settings page shows them under
  localized labels.
- Extra publishes: Spotify calls `changed()` on every poll, WebNowPlaying on
  every frame (including tabs it filters out). The registry's debounce bounds
  the cost; a diff like YouTube Music's `_differs` would remove it.
- Yandex stores a refresh token and never uses it; an expired sign-in is
  reported, not renewed.
- Spotify caches a track's liked state for the plugin's lifetime; a like
  changed in the Spotify app is not seen until restart.
- Pear Desktop and ytmdesktop tokens travel over plain http to
  `127.0.0.1:<port>` (the only transport those apps offer); whatever owns the
  port while the app is closed receives them.
- The WebNowPlaying socket accepts any local program (only web pages are
  refused by Origin); such a program can report players and receive their
  commands. Inherent to the extension's protocol.
