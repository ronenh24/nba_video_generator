#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable


# upload_videos.py exit code: video uploaded, thumbnail didn't.
EXIT_THUMBNAIL_FAILED = 2

DEFAULT_MUSIC_DIRECTORY = (
    Path.home() / "Videos" / "nba_videos" / "music"
)
MUSIC_EXTENSIONS = {
    ".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm",
}


def _configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _ffmpeg_tools(ffmpeg_path: str | None = None) -> tuple[Path, Path]:
    configured_ffmpeg = ffmpeg_path or os.environ.get("FFMPEG_PATH")
    if configured_ffmpeg:
        ffmpeg = Path(configured_ffmpeg).expanduser()
        if not ffmpeg.is_file():
            raise FileNotFoundError(f"FFmpeg not found: {ffmpeg}")
    else:
        bundled_ffmpeg = (
            Path(__file__).resolve().parents[1]
            / "ffmpeg-9.0.2-essentials_build"
            / "bin"
            / "ffmpeg.exe"
        )
        ffmpeg = bundled_ffmpeg if bundled_ffmpeg.is_file() else Path(
            shutil.which("ffmpeg") or ""
        )
        if not str(ffmpeg) or not ffmpeg.is_file():
            raise FileNotFoundError(
                "FFmpeg not found. Set FFMPEG_PATH or install FFmpeg."
            )

    ffprobe_name = "ffprobe.exe" if ffmpeg.suffix.lower() == ".exe" else "ffprobe"
    ffprobe = ffmpeg.with_name(ffprobe_name)
    if not ffprobe.is_file():
        path_probe = shutil.which("ffprobe")
        if path_probe:
            ffprobe = Path(path_probe)
        else:
            raise FileNotFoundError(f"FFprobe not found beside FFmpeg: {ffprobe}")
    return ffmpeg, ffprobe


