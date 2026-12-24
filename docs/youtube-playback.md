# YouTube playback

## How a song plays

1. Lavalink's YouTube plugin streams it with its first client, `VISIONOS`. Songs start in 1-3s.
2. If that fails, at the start or in the middle of a song, the plugin asks the **`ytdlp-audio`** service
   (`docker/ytdlp-audio`) for the song and continues from the same second. The service downloads the whole
   song with yt-dlp first, which takes about 9s (11s for an hour-long video). Up to 5s of that is covered by
   Lavalink's buffer, so a cut in the middle of a song is about 3s of silence.
3. If that fails too, the plugin tries its other clients.

After two songs in a row needed step 2, the plugin goes straight to yt-dlp for 30 minutes, then gives
`VISIONOS` another try. Meanwhile the bot tells the service which song is next, so it is already downloaded.

Every breakage below was YouTube changing something for the one client that worked, and needed a new plugin
build. yt-dlp gets the same breakages but fixes them quickly, and the service installs newer nightlies by
itself: at startup, daily, and when a download fails (at most hourly). It only switches to a version that can
download a test video. It has no secrets and no Kubernetes token, because it runs code nobody here reviewed.

### When something is wrong

- `/status check:True` downloads a song both ways and shows which one works. The bot does the same every
  30 minutes and reports changes, if `Alerts` is configured (see the README).
- "Songs are playing through the yt-dlp backup": not urgent. Fix the plugin when convenient: see which client
  yt-dlp uses (`uvx yt-dlp@latest -v -f bestaudio <url>`) and compare it with `third_party/patches/0001`.
- "YouTube is broken": see `kubectl logs -n discord-bot deploy/ytdlp-audio`. Restarting it makes it look for
  a new yt-dlp right away.
- Lavalink logs `Asking yt-dlp for <id>` each time it needs the service.

# History

## Remote PoToken (PR 229)

Argo CD application **`discord-bot`** syncs repository path **`k8s`** from **`main`**.
Apply that whole directory together — do not sync a subset of these files.

### Why 1.18.2 still 403s

YouTube now requires a **per-video / GVS PoToken**. Plugin **1.18.2** can only
attach one static visitor-bound token (`lavalink-pot` + CronJob). Finding a
track and emitting `TrackStartEvent` is not enough; the googlevideo request
is rejected (`AllClientsFailedException`, MWEB 403, ANDROID “requires login”).

A manual `potoken-renew` on 2026-08-29 produced a new token hash and Lavalink
loaded it. Playback still 403’d. This is not an expired token or a dead CronJob.

### What this change does

