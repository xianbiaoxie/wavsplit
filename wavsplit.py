#!/usr/bin/env python3
"""wavsplit — split a long 16-bit PCM WAV into numbered segments.

Pure Python standard library. Built for ambience-channel creators who record
one long take and need fixed-length (or hand-picked) pieces, each with an
optional linear fade-in / fade-out, without ever touching the original file.

CLI:
    python3 wavsplit.py rain.wav --segment 10:00 --fade-in 2 --fade-out 2
    python3 wavsplit.py rain.wav --at 1:30 --at 4:00 --dry-run

API:
    from wavsplit import split_wav
    plan = split_wav("rain.wav", segment_seconds=600, fade_in=2, fade_out=2)
"""

from __future__ import annotations

import argparse
import array
import math
import os
import sys
import wave
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "SegmentPlan",
    "WavSplitError",
    "format_time",
    "main",
    "parse_time",
    "plan_segments",
    "split_wav",
]

__version__ = "0.1.0"

_CHUNK_FRAMES = 65_536


class WavSplitError(ValueError):
    """Raised for invalid input files or invalid split parameters."""


@dataclass(frozen=True)
class SegmentPlan:
    """One planned (or written) output segment."""

    index: int  # 1-based
    start_frame: int
    end_frame: int  # exclusive
    sample_rate: int
    output_path: Path

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame

    @property
    def start_seconds(self) -> float:
        return self.start_frame / self.sample_rate

    @property
    def end_seconds(self) -> float:
        return self.end_frame / self.sample_rate

    @property
    def duration_seconds(self) -> float:
        return self.frames / self.sample_rate


def parse_time(value: str | float | int) -> float:
    """Parse seconds, ``MM:SS`` or ``HH:MM:SS`` (fraction allowed) to seconds.

    >>> parse_time("90"), parse_time("1:30"), parse_time("1:02:03.5")
    (90.0, 90.0, 3723.5)
    """
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise WavSplitError("empty time value")
        parts = text.split(":")
        if len(parts) > 3:
            raise WavSplitError(f"invalid time value: {value!r}")
        try:
            numbers = [float(p) for p in parts]
        except ValueError:
            raise WavSplitError(f"invalid time value: {value!r}") from None
        if any(n < 0 for n in numbers):
            raise WavSplitError(f"time value must not be negative: {value!r}")
        # Minutes/seconds fields after the first must be < 60.
        if any(n >= 60 for n in numbers[1:]):
            raise WavSplitError(f"minutes/seconds field out of range: {value!r}")
        seconds = 0.0
        for n in numbers:
            seconds = seconds * 60 + n
    if not math.isfinite(seconds):
        raise WavSplitError(f"time value must be finite: {value!r}")
    return seconds