def _has_audio_stream(ffprobe: Path, media_file: Path) -> bool:
    result = subprocess.run(
        [
            str(ffprobe), "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=index", "-of", "csv=p=0",
            str(media_file),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return bool(result.stdout.strip())


def _media_duration(ffprobe: Path, media_file: Path) -> float:
    result = subprocess.run(
        [
            str(ffprobe), "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(media_file),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    try:
        duration = float(result.stdout.strip())
    except ValueError as exc:
        raise RuntimeError(f"Could not determine video duration: {media_file}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(f"Invalid video duration for {media_file}: {duration}")
    return duration


def _is_short_format(ffprobe: Path, media_file: Path) -> bool:
    result = subprocess.run(
        [
            str(ffprobe), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0",
            str(media_file),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    try:
        width, height = (int(value) for value in result.stdout.strip().split("x"))
    except ValueError as exc:
        raise RuntimeError(
            f"Could not determine video dimensions: {media_file}"
        ) from exc
    return height >= width and _media_duration(ffprobe, media_file) <= 180


def _silent_intervals(
    ffmpeg: Path,
    ffprobe: Path,
    video: Path,
    duration: float,
    has_audio: bool | None = None,
) -> list[tuple[float, float]]:
    if has_audio is None:
        has_audio = _has_audio_stream(ffprobe, video)
    if not has_audio:
        return [(0.0, duration)]

    result = subprocess.run(
        [
            str(ffmpeg), "-hide_banner", "-nostats", "-i", str(video),
            "-af", "silencedetect=noise=-50dB:d=0.5", "-f", "null",
            os.devnull,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    intervals: list[tuple[float, float]] = []
    silence_start = None
    for line in result.stderr.splitlines():
        start_match = re.search(r"silence_start:\s*(-?\d+(?:\.\d+)?)", line)
        if start_match:
            silence_start = max(0.0, float(start_match.group(1)))
        end_match = re.search(r"silence_end:\s*(-?\d+(?:\.\d+)?)", line)
        if end_match and silence_start is not None:
            silence_end = min(duration, float(end_match.group(1)))
            if silence_end > silence_start:
                intervals.append((silence_start, silence_end))
            silence_start = None
    if silence_start is not None and duration > silence_start:
        intervals.append((silence_start, duration))
    return intervals


def _add_music_to_silent_parts(
    video: Path,
    music_files: list[Path],
    ffmpeg: Path,
    ffprobe: Path,
) -> Path | None:
    duration = _media_duration(ffprobe, video)
    has_audio = _has_audio_stream(ffprobe, video)
    intervals = _silent_intervals(ffmpeg, ffprobe, video, duration, has_audio)
    if not intervals:
        return None

    music = random.choice(music_files)
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{video.stem}_music_",
        suffix=video.suffix,
        dir=video.parent,
    )
    os.close(file_descriptor)
    temporary_video = Path(temporary_name)
    try:
        command = [str(ffmpeg), "-y", "-loglevel", "error", "-i", str(video)]
        if has_audio:
            enabled_intervals = "+".join(
                f"between(t\\,{start:.3f}\\,{end:.3f})"
                for start, end in intervals
            )
            command.extend([
                "-stream_loop", "-1", "-i", str(music),
                "-filter_complex",
                f"[1:a:0]volume=0:enable='not({enabled_intervals})',"
                f"volume=0.20:enable='{enabled_intervals}'[music];"
                "[0:a:0][music]amix=inputs=2:duration=first:"
                "dropout_transition=0:normalize=0[aout]",
                "-map", "0:v:0", "-map", "[aout]",
            ])
        else:
            command.extend([
                "-stream_loop", "-1", "-i", str(music),
                "-af", "volume=0.20", "-map", "0:v:0", "-map", "1:a:0",
            ])
        command.extend([
            "-t", f"{duration:.3f}", "-c:v", "copy", "-c:a", "aac",
            "-b:a", "192k", "-movflags", "+faststart", str(temporary_video),
        ])
        subprocess.run(command, check=True)
    except Exception:
        temporary_video.unlink(missing_ok=True)
        raise
    print(
        f"Added {music.name} to {len(intervals)} silent section(s) "
        f"in {video.name}."
    )
    return temporary_video


def upload_videos(
    video_directory: str,
    client_secrets_file: str,
    playlists: list[str] | None = None,
    privacy_status: str = "private",
    delete_uploaded: bool = False,
    music_directory: str | None = None,
    ffmpeg_path: str | None = None,
    dispute_claims: bool = False,
    before_first_dispute: Callable[[], None] | None = None,
    invite_collaborators: bool = False,
    before_collaborator_accept: Callable[[list[dict[str, str]]], None] | None = None,
) -> int:
    """Upload MP4s from a folder, with optional descriptions and thumbnails."""
    _configure_console_encoding()
    if invite_collaborators and before_collaborator_accept is None:
        raise ValueError(
            "A channel-confirmation callback is required when inviting collaborators."
        )
    video_dir = Path(video_directory).expanduser().resolve(strict=True)
    secrets_path = Path(client_secrets_file).expanduser().resolve(strict=True)
    if not video_dir.is_dir():
        raise NotADirectoryError(f"Upload folder is not a directory: {video_dir}")
    if not secrets_path.is_file():
        raise FileNotFoundError(f"Client secrets file not found: {secrets_path}")
    if privacy_status not in {"private", "unlisted", "public"}:
        raise ValueError("Privacy must be private, unlisted, or public.")

    music_dir = Path(music_directory).expanduser() if music_directory else DEFAULT_MUSIC_DIRECTORY
    music_dir = music_dir.resolve(strict=True)
    if not music_dir.is_dir():
        raise NotADirectoryError(f"Music folder is not a directory: {music_dir}")
    ffmpeg, ffprobe = _ffmpeg_tools(ffmpeg_path)
    music_files = sorted(
        path for path in music_dir.iterdir()
        if path.is_file() and path.suffix.lower() in MUSIC_EXTENSIONS
        and _has_audio_stream(ffprobe, path)
    )
    if not music_files:
        raise FileNotFoundError(
            f"No supported audio tracks found in {music_dir}."
        )

    videos = sorted(
        (
            path for path in video_dir.iterdir()
            if path.is_file() and path.suffix.lower() == ".mp4"
        ),
        key=lambda path: path.stat().st_mtime,
    )
    if not videos:
        raise FileNotFoundError(f"No MP4 videos found in {video_dir}.")
    short_videos = {
        video: _is_short_format(ffprobe, video)
        for video in videos
    }

    secrets_key = hashlib.sha256(
        str(secrets_path).casefold().encode("utf-8")
    ).hexdigest()[:16]
    token_dir = Path.home() / ".nba_video_generator" / "tokens"
    token_dir.mkdir(parents=True, exist_ok=True)
    token_file = token_dir / f"youtube-{secrets_key}.json"
    upload_script = Path(__file__).with_name("upload_videos.py")
    thumbnail_dir = video_dir # / "thumbnails"
    playlist_ids = ["PLMUQgUVnh3jw"] if playlists is None else playlists
    failures = []
    channel_confirmed = False
    claim_submissions_enabled = dispute_claims
    successful_uploads = 0
    uploaded_videos_for_claims: list[tuple[Path, str]] = []
    uploaded_video_ids_for_invites: list[str] = []

    print(f"Found {len(videos)} MP4 video(s).")
    for number, video in enumerate(videos, 1):
        print(f"\n{'=' * 60}\nUploading {number}/{len(videos)}\nFile: {video.name}\n{'=' * 60}")
        description_file = video.with_name(f"{video.stem} description.txt")
        description = ""
        if description_file.is_file():
            description = description_file.read_text(encoding="utf-8")
        description = "#nba\n\n" + description
        thumbnail = thumbnail_dir / f"{video.stem}.jpg"

        temporary_video = _add_music_to_silent_parts(
            video, music_files, ffmpeg, ffprobe
        )
        upload_file = temporary_video or video
        command = [
            sys.executable,
            str(upload_script),
            "--file", str(upload_file),
            "--client-secrets", str(secrets_path),
            "--token-file", str(token_file),
            "--title", video.stem,
            "--description", description,
            "--keywords", "nba",
            "--privacyStatus", privacy_status,
        ]
        if playlist_ids:
            command.extend(["--playlists", *playlist_ids])
        if thumbnail.is_file():
            command.extend(["--thumbnail", str(thumbnail)])
            print(f"Thumbnail: {thumbnail.name}")
        else:
            print("Thumbnail: none found")

        environment = os.environ.copy()
        environment["PYTHONIOENCODING"] = "utf-8"
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=environment,
                check=False,
            )
        finally:
            if temporary_video is not None:
                temporary_video.unlink(missing_ok=True)
        if result.stdout:
            print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
        if result.stderr:
            print(result.stderr, end="" if result.stderr.endswith("\n") else "\n", file=sys.stderr)

        if result.returncode in (0, EXIT_THUMBNAIL_FAILED):
            successful_uploads += 1
            print(f"Upload completed: {video.name}")
            if claim_submissions_enabled and short_videos[video]:
                print(
                    f"Skipping copyright claims and monetization for Short: "
                    f"{video.name}"
                )
            needs_video_id = invite_collaborators or (
                claim_submissions_enabled and not short_videos[video]
            )
            video_id_match = (
                re.search(
                    r"^Video ID:\s*(\S+)\s*$",
                    (result.stdout or ""),
                    re.MULTILINE,
                )
                if needs_video_id
                else None
            )
            if invite_collaborators:
                if video_id_match:
                    uploaded_video_ids_for_invites.append(video_id_match.group(1))
                else:
                    failures.append(
                        f"{video.name} (missing uploaded video ID for collaborator invite)"
                    )
                    print("Could not determine the uploaded video ID for an invite.")
            if claim_submissions_enabled and not short_videos[video]:
                if video_id_match:
                    uploaded_videos_for_claims.append(
                        (video, video_id_match.group(1))
                    )
                else:
                    failures.append(f"{video.name} (missing uploaded video ID)")
                    print("Could not determine the uploaded video ID.")
            if result.returncode == EXIT_THUMBNAIL_FAILED:
                print("Thumbnail was not set; local files were kept.")
            elif delete_uploaded:
                video.unlink()
                description_file.unlink(missing_ok=True)
                thumbnail.unlink(missing_ok=True)
        else:
            failures.append(video.name)
            print(f"Upload FAILED: {video.name}; continuing to next video.")

    if claim_submissions_enabled and uploaded_videos_for_claims:
        from nba_video_generator.youtube_upload_scripts.dispute_claim import (
            dispute_claim,
            enable_ads_and_submit_rating,
            studio_session,
        )

        time.sleep(180)

        print("\nAll uploads finished. Processing copyright claims and monetization.")
        with studio_session() as claim_driver:
            for video, video_id in uploaded_videos_for_claims:
                print(f"\nProcessing claims and monetization: {video.name}")
                if before_first_dispute is not None and not channel_confirmed:
                    try:
                        before_first_dispute()
                        channel_confirmed = True
                    except Exception as exc:
                        claim_submissions_enabled = False
                        failures.append(
                            f"{video.name} (channel confirmation: {exc})"
                        )
                        print(
                            "Channel was not confirmed; skipping remaining "
                            "claim and monetization steps."
                        )
                        break

                try:
                    outcome = dispute_claim(claim_driver, video_id)
                    print(f"Claim dispute outcome: {outcome}")
                except Exception as exc:
                    failures.append(f"{video.name} (claim dispute: {exc})")
                    print(f"Claim dispute FAILED for {video.name}: {exc}")

                try:
                    outcome = enable_ads_and_submit_rating(
                        claim_driver,
                        video_id,
                        timeout_seconds=30,
                    )
                    print(f"Monetization outcome: {outcome}")
                except Exception as exc:
                    failures.append(f"{video.name} (monetization: {exc})")
                    print(f"Monetization FAILED for {video.name}: {exc}")

    if invite_collaborators and uploaded_video_ids_for_invites:
        from nba_video_generator.youtube_upload_scripts.dispute_claim import (
            invite_collaborators as create_collaborator_invites,
            studio_session,
        )

        print("\nCreating collaborator invites for successfully uploaded videos.")
        try:
            if before_collaborator_accept is None:
                raise ValueError(
                    "A channel-confirmation callback is required when inviting collaborators."
                )
            with studio_session() as invite_driver:
                create_collaborator_invites(
                    invite_driver,
                    uploaded_video_ids_for_invites,
                    before_accept=before_collaborator_accept,
                )
        except Exception as exc:
            failures.append(f"collaborator invites: {exc}")
            print(f"Collaborator invite processing FAILED: {exc}")

    if failures:
        raise RuntimeError(
            f"Upload or post-upload step failed for {len(failures)} item(s): "
            f"{', '.join(failures)}"
        )
    print(f"\nAll {len(videos)} video(s) uploaded successfully.")
    return len(videos)


def process_existing_video_claims(video_ids: list[str]) -> int:
    """Dispute claims and configure monetization for already-uploaded videos."""
    if not video_ids:
        raise ValueError("Provide at least one YouTube video ID.")
    if len(set(video_ids)) != len(video_ids):
        raise ValueError("A YouTube video ID can only be processed once.")
    for video_id in video_ids:
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            raise ValueError(f"Invalid YouTube video ID: {video_id}")

    from nba_video_generator.youtube_upload_scripts.dispute_claim import (
        dispute_claim,
        enable_ads_and_submit_rating,
        studio_session,
    )

    failures = []
    with studio_session() as driver:
        for video_id in video_ids:
            print(f"\nProcessing claims and monetization for {video_id}.")
            try:
                print(f"Claim dispute outcome: {dispute_claim(driver, video_id)}")
            except Exception as exc:
                failures.append(f"{video_id} (claim dispute: {exc})")
                print(f"Claim dispute FAILED for {video_id}: {exc}")

            try:
                print(
                    "Monetization outcome: "
                    f"{enable_ads_and_submit_rating(driver, video_id, timeout_seconds=30)}"
                )
            except Exception as exc:
                failures.append(f"{video_id} (monetization: {exc})")
                print(f"Monetization FAILED for {video_id}: {exc}")

    if failures:
        raise RuntimeError(
            f"Claim-dispute step failed for {len(failures)} video(s): "
            f"{', '.join(failures)}"
        )
    return len(video_ids)


if __name__ == '__main__':
    import argparse

    _configure_console_encoding()
    parser = argparse.ArgumentParser(
        description="Upload videos or process claims for existing YouTube videos."
    )
    parser.add_argument(
        "--folder",
        default=os.getcwd(),
        help="Folder containing MP4 files (default: current directory)",
    )
    parser.add_argument(
        "--client-secrets",
        help="Google OAuth client secrets JSON file",
    )
    parser.add_argument(
        "--dispute-video-ids",
        nargs="+",
        help="Process claims for existing video IDs without uploading them",
    )
    parser.add_argument(
        "--playlists",
        nargs='+',
        type=str,
        default=["PLMUQgUVnh3jw"],
        help="Optional list of YouTube playlist IDs to add the video to (e.g., --playlists PL1 PL2)"
    )
    parser.add_argument(
        "--privacy",
        choices=("private", "unlisted", "public"),
        default="private",
        help="Video privacy status",
    )
    parser.add_argument(
        "--delete-uploaded",
        action="store_true",
        help="Delete videos and descriptions after a successful upload",
    )
    parser.add_argument(
        "--dispute-claims",
        action="store_true",
        help="Automatically submit fair-use disputes for copyright claims",
    )
    parser.add_argument(
        "--music-folder",
        default=str(DEFAULT_MUSIC_DIRECTORY),
        help="Folder of licensed audio tracks used in silent video sections",
    )

    args = parser.parse_args()

    if args.dispute_video_ids:
        process_existing_video_claims(args.dispute_video_ids)
        raise SystemExit(0)
    if not args.client_secrets:
        parser.error("--client-secrets is required when uploading videos.")

    upload_videos(
        args.folder,
        args.client_secrets,
        args.playlists,
        args.privacy,
        args.delete_uploaded,
        args.music_folder,
        dispute_claims=args.dispute_claims,
    )
