"""Keep a download's disposable thumbnail files out of the music folder."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional, Sequence

from download_settings import AAC_SOURCE_MIN_KBPS, AAC_SOURCE_MAX_KBPS, LOUDNESS_TARGET, TRUE_PEAK_CEILING

ARTWORK_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".avif")
ARTWORK_CACHE = ".playlist-sync-artwork-cache"
OUTPUT_MARKER = "APP_ARTWORK_OUTPUT\t"
FINAL_OUTPUT_MARKER = "APP_FINAL_OUTPUT\t"
SOURCE_AUDIO_MARKER = "APP_SOURCE_AUDIO\t"
PREFERRED_AUDIO = (f"bestaudio[acodec=mp4a.40.2][abr>={AAC_SOURCE_MIN_KBPS}]"
                   f"[abr<={AAC_SOURCE_MAX_KBPS}]")
METADATA_FIELDS = ("id", "extractor_key", "title", "track", "artist", "artists", "creator", "uploader",
                   "album", "album_artist", "release_date", "upload_date", "genre", "track_number", "disc_number",
                   "webpage_url", "original_url")


def output_directory(arguments: Sequence[str]) -> Optional[Path]:
    for index, argument in enumerate(arguments[:-1]):
        if argument in ("--output", "-o"):
            value = arguments[index + 1]
            if value.startswith("thumbnail:"):
                continue
            return Path(value).expanduser().parent.resolve()
    return None


class DownloadArtwork:
    """Own only staged thumbnails, preserving retry artwork beside cached audio.

    A failed conversion can leave useful audio behind. Its thumbnail is retained
    in an app-owned hidden cache for the next recovery pass, never as a loose
    image in the playlist. Existing unrelated images are never swept or deleted.
    """

    def __init__(self, arguments: Sequence[str]):
        self.arguments = list(arguments)
        self.directory = output_directory(arguments)
        self.output: Optional[Path] = None
        self.temporary = None
        self.existing_images: set[Path] = set()
        self.succeeded = False
        self.audio_profile = os.environ.get("APP_AUDIO_PROFILE", "")
        self.context: dict = {}
        self.archive_skip = False
        self.transfer_throttle = ""
        self.source_audio: dict = {}
        self.source_formats: list = []
        self.source_access_restricted = False
        self.metadata: dict = {}
        self.transfer_directory: Optional[Path] = None
        self.stop = Path(os.environ["SYNC_STOP_FILE"]) if os.environ.get("APP_IMMEDIATE_STOP") == "1" and os.environ.get("SYNC_STOP_FILE") else None

    def __enter__(self) -> DownloadArtwork:
        from download_settings import managed_download_arguments
        self.arguments = managed_download_arguments(self.arguments)
        if os.environ.get("NORMALIZE_TRACK_METADATA", "1") == "0":
            for index in range(len(self.arguments) - 4, -1, -1):
                if self.arguments[index:index + 2] == ["--replace-in-metadata", "title"]:
                    del self.arguments[index:index + 4]
        if self.directory is not None and self.audio_profile:
            if "--audio-format" in self.arguments:
                self.arguments[self.arguments.index("--audio-format") + 1] = "best"
            if "--format" in self.arguments:
                index = self.arguments.index("--format") + 1
                self.arguments[index] = PREFERRED_AUDIO + "/" + self.arguments[index]
            # Native originals may use a container such as WAV which
            # cannot remux cover streams or accept yt-dlp thumbnails.
            # Tag the verified final M4A instead.
            index = len(self.arguments) - 1 if self.arguments[-1].startswith(("http://", "https://")) else len(self.arguments)
            options = ["--no-embed-metadata", "--no-embed-thumbnail"]
            if "--embed-thumbnail" in self.arguments:
                options.append("--write-thumbnail")
            self.arguments[index:index] = options
            index = len(self.arguments) - 1 if self.arguments[-1].startswith(("http://", "https://")) else len(self.arguments)
            self.arguments[index:index] = ["--no-simulate", "--print", "after_move:" + FINAL_OUTPUT_MARKER + "%(filepath)j"]
            fields = ",".join(("format_id", "acodec", "abr", "asr", "audio_channels", "quality", "format_note", "ext", *METADATA_FIELDS))
            self.arguments[index:index] = ["--print", "before_dl:" + SOURCE_AUDIO_MARKER + "%(.{" + fields + "})j"]
        if self.directory is not None and self.audio_profile:
            from audio_qc import FORMATS_TEMPLATE
            index = len(self.arguments)-1 if self.arguments[-1].startswith(("http://", "https://")) else len(self.arguments)
            self.arguments[index:index] = ["--print", FORMATS_TEMPLATE]
        if self.directory is not None and "--embed-thumbnail" in self.arguments:
            self.existing_images = {path for path in self.directory.iterdir()
                                    if path.suffix.lower() in ARTWORK_EXTENSIONS}
            options = {"ignore_cleanup_errors": True} if os.name == "nt" else {}
            self.temporary = tempfile.TemporaryDirectory(prefix="playlist-sync-artwork-", **options)
            # A separate template is needed: --paths is ignored for absolute
            # output templates. Keep the default audio template unchanged.
            options = ["--output", "thumbnail:" + str(Path(self.temporary.name) / "%(id)s.%(ext)s"),
                       "--print", "before_dl:" + OUTPUT_MARKER + "%(filename)j"]
            index = len(self.arguments) - 1 if self.arguments[-1].startswith(("http://", "https://")) else len(self.arguments)
            self.arguments[index:index] = options
        return self

    def consume(self, line: str) -> bool:
        from audio_qc import FORMATS_MARKER, sanitize_format
        if line.startswith(FORMATS_MARKER):
            try:
                values = json.loads(line[len(FORMATS_MARKER):])
                if isinstance(values, list): self.source_formats = [sanitize_format(value) for value in values if isinstance(value, dict) and value.get("vcodec") == "none"][-128:]
            except ValueError:
                pass
            return True
        if line.startswith("WARNING:") and any(text in line.casefold() for text in ("formats have been skipped", "formats were skipped", "format is not available for this client")):
            self.source_access_restricted = True
        if line.startswith(SOURCE_AUDIO_MARKER):
            try:
                value = json.loads(line[len(SOURCE_AUDIO_MARKER):])
                if isinstance(value, dict):
                    self.metadata = {key: value[key] for key in METADATA_FIELDS if value.get(key) is not None}
                    from math import isfinite
                    self.source_audio = {key: str(value.get(key) or "") for key in ("format_id", "acodec", "format_note", "ext")}
                    for key in ("abr", "asr"):
                        try:
                            number = float(value.get(key))
                            self.source_audio[key] = number if isfinite(number) and 0 < number < 1_000_000 else None
                        except (ValueError, TypeError):
                            self.source_audio[key] = None
                self.source_audio = sanitize_format(self.source_audio)
            except ValueError:
                pass
            return True
        if "has already been recorded in the archive" in line:
            self.archive_skip = True
        marker = next((value for value in (OUTPUT_MARKER, FINAL_OUTPUT_MARKER) if line.startswith(value)), None)
        if marker is None:
            return False
        try:
            value = json.loads(line[len(marker):])
            if isinstance(value, str):
                output = Path(value).expanduser()
                if output.parent.resolve() == self.directory and not output.is_symlink():
                    self.output = self.directory / output.name
        except (ValueError, OSError):
            pass
        return True

    def finish(self, returncode: int) -> None:
        self.succeeded = returncode == 0
        if self.temporary is None or self.output is None or self.directory is None:
            return
        audio = self.output.with_suffix(".m4a")
        cache = self.directory / ARTWORK_CACHE
        if cache.is_symlink():
            return
        # yt-dlp initially writes thumbnails beside its temporary audio path,
        # even with a thumbnail-specific output template. On early failures
        # those files never reach staging. Own only new files for this exact
        # reported output, leaving all pre-existing images untouched.
        adjacent = [self.output.with_suffix(extension) for extension in ARTWORK_EXTENSIONS]
        adjacent = [path for path in adjacent if path not in self.existing_images
                    and path.is_file() and not path.is_symlink()]
        images = [path for path in Path(self.temporary.name).iterdir()
                  if path.is_file() and not path.is_symlink() and path.suffix.lower() in ARTWORK_EXTENSIONS]
        images.extend(adjacent)
        if returncode:
            # Retain retry material only when this exact reported output has
            # cached media. Orphan thumbnails disappear with the staging dir.
            has_audio = any(path.is_file() and not path.is_symlink() for path in (audio, self.output))
            if images and has_audio:
                cache.mkdir(exist_ok=True)
                image = sorted(images, key=lambda path: (path.suffix.lower() != ".png", path.name))[0]
                destination = cache / (audio.name + image.suffix.lower())
                if not destination.is_symlink():
                    shutil.copy2(image, destination)
            for path in adjacent:
                path.unlink()
        elif audio.is_file() and not audio.is_symlink():
            from audio_metadata import read_mp4_metadata
            from mutagen import MutagenError
            try:
                tags, _ = read_mp4_metadata(audio, "ffmpeg")
                if not tags.get("covr"):
                    return
            except (MutagenError, OSError):
                return
            for extension in ARTWORK_EXTENSIONS:
                cached = cache / (audio.name + extension)
                if cached.is_file() and not cached.is_symlink():
                    cached.unlink()

    def __exit__(self, *exc) -> None:
        try:
            if exc[0] is None and self.succeeded and self.audio_profile:
                from audio_processing import AudioProcessingError, process_audio
                from sync_events import emit
                if self.output is None:
                    if self.archive_skip:
                        return
                    raise AudioProcessingError("The finished audio path could not be verified. Run again to retry.")
                audio = self.output
                context = {**self.context, "title": self.context.get("title", audio.stem)}
                emit("audioProcessing", **context, phase="Checking and finishing audio…")
                metadata = dict(self.metadata)
                if self.context.get("sourceURL"):
                    metadata.setdefault("webpage_url", self.context["sourceURL"])
                images = list(Path(self.temporary.name).iterdir()) if self.temporary else []
                images += [audio.with_suffix(extension) for extension in ARTWORK_EXTENSIONS]
                images += [audio.parent / ARTWORK_CACHE / (audio.with_suffix(suffix).name + extension)
                           for suffix in (".m4a", ".flac") for extension in ARTWORK_EXTENSIONS]
                images = sorted((path for path in images if path.is_file() and not path.is_symlink()
                                 and path.suffix.lower() in ARTWORK_EXTENSIONS),
                                key=lambda path: (path.suffix.lower() != ".png", path.name))
                try:
                    result = process_audio(audio, profile=self.audio_profile,
                                           target_lufs=float(os.environ.get("APP_TARGET_LUFS", str(LOUDNESS_TARGET))),
                                           peak_ceiling=float(os.environ.get("APP_PEAK_CEILING_DBTP", str(TRUE_PEAK_CEILING))),
                                           ffmpeg=os.environ.get("FFMPEG_LOCATION", "ffmpeg"), source_stream={**self.source_audio, "formats": self.source_formats, "access_restricted": self.source_access_restricted, "selection_policy": "prefer_aac_256"},
                                           download_metadata=metadata, artwork=images[0] if images else None,
                                           stop=self.stop, on_waveform=lambda peaks: emit("audioWaveform", **context, waveform=peaks))
                except Exception:
                    self.finish(1)  # Keep staged artwork with the retryable native source.
                    raise
                self.output = Path(result["output_path"])
                self.finish(0)
                measured = result["output"]
                source = result.get("source_stream", {})
                source_text = str(source.get("acodec") or "Codec unreported")
                source_text += f" · {source['abr']:g} kbps" if source.get("abr") else " · Bitrate unreported"
                if source.get("asr"): source_text += f" · {source['asr'] / 1000:g} kHz"
                emit("audioAnalysis", **context, status=result["status"], profile=result["profile"],
                     loudness="Unmeasurable" if measured["integrated_lufs"] is None else f"{measured['integrated_lufs']:.1f} LUFS",
                     truePeak="Unmeasurable" if measured["true_peak_dbtp"] is None else f"{measured['true_peak_dbtp']:.1f} dBTP",
                     codec=measured["codec"], sampleRate=f"{measured['sample_rate'] / 1000:g} kHz",
                     source=source_text,
                     warnings=" ".join(result["warnings"]), reportID=result["report_id"],
                     outputStatus=result.get("output_status", "check_only"),
                     eq=f"Bass {result['eq_db']['bass']:+g} dB · Treble {result['eq_db']['high']:+g} dB")
        finally:
            if self.temporary is not None:
                self.temporary.cleanup()