def format_time(seconds: float) -> str:
    """Format seconds as ``HH:MM:SS.mmm``."""
    if seconds < 0:
        raise WavSplitError("cannot format a negative time")
    total_ms = round(seconds * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def plan_segments(
    total_frames: int,
    sample_rate: int,
    *,
    segment_seconds: float | None = None,
    split_points: list[float] | tuple[float, ...] | None = None,
) -> list[tuple[int, int]]:
    """Return ``(start_frame, end_frame)`` pairs covering the whole file.

    Exactly one of ``segment_seconds`` (fixed length; the last piece may be
    shorter) or ``split_points`` (cut positions in seconds) must be given.
    Cut positions are rounded to the nearest frame.
    """
    if total_frames <= 0:
        raise WavSplitError("input WAV contains no audio frames")
    if sample_rate <= 0:
        raise WavSplitError("sample rate must be positive")
    if (segment_seconds is None) == (split_points is None):
        raise WavSplitError(
            "give exactly one of segment_seconds or split_points"
        )

    if segment_seconds is not None:
        if not math.isfinite(segment_seconds) or segment_seconds <= 0:
            raise WavSplitError("segment length must be a positive number of seconds")
        step = round(segment_seconds * sample_rate)
        if step < 1:
            raise WavSplitError("segment length rounds to less than one frame")
        bounds = list(range(0, total_frames, step)) + [total_frames]
    else:
        assert split_points is not None
        if not split_points:
            raise WavSplitError("split_points must contain at least one time")
        duration = total_frames / sample_rate
        frames: list[int] = []
        for point in split_points:
            if not math.isfinite(point) or point <= 0 or point >= duration:
                raise WavSplitError(
                    f"split point {point!r}s is outside the recording "
                    f"(0, {duration:.3f}s)"
                )
            frame = round(point * sample_rate)
            if frame <= 0 or frame >= total_frames:
                raise WavSplitError(
                    f"split point {point!r}s rounds outside the recording"
                )
            frames.append(frame)
        if len(set(frames)) != len(frames):
            raise WavSplitError("split points must be distinct (after frame rounding)")
        bounds = [0, *sorted(frames), total_frames]

    return list(zip(bounds, bounds[1:]))


def _validate_fade(name: str, seconds: float) -> None:
    if not math.isfinite(seconds) or seconds < 0:
        raise WavSplitError(f"{name} must be a non-negative number of seconds")


def _apply_fades(
    samples: array.array,
    *,
    channels: int,
    segment_frames: int,
    frame_offset: int,
    fade_in_frames: int,
    fade_out_frames: int,
) -> array.array:
    """Apply linear fades in place to one chunk of interleaved samples.

    ``frame_offset`` is the chunk's first frame within its segment. The very
    first frame of a fade-in and the very last frame of a fade-out land on
    exactly 0. Fades longer than the segment are clamped to its length;
    where fade-in and fade-out overlap, their gains multiply.
    """
    fade_in = min(fade_in_frames, segment_frames)
    fade_out = min(fade_out_frames, segment_frames)
    if fade_in == 0 and fade_out == 0:
        return samples
    chunk_frames = len(samples) // channels
    for i in range(chunk_frames):
        pos = frame_offset + i
        gain = 1.0
        if fade_in and pos < fade_in:
            gain *= pos / fade_in
        remaining = segment_frames - 1 - pos
        if fade_out and remaining < fade_out:
            gain *= remaining / fade_out
        if gain == 1.0:
            continue
        base = i * channels
        for ch in range(channels):
            value = round(samples[base + ch] * gain)
            samples[base + ch] = max(-32768, min(32767, value))
    return samples


def split_wav(
    input_path: str | os.PathLike[str],
    *,
    segment_seconds: float | None = None,
    split_points: list[float] | tuple[float, ...] | None = None,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    output_dir: str | os.PathLike[str] | None = None,
    prefix: str | None = None,
    dry_run: bool = False,
) -> list[SegmentPlan]:
    """Split a 16-bit PCM WAV file into numbered segment files.

    Outputs are named ``<prefix>_001.wav``, ``<prefix>_002.wav``, ... in
    ``output_dir`` (default: ``<input_stem>_split/`` next to the input).
    Existing files are never overwritten: if any planned output already
    exists (or would be the input file itself), ``FileExistsError`` is
    raised before anything is written. With ``dry_run=True`` the plan is
    returned and nothing is created — not even the output directory.

    The input is streamed segment by segment, so memory use stays small
    even for multi-hour recordings.
    """
    _validate_fade("fade_in", fade_in)
    _validate_fade("fade_out", fade_out)

    src = Path(input_path)
    if not src.is_file():
        raise WavSplitError(f"input file not found: {src}")
    if prefix is not None and (not prefix or "/" in prefix or "\\" in prefix):
        raise WavSplitError("prefix must be a plain file-name stem, without path separators")

    try:
        reader = wave.open(str(src), "rb")
    except (wave.Error, EOFError) as exc:
        raise WavSplitError(f"not a readable WAV file: {src} ({exc})") from exc

    with reader:
        channels = reader.getnchannels()
        sampwidth = reader.getsampwidth()
        sample_rate = reader.getframerate()
        total_frames = reader.getnframes()
        comptype = reader.getcomptype()
        if comptype != "NONE":
            raise WavSplitError(
                f"compressed WAV is not supported (comptype={comptype!r}); "
                "convert to uncompressed PCM first"
            )
        if sampwidth != 2:
            raise WavSplitError(
                f"only 16-bit PCM WAV is supported, got {sampwidth * 8}-bit; "
                "convert the file to 16-bit PCM first"
            )
        if channels < 1:
            raise WavSplitError("input WAV reports zero channels")

        spans = plan_segments(
            total_frames,
            sample_rate,
            segment_seconds=segment_seconds,
            split_points=split_points,
        )

        out_dir = (
            Path(output_dir)
            if output_dir is not None
            else src.parent / f"{src.stem}_split"
        )
        stem = prefix if prefix is not None else src.stem
        width = max(3, len(str(len(spans))))
        plan = [
            SegmentPlan(
                index=i + 1,
                start_frame=start,
                end_frame=end,
                sample_rate=sample_rate,
                output_path=out_dir / f"{stem}_{i + 1:0{width}d}.wav",
            )
            for i, (start, end) in enumerate(spans)
        ]

        if dry_run:
            return plan

        # Refuse to overwrite anything — checked for every segment up front,
        # so a conflict never leaves a half-written set behind.
        src_resolved = src.resolve()
        for seg in plan:
            if seg.output_path.resolve() == src_resolved:
                raise FileExistsError(
                    f"refusing to overwrite the input file: {seg.output_path}"
                )
            if seg.output_path.exists():
                raise FileExistsError(
                    f"refusing to overwrite existing file: {seg.output_path} "
                    "(choose another --out-dir/--prefix or remove it first)"
                )

        out_dir.mkdir(parents=True, exist_ok=True)
        fade_in_frames = round(fade_in * sample_rate)
        fade_out_frames = round(fade_out * sample_rate)

        created: list[Path] = []
        try:
            for seg in plan:
                reader.setpos(seg.start_frame)
                remaining = seg.frames
                written = 0
                with wave.open(str(seg.output_path), "wb") as writer:
                    created.append(seg.output_path)
                    writer.setnchannels(channels)
                    writer.setsampwidth(2)
                    writer.setframerate(sample_rate)
                    while remaining > 0:
                        want = min(_CHUNK_FRAMES, remaining)
                        raw = reader.readframes(want)
                        got = len(raw) // (2 * channels)
                        if got == 0:
                            raise WavSplitError(
                                f"unexpected end of input at frame "
                                f"{seg.start_frame + written}"
                            )
                        samples = array.array("h")
                        samples.frombytes(raw[: got * 2 * channels])
                        if sys.byteorder == "big":  # WAV samples are little-endian
                            samples.byteswap()
                        _apply_fades(
                            samples,
                            channels=channels,
                            segment_frames=seg.frames,
                            frame_offset=written,
                            fade_in_frames=fade_in_frames,
                            fade_out_frames=fade_out_frames,
                        )
                        if sys.byteorder == "big":
                            samples.byteswap()
                        writer.writeframes(samples.tobytes())
                        written += got
                        remaining -= got
        except BaseException:
            # Don't leave a partial set that looks like a finished split.
            for path in created:
                path.unlink(missing_ok=True)
            raise

    return plan


def _parse_at_values(values: list[str]) -> list[float]:
    points: list[float] = []
    for value in values:
        for piece in value.split(","):
            piece = piece.strip()
            if piece:
                points.append(parse_time(piece))
    return points


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wavsplit",
        description=(
            "Split a long 16-bit PCM WAV into numbered segments, each with an "
            "optional linear fade-in/fade-out. The original is never modified "
            "and existing outputs are never overwritten."
        ),
    )
    parser.add_argument("input", help="input WAV file (16-bit PCM, uncompressed)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--segment",
        metavar="TIME",
        help="fixed segment length, e.g. 600, 10:00 or 0:10:00 "
        "(the last segment may be shorter)",
    )
    group.add_argument(
        "--at",
        metavar="TIME",
        action="append",
        help="cut point, e.g. --at 1:30 --at 4:00 (repeatable; "
        "comma-separated values also work: --at 90,240)",
    )
    parser.add_argument(
        "--fade-in", metavar="SECONDS", type=float, default=0.0,
        help="linear fade-in at the start of every segment (default: 0)",
    )
    parser.add_argument(
        "--fade-out", metavar="SECONDS", type=float, default=0.0,
        help="linear fade-out at the end of every segment (default: 0)",
    )
    parser.add_argument(
        "--out-dir", metavar="DIR",
        help="output directory (default: <input_stem>_split/ next to the input)",
    )
    parser.add_argument(
        "--prefix", metavar="NAME",
        help="output file-name stem (default: input file stem)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="print the split plan and write nothing",
    )
    parser.add_argument(
        "--version", action="version", version=f"wavsplit {__version__}"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        plan = split_wav(
            args.input,
            segment_seconds=parse_time(args.segment) if args.segment else None,
            split_points=_parse_at_values(args.at) if args.at else None,
            fade_in=args.fade_in,
            fade_out=args.fade_out,
            output_dir=args.out_dir,
            prefix=args.prefix,
            dry_run=args.dry_run,
        )
    except (WavSplitError, FileExistsError, OSError) as exc:
        print(f"wavsplit: error: {exc}", file=sys.stderr)
        return 2

    verb = "would write" if args.dry_run else "wrote"
    for seg in plan:
        print(
            f"{seg.index:>3}. {format_time(seg.start_seconds)} -> "
            f"{format_time(seg.end_seconds)} "
            f"({seg.duration_seconds:.3f}s)  {verb} {seg.output_path}"
        )
    total = plan[-1].end_seconds if plan else 0.0
    print(
        f"{len(plan)} segment(s), {format_time(total)} total"
        + (" (dry run — nothing written)" if args.dry_run else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
