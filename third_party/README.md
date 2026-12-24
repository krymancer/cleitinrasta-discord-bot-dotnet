# Vendored YouTube plugin (PR 229 + patches)

`youtube-plugin-pr229-1ddb648-p4.jar` is the Lavalink plugin built from
[lavalink-devs/youtube-source#229](https://github.com/lavalink-devs/youtube-source/pull/229)
(`ashton045/youtube-source` `feat/sabr-support` at
`1ddb648257d5b547aa1e2dfb8104edf6cb1089be`) with `patches/` applied on top.

PR 229 replaces the static visitor-bound `pot.token` in 1.18.2 with `remotePot`,
which mints a **per-video / GVS PoToken** from
[webpo-generator](https://github.com/ashton045/webpo-generator).

`patches/0001-add-visionos-client.patch` adds a playback-only `VISIONOS` client
(the YouTube app for Apple Vision Pro, same request shape as yt-dlp's `visionos`
client). It gets direct googlevideo URLs that play in full with no PoToken or
cipher; see `docs/youtube-playback.md`.

`patches/0002-refresh-visitor-id.patch` fixes the plugin's visitor id refresh,
which never ran after the first fetch. YouTube caps the URLs it gives an old
visitor id at 1 MiB, so songs stopped at about a minute once Lavalink had been
up for a day or two.

`patches/0003-retry-visionos-with-new-visitor-id.patch` retries VISIONOS with a
fresh visitor id when its stream URL is refused. About 1 in 10 visitor ids gets
URLs capped at 1 MiB, and without this one would break playback until the next
10-minute refresh.

`patches/0004-fall-back-to-yt-dlp.patch` adds `ytdlpFallback.url`: when the first client fails, at the start
or mid-song, the plugin plays the song from the `ytdlp-audio` service (`docker/ytdlp-audio`) instead, from the
same position. The other clients are only tried after that, and also continue instead of starting over.

## How this JAR was built

```bash
scripts/build-youtube-plugin.sh
```

That clones PR 229 at the commit above, applies `patches/*.patch` and runs
`./gradlew :plugin:build -x test` (`RemoteMWebPlaybackTest` expects a live
webpo-generator, so tests are skipped). It needs JDK 17+; without one, run it in
`eclipse-temurin:17-jdk`.

SHA-256:

```
cf5147c042ec3f0bbc157943c9b8c861d6b3afbf631ed77818824d346b4cfc3c
```

The checksum is pinned in `k8s/deployment.yaml` (`PLUGIN_SHA256`). Update both
when the JAR changes.
