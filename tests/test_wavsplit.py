"""Tests for wavsplit. Run from the project root:

    python3 -m unittest discover -s tests -v

All test WAV files are generated on the fly with the standard library.
"""

import array
import hashlib
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wavsplit import (  # noqa: E402
    WavSplitError,
    main,
    parse_time,
    plan_segments,
    split_wav,
)

RATE = 8000


def write_wav(path, seconds, *, rate=RATE, channels=1, sampwidth=2, amplitude=10000):
    frames = round(seconds * rate)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sampwidth)
        w.setframerate(rate)
        if sampwidth == 2:
            samples = array.array("h", [amplitude] * frames * channels)
            if sys.byteorder == "big":
                samples.byteswap()
            w.writeframes(samples.tobytes())
        elif sampwidth == 1:  # 8-bit WAV samples are unsigned, centred on 128
            w.writeframes(bytes([200]) * frames * channels)
        else:  # 24-bit
            w.writeframes(b"\x00\x10\x00" * frames * channels)
    return path


def read_samples(path):
    with wave.open(str(path), "rb") as w:
        params = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
        raw = w.readframes(w.getnframes())
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()
    return params, samples


class WavSplitTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class TestSplitByDuration(WavSplitTestCase):
    def test_segment_count_and_durations(self):
        src = write_wav(self.dir / "rain.wav", 5.0)
        plan = split_wav(src, segment_seconds=2.0, output_dir=self.dir / "out")
        self.assertEqual(len(plan), 3)
        self.assertEqual([p.duration_seconds for p in plan], [2.0, 2.0, 1.0])
        self.assertEqual(
            [p.output_path.name for p in plan],
            ["rain_001.wav", "rain_002.wav", "rain_003.wav"],
        )
        for seg, expected_frames in zip(plan, [16000, 16000, 8000]):
            (channels, sampwidth, rate, frames), _ = read_samples(seg.output_path)
            self.assertEqual((channels, sampwidth, rate), (1, 2, RATE))
            self.assertEqual(frames, expected_frames)

    def test_exact_multiple_has_no_empty_tail(self):
        src = write_wav(self.dir / "rain.wav", 4.0)
        plan = split_wav(src, segment_seconds=2.0, output_dir=self.dir / "out")
        self.assertEqual([p.duration_seconds for p in plan], [2.0, 2.0])

    def test_stereo_is_preserved(self):
        src = write_wav(self.dir / "rain.wav", 2.0, channels=2, amplitude=5000)
        plan = split_wav(src, segment_seconds=1.0, output_dir=self.dir / "out")
        self.assertEqual(len(plan), 2)
        (channels, _, _, frames), samples = read_samples(plan[0].output_path)
        self.assertEqual(channels, 2)
        self.assertEqual(frames, RATE)
        self.assertEqual(len(samples), RATE * 2)
        self.assertTrue(all(s == 5000 for s in samples))

    def test_original_file_is_untouched(self):
        src = write_wav(self.dir / "rain.wav", 3.0)
        before = hashlib.sha256(src.read_bytes()).hexdigest()
        split_wav(src, segment_seconds=1.0, output_dir=self.dir / "out")
        self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), before)


class TestSplitByPoints(WavSplitTestCase):
    def test_split_points(self):
        src = write_wav(self.dir / "rain.wav", 5.0)
        plan = split_wav(
            src, split_points=[3.0, 1.5], output_dir=self.dir / "out"
        )
        self.assertEqual([p.duration_seconds for p in plan], [1.5, 1.5, 2.0])
        self.assertEqual(plan[0].start_seconds, 0.0)
        self.assertEqual(plan[-1].end_seconds, 5.0)

    def test_rejects_out_of_range_and_duplicate_points(self):
        src = write_wav(self.dir / "rain.wav", 5.0)
        for points in ([0.0], [5.0], [6.0], [-1.0], [2.0, 2.0], []):
            with self.subTest(points=points):
                with self.assertRaises(WavSplitError):
                    split_wav(src, split_points=points, output_dir=self.dir / "out")

    def test_rejects_both_or_neither_mode(self):
        src = write_wav(self.dir / "rain.wav", 5.0)
        with self.assertRaises(WavSplitError):
            split_wav(src, output_dir=self.dir / "out")
        with self.assertRaises(WavSplitError):
            split_wav(
                src, segment_seconds=1.0, split_points=[2.0],
                output_dir=self.dir / "out",
            )


