"""Fit residual time offset and drift for each non-reference channel.

Measurements are τ[channel,0] in microseconds, with predictions in the same sign.
The origin of time is the start of the capture, not the first calibration event.
"""

import argparse
import csv
from collections import defaultdict
from pathlib import Path

import numpy as np

from localizer import C, INTERPOLATION, Localizer, read_geometry, read_wave
from study import read_table, write_table


def observe(geometry, manifest, output, margin_us, speed):
    points, _ = read_geometry(geometry)
    rows = []
    for event in read_table(manifest):
        samples, rate = read_wave(manifest.parent / event["file"], float(event.get("offset_s") or 0))
        model = Localizer(points, rate, speed=speed)
        correlation, rms = model.correlate(samples)
        if rms < model.rms_floor:
            raise ValueError(f"Отсутствует акустический калибровочный сигнал в {event['file']}.")
        lags_us = model.pair_peak_lags(correlation, margin_us, refine=True) / (rate * INTERPOLATION) * 1e6
        emitter = np.array([float(event[axis + "_m"]) for axis in "xy"])
        paths = np.linalg.norm(points - emitter, axis=1)
        for channel, lag in zip(model.j[model.i == 0], lags_us[model.i == 0]):
            # The pair convention is τ[0, channel]; the calibration table uses its negative.
            rows.append(dict(channel=channel, time_s=event["time_s"], measured_us=-lag,
                             predicted_us=(paths[channel] - paths[0]) / speed * 1e6))
    write_table(output, ("channel", "time_s", "measured_us", "predicted_us"), rows)


def residual_observations(rows, count):
    groups = defaultdict(list)
    for row in rows:
        channel = int(row["channel"])
        if not 1 <= channel < count:
            raise ValueError("Канал 0 является опорным. Нужны наблюдения для каналов 1…M−1.")
        time = float(row["time_s"])
        residual = float(row["measured_us"]) - float(row["predicted_us"])
        if not np.isfinite(time) or time < 0 or not np.isfinite(residual):
            raise ValueError("Нужны конечные времена и разности в указанных единицах.")
        groups[channel].append((time, residual))
    return groups


def fit(rows, count):
    groups = residual_observations(rows, count)
    results = [(0.0, 0.0, 0.0, 0)]
    for channel in range(1, count):
        if len(groups[channel]) < 3 or len({row[0] for row in groups[channel]}) < 2:
            raise ValueError(f"Для канала {channel} нужны минимум три наблюдения в разные периоды.")
        t, error = np.array(groups[channel]).T
        centered = t - t.mean()
        slope = float(centered @ (error - error.mean()) / (centered @ centered))
        intercept = float(error.mean() - slope * t.mean())
        residual_rms = float(np.sqrt(np.mean((error - intercept - slope * t) ** 2)))
        results.append((intercept, slope, residual_rms, len(t)))
    return results


def verify(rows, offsets, max_error_us):
    """Check the constant correction applied by the localizer on held-out events."""
    offsets = np.asarray(offsets, dtype=float)
    groups = residual_observations(rows, len(offsets))
    relative_offsets = offsets - offsets[0]
    results = []
    for channel, offset in enumerate(relative_offsets[1:], 1):
        if not groups[channel]:
            raise ValueError(f"Для канала {channel} отсутствуют проверочные наблюдения.")
        errors = np.array([residual - offset for _, residual in groups[channel]])
        worst = float(np.max(np.abs(errors)))
        results.append(dict(channel=channel, events=len(errors),
                            rms_us=float(np.sqrt(np.mean(errors ** 2))), max_abs_us=worst,
                            limit_us=max_error_us, passed=worst <= max_error_us))
    return results


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    measured = commands.add_parser("observe", help="Оценить лаги от общего импульса по событиям WAV.")
    fitted = commands.add_parser("fit", help="Аппроксимировать смещение и дрейф.")
    checked = commands.add_parser("verify", help="Проверить уже подобранные поправки на отдельных событиях.")
    for command in (measured, fitted, checked):
        command.add_argument("geometry", type=Path)
        command.add_argument("input", type=Path, help="Манифест событий WAV или таблица измеренных лагов.")
        command.add_argument("output", type=Path)
    measured.add_argument("--margin-us", type=float, default=100)
    measured.add_argument("--speed", type=float, default=C)
    checked.add_argument("--max-error-us", type=float, required=True)
    args = cli.parse_args()
    if args.command == "observe":
        if not np.isfinite(args.margin_us) or args.margin_us < 0:
            cli.error("Запас для поиска должен быть неотрицательным конечным числом микросекунд.")
        observe(args.geometry, args.input, args.output, args.margin_us, args.speed)
        return
    points, offsets = read_geometry(args.geometry)
    rows = read_table(args.input)
    if args.command == "verify":
        if not np.isfinite(args.max_error_us) or args.max_error_us <= 0:
            cli.error("Допуск должен быть положительным конечным числом микросекунд.")
        if "channel_offset_us" not in read_table(args.geometry)[0]:
            cli.error("Для проверки требуется профиль с поправками channel_offset_us.")
        report = verify(rows, offsets, args.max_error_us)
        write_table(args.output, tuple(report[0]), report)
        if not all(row["passed"] for row in report):
            cli.exit(1, "Поправки не уложились в допуск. Подробности в CSV.\n")
        return
    report = fit(rows, len(points))
    with args.output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("channel", "x_m", "y_m", "channel_offset_us", "drift_ppm", "residual_rms_us", "events"))
        for index, ((x, y), values) in enumerate(zip(points, report)):
            writer.writerow((index, x, y, *values))


if __name__ == "__main__":
    main()
