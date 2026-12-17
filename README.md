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

Nothing here is an official API for Yandex Music or YouTube Music: the plugin
uses what their own apps use, and a service can change that without notice.

**Music in the browser** — VK Music, SoundCloud and the other music sites, each
tab its own player, and «включи … в браузере» — is Astra's own since Astra
0.2.9, through the Astra Music Bridge extension (Settings → Music in the
browser). Earlier versions of this plugin listened for the extension on port
6420; this one does not, and needs that Astra.

## Setting it up

Open the **Music services** tab in Astra. The page follows Astra’s interface
language and brings connection instructions and settings together.

- **Yandex Music** — press Connect, enter the code on the Yandex page.
- **Spotify** — create an app at developer.spotify.com, add the Redirect URI
  the block shows, paste the Client ID into this plugin's settings, Connect.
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