1. Loads the unreleased [youtube-source PR 229](https://github.com/lavalink-devs/youtube-source/pull/229)
   plugin JAR (`third_party/youtube-plugin-pr229-1ddb648.jar`, built from
   `1ddb648257d5b547aa1e2dfb8104edf6cb1089be` with `./gradlew :plugin:build -x test`)
   into official `ghcr.io/lavalink-devs/lavalink:4` via an initContainer.
2. Runs [webpo-generator](https://github.com/ashton045/webpo-generator)
   (`ca301fd`) so Lavalink can `POST /generate` a token bound to each video id.
3. Drops the static `pot.token` / `potoken-renew` CronJob and `bgutil-pot-provider`.

`cipher.kikkia.dev` (signature decipher) and the OAuth refresh-token secret
are unchanged.

Local smoke test (Lavalink 4.2.2 + this JAR + webpo-generator):
`GET /youtube/stream/dQw4w9WgXcQ` returned **200** `audio/webm` (3.3 MiB).
Logs showed `Generating remote pot for content binding: dQw4w9WgXcQ`.

## Deploy via Argo

1. Merge to `main` so `third_party/youtube-plugin-pr229-1ddb648-p4.jar` is
   fetchable from GitHub raw (the Lavalink initContainer URL points at `main`).
2. Sync Argo app **`discord-bot`** (path `k8s`, dest `main`). Enable **prune**
   so `bgutil-pot-provider` / `potoken-renew` / `potoken-renewer` go away.
3. `webpo-generator` and `ytdlp-audio` run the images CI builds from `docker/`.
   Lavalink waits up to a minute for webpo-generator, then starts without it.
4. Confirm Lavalink logs:
   - `Using remote poToken service with url "http://webpo-generator..."`
   - `Using remote cipher server with url "https://cipher.kikkia.dev"`
   - `Generating remote pot for content binding: <videoId>`
5. Play a YouTube track end-to-end (not just search).

If `raw.githubusercontent.com` is blocked from the cluster, switch the Lavalink
image to the CI-built `ghcr.io/krymancer/cleitinrasta-lavalink:yt-pr229` (plugin
baked in) and drop the `fetch-youtube-plugin` initContainer. Make that GHCR
package public, same as the bot image.

The images are rebuilt only when their own files change; to pick up a newer base image, run
their workflows by hand (`webpo image`, `lavalink image`, `ytdlp-audio image`).

## One-step rollback to plugin 1.18.2

After this change is on `main`:

```bash
git revert --no-edit <merge-commit-sha>
git push origin main
```

Then sync Argo app **`discord-bot`**. That restores official Lavalink + Maven
plugin **1.18.2**, static `pot.token` / `visitorData`, `bgutil-pot-provider`,
and the 4-hour `potoken-renew` CronJob.

If you only want to rewind manifests (leave docs/CI alone):

```bash
git checkout 4ee3472 -- k8s
rm -f k8s/webpo-generator.yaml
git add k8s
git commit -m "rollback: YouTube plugin 1.18.2 + static poToken"
git push origin main
```

Snapshots of the 1.18.2 manifests live in `docs/rollback-1.18.2/`.

## Music stops ~60s into a track (fixed 2026-11-25)

On plugin `42cc5a2`, `WEB` (and `TV`) stream via SABR. The server keeps
answering `SABR attestation pending`, then closes the stream (`EOFException`)
about 55–60s in. The fallback clients then fail too, because playback has
passed the retry threshold, so the track just ends.

Fix: plugin bumped to PR 229 head `1ddb648`, where `WEB_EMBEDDED_PLAYER`
mints a visitor-bound PoToken and gets a direct (non-SABR) URL. `WEBEMBEDDED`
now comes first in `clients`. A local full-decode test on `1ddb648` played
4/4 videos end to end on `WEBEMBEDDED`; `WEB` and `TV` still stopped at 60s.

## Music stops at exactly 1:00 again (fixed 2026-12-09)

Around 2026-12-09 YouTube started leaving SABR attestation "pending" for
anonymous web clients. Each SABR session hands out exactly 60s of audio, then
returns nothing (or drops the connection), so every song ended at ~1:00. Lavalink
logs `SABR attestation pending` right after `Starting SABR track from client
WEB_EMBEDDED_PLAYER`, then `EOFException`, and the bot posts "A song stopped
early".

Measured from the cluster's network with a full-decode harness (no Discord, no
real-time pacing), same plugin and webpo-generator:

| client | result |
| --- | --- |
| `WEBEMBEDDED`, `WEB`, `MWEB` | stop at 60s on every song tried (10/10 that played fine on Dec 7) |
| `TV` + OAuth | stops at 60s |
| `TVHTML5_SIMPLY`, `ANDROID_VR` (1.65.10, with and without GVS PoToken) | 403 |
| **`VISIONOS`** | **full length, 7/7 songs**; seek works |

Things that did **not** help: binding the PoToken to the video id instead of
visitor data, a freshly started webpo-generator, and reopening a SABR session at
the cut-off point (the new session also returns nothing past 60s).

yt-dlp hit the same change and switched its default clients to `tv_samsung` +
`visionos` on 2026-12-06. `third_party/patches/0001-add-visionos-client.patch`
adds that client to the plugin: `clientName` `VISIONOS`, `clientVersion` `1.02`,
no PoToken, no player script. It is playback-only (it never loads or searches,
so titles and thumbnails still come from the other clients) and sits first in
`clients`. "Made for kids" and age-restricted videos are not available on it;
those fall through to the other clients (`TV` + OAuth for age-restricted).

If this breaks again, compare with yt-dlp first: `uvx yt-dlp@latest -f
bestaudio <url>` prints which player API client it used.


## Songs stop at ~1:00 after Lavalink has been up a day or two (fixed 2026-12-11)

Two days after the VISIONOS fix, songs cut out at about a minute again. Lavalink
logged `Client "VISIONOS" failed during playback` with `Not success status code:
403`, then fell back to `WEB_EMBEDDED_PLAYER`, whose SABR stream ends at 60s.

The VISIONOS URL itself was fine for the first 1 MiB and returned 403 for any
byte past 1,048,575 (about a minute of opus). A fresh visitor id got an uncapped
URL from the same IP; the visitor id Lavalink had fetched at startup (40h
earlier) got a capped one every time, with or without the embed context.

Cause: `YoutubeAccessTokenTracker.getVisitorId()` in the plugin checked
`now - lastUpdate < INTERVAL` instead of `>=`, so the visitor id was fetched
once at startup and never refreshed. `third_party/patches/0002-refresh-visitor-id.patch`
fixes the check, so it is refreshed at most every 10 minutes, on use.

If it happens again before a deploy, restarting Lavalink gets a new visitor id:
`kubectl rollout restart -n discord-bot deploy/lavalink`.

## Songs stop at ~1:00 for ten minutes at a time (fixed 2026-12-13)

With the refresh fixed, songs still cut out at about a minute in bursts. Every
track logged `Client "VISIONOS" failed during playback` with `Not success status
code: 403` on the very first request, fell back to `WEB_EMBEDDED_PLAYER` (SABR,
stops at 60s), and the failures started right after a `Updating YouTube visitor
id succeeded` line.

Some visitor ids are bad from birth: YouTube caps every VISIONOS URL it hands
them at 1 MiB. Lavalink asks for the whole file in one range, so a capped URL is
refused straight away. Probing from the cluster's IP, about 1 in 10 fresh visitor
ids was capped (both the `ANDROID /visitor_id` endpoint the plugin uses and the
web `guide` endpoint), and a capped id stayed capped on every retry. The plugin
then kept that id for the full 10-minute refresh interval.

`third_party/patches/0003-retry-visionos-with-new-visitor-id.patch`: when the
VISIONOS stream is refused (403) before 3s of playback, Lavalink discards the
visitor id, fetches a new one and retries VISIONOS, up to twice, before falling
back to the next client. Lavalink logs `stream was refused (403), retrying <id>
with a new visitor id` when that happens. A full-decode test with a known-capped
visitor id forced in played 248/248s after one retry.

To check whether a visitor id is capped, take the VISIONOS `Range URL:` from the
Lavalink debug log, drop its `&range=` parameter and request `&range=0-65535`
and `&range=1100000-1165535`: 200 then 403 means capped.
