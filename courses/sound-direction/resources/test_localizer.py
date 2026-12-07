import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from calibrate import fit, observe, verify
from localizer import ARRAYS, HOP, Localizer, RATE, simulate, unit, wrap_error, write_wave
from stream_lab import FRAME, WINDOW, FrameAssembler, capture, process, replay
from study import (FIELDS, TRUTH_FIELDS, angle_trials, compare_grids, evaluate, measure,
                   read_table, tune, write_table)


class LocalizerTests(unittest.TestCase):
    def test_linear_mirror_follows_actual_axis(self):
        points = ARRAYS["L4"][:, ::-1]
        model = Localizer(points, RATE)
        audio = simulate(points, 25, 3, 32, 73)
        for method in ("srp", "tdoa"):
            result = model.evaluate(audio, method)
            self.assertEqual(result["status"], "linear_geometry")
            self.assertAlmostEqual(result["estimate_deg"], 25, delta=2)
            self.assertAlmostEqual(result["mirror_deg"], 155, delta=2)

    def test_independent_noise_and_silence_withhold_angles(self):
        for points in ARRAYS.values():
            model = Localizer(points, RATE)
            no_source = [simulate(points, 0, 1, 0, seed, active=False) for seed in range(24)]
            for method in ("srp", "tdoa"):
                for audio in [np.zeros((len(points), FRAME)), *no_source]:
                    result = model.evaluate(audio, method)
                    self.assertIn(result["status"], {"no_peak", "weak_support", "low_energy"})
                    self.assertIsNone(result["estimate_deg"])
                    self.assertIsNone(result["mirror_deg"])

    def test_asymmetric_geometry_across_quadrants(self):
        points = np.array([[-.05, .01], [-.02, -.04], [.03, -.03], [.06, .01], [0, .04]])
        for truth in (359, 87, 180, 302):
            samples = simulate(points, truth, 1.5, 25, 40)
            for method in ("srp", "tdoa"):
                result = Localizer(points, RATE).evaluate(samples, method, return_map=True)
                self.assertEqual(result["status"], "ok")
                self.assertIsNone(result["mirror_deg"])
                self.assertLess(abs(wrap_error(result["estimate_deg"], truth)), 3)
                self.assertEqual(len(result["spatial_scores"]), 360)
                if method == "tdoa":
                    self.assertLess(result["lag_residual_us"], 10)

    def test_raw_and_spherical_steering_accept_matched_input(self):
        points = ARRAYS["Q4"]
        audio = simulate(points, 44, .25, 30, 99)
        for weight in ("phat", "raw"):
            model = Localizer(points, RATE, distance=.25, step=5, weight=weight)
            self.assertAlmostEqual(model.evaluate(audio)["estimate_deg"], 45, delta=5)

    def test_frame_gap_breaks_overlap_and_saved_audio(self):
        assembler = FrameAssembler(2)
        block = np.zeros((2, HOP))
        for index in range(WINDOW // HOP - 1):
            self.assertEqual(assembler.append(index * HOP, block), (False, []))
        self.assertEqual(assembler.append(4 * HOP, block), (True, []))
        for index in range(5, 7):
            self.assertEqual(assembler.append(index * HOP, block), (False, []))
        self.assertEqual(assembler.append(7 * HOP, block)[1][0][0], 4 * HOP)
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            points = ARRAYS["Q4"]
            source = folder / "original.wav"
            write_wave(source, np.zeros((len(points), 9 * HOP)), RATE)
            process(replay(source, 3, False), points, np.zeros(len(points)), RATE,
                    folder / "journal.csv", .12, folder / "replayed")
            rows = read_table(folder / "journal.csv")
            self.assertEqual([row["tag"] for row in rows[:2]], ["replay_drop", "discontinuity"])
            self.assertEqual(rows[2]["start_sample"], str(4 * HOP))
            self.assertEqual(rows[2]["adc_to_result_ms"], "")
            self.assertEqual(rows[-1]["processed_samples"], str(8 * HOP))
            segments = read_table(folder / "replayed" / "segments.csv")
            self.assertEqual(len(segments), 2)
            for segment in segments:
                with wave.open(str(folder / "replayed" / segment["file"]), "rb") as saved:
                    self.assertEqual(saved.getnframes(), int(segment["end_sample_exclusive"]) - int(segment["start_sample"]))

    def test_capture_drains_tail_and_keeps_driver_and_queue_events(self):
        for capacity in (4, 16):
            with self.subTest(capacity=capacity), tempfile.TemporaryDirectory() as root:
                folder = Path(root)
                clock = SimpleNamespace(seconds=0)
                stop = Event()

                class InputStream:
                    def __init__(self, callback, **_):
                        self.callback = callback

                    def __enter__(self):
                        for i in range(6):
                            stamp = SimpleNamespace(inputBufferAdcTime=i * HOP / RATE, currentTime=(i + 1) * HOP / RATE)
                            self.callback(np.zeros((HOP, 4)), HOP, stamp, SimpleNamespace(input_overflow=i == 5))
                        return self

                    def __exit__(self, *_):
                        return False

                def delayed_consumer():
                    blocks = capture(0, RATE, 4, 1, capacity, stop=stop)
                    for _ in range(4):
                        yield next(blocks)
                    if capacity == 16:
                        stop.set()
                    else:
                        clock.seconds = 1
                    yield from blocks

                device = SimpleNamespace(InputStream=InputStream, check_input_settings=lambda **_: None)
                with patch.dict(sys.modules, sounddevice=device), patch("stream_lab.perf_counter", lambda: clock.seconds):
                    process(delayed_consumer(), ARRAYS["Q4"], np.zeros(4), RATE, folder / "journal.csv",
                            .12, folder / "raw")
                journal = read_table(folder / "journal.csv")
                summary = journal[-1]
                accepted = min(capacity, 6)
                self.assertEqual(summary["tag"], "capture_end")
                self.assertEqual(summary["input_samples"], str(6 * HOP))
                self.assertEqual(summary["processed_samples"], str(accepted * HOP))
                self.assertEqual(summary["driver_overflows"], "1")
                self.assertEqual(summary["queue_overflows"], str(6 - accepted))
                self.assertEqual(summary["queue_dropped_samples"], str((6 - accepted) * HOP))
                hardware = [row for row in journal if row["tag"] == "driver_overflow"]
                self.assertEqual([(row["start_sample"], row["end_sample_exclusive"]) for row in hardware],
                                 [(str(5 * HOP), "")])
                software = [row for row in journal if row["tag"] == "queue_overflow"]
                self.assertEqual([(row["start_sample"], row["end_sample_exclusive"]) for row in software],
                                 [(str(i * HOP), str((i + 1) * HOP)) for i in range(accepted, 6)])
                segments = read_table(folder / "raw/segments.csv")
                self.assertEqual(segments[-1]["end_sample_exclusive"], str(accepted * HOP))
                if capacity == 16:
                    self.assertEqual([row["start_sample"] for row in segments], ["0", str(5 * HOP)])

    def test_calibration_offset_and_relative_drift(self):
        rows = [dict(channel=1, time_s=t, measured_us=20 + 2 * t, predicted_us=5) for t in (1, 7, 19)]
        offset, slope, rms, count = fit(rows, 2)[1]
        self.assertAlmostEqual(offset, 15)
        self.assertAlmostEqual(slope, 2)
        self.assertAlmostEqual(rms, 0)
        self.assertEqual(count, 3)

    def test_calibration_observes_reference_pair_in_correct_sign(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            points = ARRAYS["Q4"]
            offsets = (0, 43, -28, 17)
            write_table(directory / "geometry.csv", ("channel", "x_m", "y_m"),
                        (dict(channel=i, x_m=x, y_m=y) for i, (x, y) in enumerate(points)))
            emitter = 2 * unit(60)
            for i in range(3):
                samples = simulate(points, 60, 2, 35, 100 + i, offsets_us=offsets)
                write_wave(directory / f"{i}.wav", samples, RATE)
            write_table(directory / "manifest.csv", ("file", "time_s", "x_m", "y_m"),
                        (dict(file=f"{i}.wav", time_s=i * 2, x_m=emitter[0], y_m=emitter[1]) for i in range(3)))
            observe(directory / "geometry.csv", directory / "manifest.csv", directory / "observed.csv", 100, 343)
            for channel, (intercept, _, _, _) in enumerate(fit(read_table(directory / "observed.csv"), len(points))):
                self.assertAlmostEqual(intercept, offsets[channel], delta=10)

    def test_calibration_resolves_lags_below_grid_spacing_and_checks_held_out_wavs(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            points = ARRAYS["Q4"]
            offsets = np.array([0, 5, -8, 19])
            geometry = directory / "geometry.csv"
            write_table(geometry, ("channel", "x_m", "y_m"),
                        (dict(channel=i, x_m=x, y_m=y) for i, (x, y) in enumerate(points)))
            manifests = {"fit": [], "verify": []}
            for i in range(6):
                name = f"subgrid-{i}.wav"
                signal = simulate(points, 0, 0, 80, 45 + i, fixed_noise=True, offsets_us=offsets)
                write_wave(directory / name, signal, RATE)
                manifests["fit" if i < 3 else "verify"].append(dict(file=name, time_s=i * 10, x_m=0, y_m=0))
            for split, events in manifests.items():
                manifest = directory / f"{split}.csv"
                write_table(manifest, ("file", "time_s", "x_m", "y_m"), events)
                observe(geometry, manifest, directory / f"{split}-lags.csv", 100, 343)
            estimate = np.array([row[0] for row in fit(read_table(directory / "fit-lags.csv"), len(points))])
            np.testing.assert_allclose(estimate, offsets, atol=.5, rtol=0)
            observations = read_table(directory / "verify-lags.csv")
            self.assertTrue(all(row["passed"] for row in verify(observations, estimate.tolist(), max_error_us=.5)))
            self.assertFalse(verify(observations, estimate + [0, 5, 0, 0], max_error_us=.5)[0]["passed"])
            program = [sys.executable, str(Path(__file__).with_name("calibrate.py"))]
            subprocess.run([*program, "fit", "geometry.csv", "fit-lags.csv", "profile.csv"],
                           cwd=directory, capture_output=True, check=True)
            command = [*program, "verify", "profile.csv", "verify-lags.csv", "check.csv", "--max-error-us", ".5"]
            subprocess.run(command, cwd=directory, capture_output=True, check=True)
            self.assertTrue(all(row["passed"] == "True" for row in read_table(directory / "check.csv")))

    def test_report_and_tuning_count_refusals_and_false_alarms(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            trials = [(1, 0, 3, .6), (1, 20, None, .0), (0, None, 1, .2), (0, None, None, .0)]
            write_table(root / "truth.csv", TRUTH_FIELDS,
                        (dict(case_id=i, group="one", truth_deg=truth, active=active)
                         for i, (active, truth, _, _) in enumerate(trials)))
            write_table(root / "pred.csv", FIELDS,
                        (dict(case_id=i, method="srp", angle_deg=prediction, peak_strength=peak,
                              cpu_ms=1) for i, (_, _, prediction, peak) in enumerate(trials)))
            evaluate(root / "pred.csv", root / "truth.csv", root / "report.csv", True)
            report = read_table(root / "report.csv")[0]
            self.assertEqual(report["success_10"], "0.5")
            self.assertEqual(report["false_alarm"], "0.5")
            tune(root / "pred.csv", root / "truth.csv", root / "tuning.csv", 0)
            selected = [row for row in read_table(root / "tuning.csv") if row["selected"] == "True"]
            self.assertEqual(selected[0]["threshold"], "0.21")
            rows = read_table(root / "pred.csv")
            write_table(root / "missing.csv", FIELDS, [*rows, {**rows[0], "method": "tdoa"}])
            with self.assertRaisesRegex(ValueError, "tdoa"):
                evaluate(root / "missing.csv", root / "truth.csv", root / "report.csv", True)

    def test_tuning_and_test_gate_check_worst_condition_instead_of_pooled_rate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cases = [("clean", True, 0, .9), ("correlated", False, 25, .3)]
            cases += [("independent", False, None, 0)] * 25
            pred, truth, tuning, report = [root / f"{name}.csv" for name in ("pred", "truth", "tuning", "report")]
            write_table(truth, TRUTH_FIELDS, (dict(case_id=i, group=group, active=int(active), truth_deg=0 if active else None)
                                             for i, (group, active, _, _) in enumerate(cases)))
            write_table(pred, FIELDS, (dict(case_id=i, method="srp", angle_deg=angle, peak_strength=peak, cpu_ms=1)
                                       for i, (_, _, angle, peak) in enumerate(cases)))
            candidates = tune(pred, truth, tuning, .05)
            unsafe = next(row for row in candidates if row["threshold"] == .3)
            self.assertLess(unsafe["false_alarm"], .05)
            self.assertEqual(unsafe["worst_conditions"], "correlated")
            self.assertFalse(unsafe["passes_all"])
            self.assertEqual(next(row for row in candidates if row["selected"])["threshold"], .31)
            command = [sys.executable, str(Path(__file__).with_name("study.py")), "report", str(pred), str(truth),
                       str(report), "--false-limit", ".05"]
            result = subprocess.run(command, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
            self.assertEqual(result.returncode, 1)
            self.assertIn("correlated/srp", result.stderr)
            self.assertEqual({row["group"]: row["false_alarm_pass"] for row in read_table(report)},
                             {"clean": "", "correlated": "False", "independent": "True"})

    def test_sector_only_resolves_unique_hypothesis_and_report_keeps_ambiguity_separate(self):
        line = ARRAYS["L4"]
        cases = [("two", line[:, ::-1], 155), ("one", line, 148), ("none", line[:, ::-1], 225)]
        predictions = [measure(key, key, Localizer(points, RATE), simulate(points, angle, 3, 32, 73), "srp", True)
                       for key, points, angle in cases]
        self.assertEqual([item["status"] for item in predictions], ["ambiguous", "sector_resolved", "outside_sector"])
        self.assertEqual({predictions[0]["angle_deg"], predictions[0]["mirror_deg"]}, {25, 155})
        self.assertAlmostEqual(predictions[1]["angle_deg"], 148, delta=1)
        self.assertGreater(predictions[1]["mirror_deg"], 180)
        self.assertIsNone(predictions[2]["angle_deg"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_table(root / "pred.csv", FIELDS, [*predictions, {**predictions[0], "case_id": "negative"}])
            truths = [dict(case_id=key, group=key, truth_deg=angle, active=1) for key, _, angle in cases]
            write_table(root / "truth.csv", TRUTH_FIELDS, [*truths, dict(case_id="negative", group="noise", active=0)])
            results = {row["group"]: row for row in evaluate(root / "pred.csv", root / "truth.csv", root / "report.csv", False)}
            self.assertEqual(results["two"]["success_10"], 0)
            self.assertEqual(results["two"]["hypothesis_success_10"], 1)
            self.assertEqual(results["two"]["ambiguous_n"], 1)
            self.assertIsNone(results["two"]["mae"])
            self.assertEqual(results["one"]["success_10"], 1)
            self.assertEqual(results["none"]["issued_n"], 0)
            self.assertEqual(results["noise"]["false_alarm"], 1)
            self.assertEqual(results["noise"]["ambiguous_false_n"], 1)

    def test_grid_design_covers_subgrid_phases_and_rejects_unpaired_or_unmatched_settings(self):
        phase_sets = []
        for split in ("development", "test"):
            trials = list(angle_trials(split, 3))
            self.assertEqual(trials, list(angle_trials(split, 3)))
            phase_sets.append({round(angle % 5, 6) for _, _, angle, _ in trials})
            for step in (1, 5):
                distances = [min(angle % step, step - angle % step) for _, _, angle, _ in trials]
                self.assertLess(min(distances), .1 * step)
                self.assertGreater(max(distances), .4 * step)
        self.assertFalse(phase_sets[0] & phase_sets[1])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = [dict(case_id=i, method=method, angle_deg=angle, peak_strength=.9, cpu_ms=1, peak_floor=.12)
                    for i, values in enumerate(((0, 0), (2, 0), (7, None)))
                    for method, angle in zip(("srp", "srp_step5"), values)]
            write_table(root / "truth.csv", TRUTH_FIELDS,
                        (dict(case_id=i, group="grid", truth_deg=angle, active=1) for i, angle in enumerate((.2, 1.5, 7.4))))
            write_table(root / "pred.csv", FIELDS, rows)
            compare_grids(root / "pred.csv", root / "truth.csv", root / "out.csv")
            results = {row["distance_to_5deg_node"]: row for row in read_table(root / "out.csv")}
            self.assertEqual(len(results), 4)
            self.assertEqual(results["all"]["n"], "3")
            self.assertEqual(results["all"]["paired_n"], "2")
            self.assertAlmostEqual(float(results["all"]["mae_5deg_minus_1deg"]), .5)
            write_table(root / "pred.csv", FIELDS, rows[:-1])
            with self.assertRaisesRegex(ValueError, "grid|сетк"):
                compare_grids(root / "pred.csv", root / "truth.csv", root / "out.csv")
            rows[-1]["peak_floor"] = .2
            write_table(root / "pred.csv", FIELDS, rows)
            with self.assertRaisesRegex(ValueError, "--peak-floor"):
                compare_grids(root / "pred.csv", root / "truth.csv", root / "out.csv")


if __name__ == "__main__":
    unittest.main()
