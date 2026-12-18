# Known gaps

What the adversarial review of 2026-10-13 graded S3 and left, plus what has
not been tried against a live service yet.

## Desktop apps (`src/apps.py`)

- The Yandex Music app's play button is found by class-name prefixes
  (`TrackModalControls_controlsContainer`, `PageHeaderBase_controls`,
  `PlayerBar`) and its own play / pause labels: an app update that renames
  them stops the press (the request then answers "did not start playing").
- What the Yandex Music app plays (for its like) is read from its player bar
  every 2 s by the app's test ids (`PLAYERBAR_DESKTOP`, `TRACK_TITLE`,
  `LIKE_BUTTON` with `aria-pressed`). Read from the app's bundle, not yet
  against a running app. Without them the app's song has no heart in Astra.
- The DevTools port stays open on 127.0.0.1 while the app runs; any program
  of this user can drive the app through it.
- A start slower than a play request (13 s) answers at once and finishes in
  the background; a failure there is only logged.
- Not tried against a live app yet: a Yandex album, artist, playlist or wave
  page (only a track was), whether the app page's address carries the ids
  `_navigated_script` waits for, Spotify's restart from a running app.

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
- Extra publishes: Spotify calls `changed()` on every poll. The registry's
  debounce bounds the cost; a diff like YouTube Music's `_differs` would remove
  it.
- Yandex stores a refresh token and never uses it; an expired sign-in is
  reported, not renewed.
- Spotify caches a track's liked state for the plugin's lifetime; a like
  changed in the Spotify app is not seen until restart.
- Pear Desktop and ytmdesktop tokens travel over plain http to
  `127.0.0.1:<port>` (the only transport those apps offer); whatever owns the
  port while the app is closed receives them.
