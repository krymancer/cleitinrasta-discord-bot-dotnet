"""Serves YouTube audio downloaded with yt-dlp, for when Lavalink's YouTube plugin can't play a song.

    GET  /audio/{videoId}     the whole audio file (Range supported); answers once it is downloaded
    POST /prefetch/{videoId}  download it ahead of time, if /audio was needed recently
    GET  /check               download a test video now; 200 if that worked, 503 if not
    GET  /health              the service itself is up

YouTube breaks yt-dlp too, but a fixed build is usually out within a day. So yt-dlp is not pinned: this
looks for a newer nightly at startup, once a day, and when a download fails (at most hourly). A new
version is only used after it has downloaded the test video.
"""

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("PORT", "8080"))
DATA = Path(os.environ.get("DATA_DIR", "/data"))
BUILT_IN = Path(os.environ.get("YTDLP_BUILT_IN", "/opt/yt-dlp"))
MAX_CACHE_BYTES = int(os.environ.get("MAX_CACHE_MB", "1024")) * 1024 * 1024
TEST_VIDEO = os.environ.get("TEST_VIDEO", "dQw4w9WgXcQ")

DOWNLOAD_TIMEOUT = 110  # Lavalink gives up after 120s.
UPDATE_INTERVAL = 24 * 3600
UPDATE_AFTER_FAILURE_INTERVAL = 3600
PREFETCH_WINDOW = 30 * 60

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
MIME_TYPES = {".webm": "audio/webm", ".m4a": "audio/mp4"}
# Errors about the video, not about yt-dlp: a newer version would not help.
UNAVAILABLE = re.compile(
    r"video unavailable|video is unavailable|private video|video has been removed|not available"
    r"|members-only|confirm your age|premieres in|live event|larger than max-filesize",
    re.IGNORECASE,
)

log = logging.getLogger("ytdlp-audio")


class DownloadError(Exception):
    @property
    def unavailable(self):
        return bool(UNAVAILABLE.search(str(self)))


class YtDlp:
    """The installed yt-dlp versions: the one built into the image and at most one newer one."""

    def __init__(self):
        self.path = BUILT_IN
        self.version = self._version(BUILT_IN)
        self._update_lock = threading.Lock()
        self._last_update = 0.0

    @staticmethod
    def _run(path, *args, timeout):
        return subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--ignore-config", *args],
            env={**os.environ, "PYTHONPATH": str(path)},
            capture_output=True, text=True, timeout=timeout,
        )

    def _version(self, path):
        return self._run(path, "--version", timeout=60).stdout.strip()

    def download(self, video_id, directory, path=None):
        """Downloads the audio of video_id into directory and returns the file."""
        try:
            result = self._run(
                path or self.path,
                "--quiet", "--no-warnings", "--no-progress", "--no-playlist", "--no-mtime",
                "--js-runtimes", "node",
                "--cache-dir", str(DATA / "yt-dlp-cache"),
                "--socket-timeout", "10",
                "--max-filesize", "400M",
                "--match-filters", "!is_live",
                # Files Lavalink can play as they are come first.
                "--format", "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio/best[ext=mp4]/best",
                "--output", str(Path(directory) / "%(id)s.%(ext)s"),
                "--", f"https://www.youtube.com/watch?v={video_id}",
                timeout=DOWNLOAD_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise DownloadError(f"yt-dlp took longer than {DOWNLOAD_TIMEOUT}s") from None

        if result.returncode != 0:
            raise DownloadError(result.stderr.strip()[-500:] or f"yt-dlp exited with {result.returncode}")

        files = list(Path(directory).iterdir())
        if not files:
            # yt-dlp skips these without an error.
            raise DownloadError("nothing was downloaded: it is a live event or larger than max-filesize")
        return self._playable(files[0])

    @staticmethod
    def _playable(file):
        """Lavalink plays webm and mp4. HLS downloads are something else, whatever their name says."""
        with file.open("rb") as content:
            header = content.read(8)
        if header.startswith(b"\x1a\x45\xdf\xa3"):
            return file.rename(file.with_suffix(".webm"))
        if header[4:] == b"ftyp":
            return file.rename(file.with_suffix(".m4a"))

        # faststart puts the index first, so that playback can start without reading the whole file.
        output = file.with_name("remuxed.m4a")
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(file), "-vn", "-c:a", "copy", "-movflags", "+faststart", str(output)],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise DownloadError(f"could not convert the download: {result.stderr.strip()[-300:]}")
        return output

    def test(self, path=None):
        """Downloads the test video. Returns the error, or None if it worked."""
        try:
            with tempfile.TemporaryDirectory(dir=DATA) as directory:
                size = self.download(TEST_VIDEO, directory, path).stat().st_size
            # A stream that YouTube cuts off gives about 1 MB; the whole song is over 3 MB.
            return None if size > 2_000_000 else f"the test download was cut short ({size} bytes)"
        except DownloadError as error:
            return str(error)

    def update(self, min_interval=0.0):
        """Switches to the newest nightly, if there is a newer one and it can download the test video."""
        with self._update_lock:
            if time.monotonic() - self._last_update < min_interval and self._last_update:
                return
            self._last_update = time.monotonic()

            candidate = Path(tempfile.mkdtemp(prefix="yt-dlp-", dir=DATA))
            keep = self.path
            try:
                subprocess.run(
                    # The .dev0 bound allows nightlies of yt-dlp, but no pre-releases of its dependencies.
                    [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--only-binary", ":all:",
                     "--disable-pip-version-check", "--target", str(candidate), "yt-dlp[default]>=2026.12.1.dev0"],
                    check=True, capture_output=True, text=True, timeout=300,
                )
                version = self._version(candidate)
                if version == self.version:
                    log.info("yt-dlp %s is the newest version", version)
                    return

                error = self.test(candidate)
                if error and not self.test():
                    log.warning("Staying on yt-dlp %s: %s can't download the test video: %s", self.version, version, error)
                    return

                log.info("Updated yt-dlp %s -> %s%s", self.version, version, f" (test failed: {error})" if error else "")
                self.path, self.version = candidate, version
                keep = candidate
            except (subprocess.SubprocessError, OSError) as error:
                log.warning("Could not update yt-dlp: %s", getattr(error, "stderr", None) or error)
            finally:
                # A download that is still running on the old version may fail; Lavalink then uses its other clients.
                for old in DATA.glob("yt-dlp-*"):
                    if old != keep and old.name != "yt-dlp-cache":
                        shutil.rmtree(old, ignore_errors=True)

    def update_forever(self):
        while True:
            self.update()
            time.sleep(UPDATE_INTERVAL)


