# Music Services

Your music services inside Astra's own music player. With this plugin the heart
on the player likes the track **in the service** (not in a local list), the
player shows the service's queue and searches its catalogue, and you can ask
Astra to "play … on Yandex Music" and she starts it.

| Service | How Astra reaches it | Like | Queue | Search & play |
|---|---|---|---|---|
| **Yandex Music** | your Yandex account: the remote-control channel (Ynison) the official apps use, for whichever app, web player, phone or Station is open; with none open, the desktop app on this computer (below) | ✓ | ✓ | ✓ |
| **Spotify** | the Spotify Web API through **your own** developer app (Spotify allows nothing else) | ✓ | read + add | ✓ (control needs Premium) |
| **YouTube Music** | the desktop player [Pear Desktop](https://github.com/pear-devs/pear-desktop) (API Server plugin) or [YouTube Music Desktop App](https://ytmdesktop.app) (Companion server) | ✓ | ✓ | ✓ |

**With nothing open** — no player a service could be told to play in — the
plugin starts the service's own desktop app on this computer and plays there
(Windows; *Play in desktop apps* in the settings, on by default):

- **Yandex Music** and **YouTube Music** (Pear Desktop / th-ch's YouTube Music)
  start with a DevTools port on `127.0.0.1`: the plugin opens the track's page
  and presses its play button. An app you opened yourself is restarted once
  with that port. While it runs, other programs on this computer can reach the
  app through the port too. Yandex's remote control does not list the desktop
  app, so the plugin reads what the app plays from its player bar; a like in
  Astra presses the app's own heart.
- **Spotify** starts on the track's link, which plays it; a running Spotify is
  restarted, because it only shows a link's page. Needs the Spotify sign-in
  below for the search; without Premium, albums and playlists go to the tab.

With no app installed, or the setting off, the plugin says nothing can play
here and Astra plays the request in a browser tab.

**Radio.** "Play my wave" starts Yandex Music's My Wave. On YouTube Music a
radio starts from what you name, as its own "Start radio" does: an artist's
radio when you name an artist, otherwise the radio of the song found.

Nothing here is an official API for Yandex Music or YouTube Music: the plugin
uses what their own apps use, and a service can change that without notice.

**Music in the browser** — VK Music, SoundCloud and the other music sites, each
tab its own player, and «включи … в браузере» — is Astra's own since Astra
0.2.9, through the Astra Music Bridge extension (Settings → Music in the
browser). Earlier versions of this plugin listened for the extension on port
6420; this one does not, and needs that Astra.

## Setting it up

Open **Settings → Music services** in Astra (the same section is on the
plugin's card in Plugins). It follows Astra's interface language and brings
connection instructions and settings together; a setting is saved as it changes.

- **Yandex Music** — press Connect, enter the code on the Yandex page.
- **Spotify** — create an app at developer.spotify.com, add the Redirect URI
  the section shows, paste the Client ID into its field, Connect.
- **YouTube Music** — turn on the API Server (Pear Desktop) or the Companion
  server (YouTube Music Desktop App), then Connect and approve in the app.

Each service can be turned off in the plugin's settings.

## Privacy

Sign-in tokens are kept in your system's credential store (Windows Credential
Manager, the freedesktop Secret Service), or in a file only you can read when a
Linux desktop has none — never in Astra's settings file. The plugin talks to the
services and to players on `127.0.0.1`.

## Development

```bash
pip install -e ".[dev]"
pytest
astra-plugin check . --strict
astra-plugin test .
astra-plugin dev .
```

`src/services/` holds one adapter per way of reaching music; `src/registry.py`
merges what they report into the one snapshot Astra reads.