class TestFades(WavSplitTestCase):
    def test_fade_endpoints_and_middle(self):
        src = write_wav(self.dir / "rain.wav", 2.0, amplitude=10000)
        plan = split_wav(
            src, segment_seconds=2.0, fade_in=0.5, fade_out=0.5,
            output_dir=self.dir / "out",
        )
        _, samples = read_samples(plan[0].output_path)
        self.assertEqual(samples[0], 0)          # fade-in starts at silence
        self.assertEqual(samples[-1], 0)         # fade-out ends at silence
        self.assertGreater(samples[1], 0)
        self.assertLess(samples[1], 100)
        self.assertGreater(samples[-2], 0)
        self.assertLess(samples[-2], 100)
        middle = samples[len(samples) // 2]
        self.assertEqual(middle, 10000)          # untouched between fades
        # Monotonic ramps on a constant signal.
        ramp_in = samples[: RATE // 2]
        self.assertTrue(all(a <= b for a, b in zip(ramp_in, ramp_in[1:])))
        ramp_out = samples[-RATE // 2:]
        self.assertTrue(all(a >= b for a, b in zip(ramp_out, ramp_out[1:])))

    def test_no_fade_keeps_samples(self):
        src = write_wav(self.dir / "rain.wav", 1.0, amplitude=-12345)
        plan = split_wav(src, segment_seconds=1.0, output_dir=self.dir / "out")
        _, samples = read_samples(plan[0].output_path)
        self.assertTrue(all(s == -12345 for s in samples))

    def test_negative_fade_rejected(self):
        src = write_wav(self.dir / "rain.wav", 1.0)
        with self.assertRaises(WavSplitError):
            split_wav(src, segment_seconds=1.0, fade_in=-0.1,
                      output_dir=self.dir / "out")


class TestDryRunAndSafety(WavSplitTestCase):
    def test_dry_run_writes_nothing(self):
        src = write_wav(self.dir / "rain.wav", 5.0)
        out = self.dir / "out"
        plan = split_wav(src, segment_seconds=2.0, output_dir=out, dry_run=True)
        self.assertEqual(len(plan), 3)
        self.assertFalse(out.exists())  # not even the directory is created

    def test_refuses_to_overwrite_existing_outputs(self):
        src = write_wav(self.dir / "rain.wav", 2.0)
        out = self.dir / "out"
        split_wav(src, segment_seconds=1.0, output_dir=out)
        before = (out / "rain_001.wav").read_bytes()
        with self.assertRaises(FileExistsError):
            split_wav(src, segment_seconds=1.0, output_dir=out)
        self.assertEqual((out / "rain_001.wav").read_bytes(), before)

    def test_refuses_to_overwrite_the_input_itself(self):
        # prefix + out-dir arranged so segment 1 would land on the input name
        src = write_wav(self.dir / "rain_001.wav", 2.0)
        with self.assertRaises(FileExistsError):
            split_wav(
                src, segment_seconds=1.0, output_dir=self.dir, prefix="rain"
            )

    def test_rejects_non_16bit(self):
        for sampwidth in (1, 3):
            with self.subTest(sampwidth=sampwidth):
                src = write_wav(
                    self.dir / f"bad{sampwidth}.wav", 1.0, sampwidth=sampwidth
                )
                with self.assertRaises(WavSplitError):
                    split_wav(src, segment_seconds=0.5,
                              output_dir=self.dir / "out")

    def test_rejects_missing_and_non_wav_input(self):
        with self.assertRaises(WavSplitError):
            split_wav(self.dir / "nope.wav", segment_seconds=1.0)
        junk = self.dir / "junk.wav"
        junk.write_bytes(b"this is not a wav file")
        with self.assertRaises(WavSplitError):
            split_wav(junk, segment_seconds=1.0)


class TestHelpersAndCli(WavSplitTestCase):
    def test_parse_time(self):
        self.assertEqual(parse_time("90"), 90.0)
        self.assertEqual(parse_time("1:30"), 90.0)
        self.assertEqual(parse_time("1:02:03.5"), 3723.5)
        for bad in ("", "abc", "1:90", "-5", "1:2:3:4"):
            with self.subTest(bad=bad):
                with self.assertRaises(WavSplitError):
                    parse_time(bad)

    def test_plan_segments_frames(self):
        self.assertEqual(
            plan_segments(40000, RATE, segment_seconds=2.0),
            [(0, 16000), (16000, 32000), (32000, 40000)],
        )

    def test_cli_dry_run_and_real_run(self):
        src = write_wav(self.dir / "rain.wav", 5.0)
        out = self.dir / "out"
        rc = main([str(src), "--segment", "0:02", "--out-dir", str(out),
                   "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertFalse(out.exists())

        rc = main([str(src), "--at", "1.5,3", "--fade-in", "0.25",
                   "--fade-out", "0.25", "--out-dir", str(out)])
        self.assertEqual(rc, 0)
        self.assertEqual(
            sorted(p.name for p in out.iterdir()),
            ["rain_001.wav", "rain_002.wav", "rain_003.wav"],
        )

    def test_cli_reports_errors_with_exit_code_2(self):
        src = write_wav(self.dir / "rain.wav", 2.0)
        rc = main([str(src), "--at", "99", "--out-dir", str(self.dir / "out")])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