class AudioCache:
    def __init__(self, ytdlp):
        self._ytdlp = ytdlp
        self._directory = DATA / "audio"
        self._directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._running = {}
        self._slots = threading.Semaphore(3)

    def get(self, video_id):
        """Returns the audio file, downloading it first if needed. Simultaneous requests share a download."""
        with self._lock:
            for suffix in MIME_TYPES:
                file = self._directory / (video_id + suffix)
                if file.exists():
                    os.utime(file)
                    return file

            future = self._running.get(video_id)
            owner = future is None
            if owner:
                future = self._running[video_id] = Future()

        if owner:
            try:
                future.set_result(self._download(video_id))
            except Exception as error:
                future.set_exception(error)
            finally:
                with self._lock:
                    del self._running[video_id]
        return future.result()

    def _download(self, video_id):
        started = time.monotonic()
        with self._slots, tempfile.TemporaryDirectory(dir=DATA) as directory:
            try:
                file = self._ytdlp.download(video_id, directory)
            except DownloadError as error:
                log.warning("Could not download %s with yt-dlp %s: %s", video_id, self._ytdlp.version, error)
                if not error.unavailable:
                    threading.Thread(target=self._ytdlp.update, args=(UPDATE_AFTER_FAILURE_INTERVAL,), daemon=True).start()
                raise
            target = self._directory / (video_id + file.suffix)
            os.replace(file, target)
        log.info("Downloaded %s (%.1f MB) in %.1fs", target.name, target.stat().st_size / 1e6, time.monotonic() - started)
        self._evict(keep=target)
        return target

    def _evict(self, keep):
        with self._lock:
            files = sorted(self._directory.iterdir(), key=lambda file: file.stat().st_mtime, reverse=True)
            total = 0
            for file in files:
                total += file.stat().st_size
                if total > MAX_CACHE_BYTES and file != keep:
                    file.unlink()  # A response that is still sending it keeps its open handle.


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    ytdlp: YtDlp
    cache: AudioCache
    last_needed = float("-inf")

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"status": "ok", "ytDlp": self.ytdlp.version})
        elif self.path == "/check":
            error = self.ytdlp.test()
            self._json(503 if error else 200, {"ytDlp": self.ytdlp.version, "error": error})
        elif video_id := self._video_id("/audio/"):
            Handler.last_needed = time.monotonic()
            self._audio(video_id)
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        video_id = self._video_id("/prefetch/")
        if not video_id:
            self._json(404, {"error": "not found"})
            return
        needed = time.monotonic() - Handler.last_needed < PREFETCH_WINDOW
        if needed:
            threading.Thread(target=self._prefetch, args=(video_id,), daemon=True).start()
        self._json(202, {"prefetching": needed})

    def _video_id(self, prefix):
        video_id = self.path.removeprefix(prefix)
        return video_id if self.path.startswith(prefix) and VIDEO_ID.fullmatch(video_id) else None

    def _prefetch(self, video_id):
        try:
            self.cache.get(video_id)
        except DownloadError:
            pass  # Already logged.

    def _audio(self, video_id):
        try:
            content = self.cache.get(video_id).open("rb")
        except DownloadError as error:
            self._json(404 if error.unavailable else 502, {"error": str(error)})
            return

        with content:
            size = os.fstat(content.fileno()).st_size
            start = 0
            if match := re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", "")):
                start = int(match[1])
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

            self.send_response(206 if start else 200)
            self.send_header("Content-Type", MIME_TYPES[Path(content.name).suffix])
            self.send_header("Content-Length", str(size - start))
            self.send_header("Accept-Ranges", "bytes")
            if start:
                self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
            self.end_headers()
            content.seek(start)
            self.connection.settimeout(3600)  # Lavalink stops reading while a song is paused.
            try:
                shutil.copyfileobj(content, self.wfile, 256 * 1024)
            except (ConnectionError, TimeoutError):
                self.close_connection = True  # Skipped, stopped, or seeked (which opens a new request).

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_request(self, code="-", size="-"):
        if self.path != "/health":
            log.info("%s %s -> %s", self.command, self.path, code)


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), (ConnectionError, TimeoutError)):  # Lavalink hung up.
            super().handle_error(request, client_address)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    DATA.mkdir(parents=True, exist_ok=True)
    Handler.ytdlp = YtDlp()
    Handler.cache = AudioCache(Handler.ytdlp)
    log.info("Listening on port %d with yt-dlp %s", PORT, Handler.ytdlp.version)
    threading.Thread(target=Handler.ytdlp.update_forever, daemon=True).start()
    Server(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
