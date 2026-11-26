# Music Services

Your music services inside Astra's own music player. With this plugin the heart
on the player likes the track **in the service** (not in a local list), the
player shows the service's queue and searches its catalogue, and you can ask
Astra to "play … on Yandex Music" and she starts it.

| Service | How Astra reaches it | Like | Queue | Search & play |
|---|---|---|---|---|
| **Yandex Music** | your Yandex account: the same remote-control channel (Ynison) the official apps use, so it works for the desktop app, the web player, your phone and a Station | ✓ | ✓ | ✓ |
| **Spotify** | the Spotify Web API through **your own** developer app (Spotify allows nothing else) | ✓ | read + add | ✓ (control needs Premium) |
| **YouTube Music** | the desktop player [Pear Desktop](https://github.com/pear-devs/pear-desktop) (API Server plugin) or [YouTube Music Desktop App](https://ytmdesktop.app) (Companion server) | ✓ | ✓ | ✓ |
| **SoundCloud, VK Music, Deezer, …** | the free [WebNowPlaying](https://wnp.keifufu.dev/extension/getting-started) browser extension | where the site has it | — | — |

Nothing here is an official API for Yandex Music, YouTube Music or VK: the
plugin uses what their own apps use, and a service can change that without
notice. VK Music has no usable API at all without your password, so it is
reached only through the web player.

## Setting it up

Open **Settings → Music services** in Astra. Each service has a Connect button
and a short "How to connect":

- **Yandex Music** — press Connect, enter the code on the Yandex page.
- **Spotify** — create an app at developer.spotify.com, add the Redirect URI
  the block shows, paste the Client ID into this plugin's settings, Connect.
- **YouTube Music** — turn on the API Server (Pear Desktop) or the Companion
  server (YouTube Music Desktop App), then Connect and approve in the app.
- **Web players** — install WebNowPlaying and add a custom adapter with the
  port the block shows (6420 by default).

Each service can be turned off in the plugin's settings.

## Privacy

Sign-in tokens are kept in your system's credential store (Windows Credential
Manager, the freedesktop Secret Service), or in a file only you can read when a
Linux desktop has none — never in Astra's settings file. The plugin talks to the
services and to players on `127.0.0.1`; the web-player socket accepts only the
browser extension, not web pages.

## Development

```bash
pip install -e <AstraPlugins>/astra-plugin-sdk-python   # until SDK 0.7 is on PyPI
pip install -e ".[dev]"
pytest
astra-plugin check . --strict
astra-plugin test .
astra-plugin dev .
```

`src/services/` holds one adapter per way of reaching music; `src/registry.py`
merges what they report into the one snapshot Astra reads.
