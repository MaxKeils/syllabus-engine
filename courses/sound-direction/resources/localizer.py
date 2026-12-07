"""Reference SRP-PHAT azimuth estimator. Python 3.10+, NumPy.

Coordinates use metres, angles degrees, samples are arranged channels × time.
Run python localizer.py --help for the demo, WAV estimator and simulation sweep.
"""

import argparse
import csv
import json
import wave
from pathlib import Path

import numpy as np


RATE = 16_000
C = 343.0
FRAME = 1024
HOP = 512
INTERPOLATION = 4
BAND = (500, 3500)
ANGLES = np.arange(360)
PEAK_FLOOR = 0.12
RMS_FLOOR = 1e-7
RING_ANGLES = ANGLES[::45] * np.pi / 180
ARRAYS = {
    "L4": np.array([[-0.045, 0], [-0.015, 0], [0.015, 0], [0.045, 0]]),
    "Q4": np.array([[-0.03, -0.03], [0.03, -0.03], [0.03, 0.03], [-0.03, 0.03]]),
    "R8": 0.045 * np.column_stack((np.cos(RING_ANGLES), np.sin(RING_ANGLES))),
    "G9": np.array([(x, y) for y in (-0.03, 0, 0.03) for x in (-0.03, 0, 0.03)]),
}


def unit(angle):
    phase = np.deg2rad(angle)
    return np.stack((np.cos(phase), np.sin(phase)))


def simulate(points, truth, radius, snr, seed, echo=0.0, fixed_noise=False,
             offsets_us=None, speed=C, active=True, common_noise=0.0):
    if not np.isfinite(speed) or speed <= 0:
        raise ValueError("Скорость звука должна быть положительной.")
    rng = np.random.default_rng(seed)
    size = 8192
    time_zero = 3072
    count = FRAME + 2 * HOP
    frequencies = np.fft.rfftfreq(size, 1 / RATE)
    source = np.fft.rfft(rng.normal(size=size))
    source[(frequencies < BAND[0]) | (frequencies > BAND[1])] = 0
    source /= np.std(np.fft.irfft(source, size))

    offsets = np.zeros(len(points)) if offsets_us is None else np.asarray(offsets_us, float) * 1e-6
    if offsets.shape != (len(points),) or not np.all(np.isfinite(offsets)):
        raise ValueError("Для каждого канала нужна одна конечная поправка в микросекундах.")

    def propagate(angle, distance):
        paths = np.linalg.norm(distance * unit(angle) - points, axis=1)
        if np.any(paths < 0.01):
            raise ValueError("Синтетический источник должен находиться дальше 1 см от микрофона.")
        delay_phase = np.exp(-2j * np.pi * (paths / speed + offsets)[:, None] * frequencies)
        shifted = np.fft.irfft(source * delay_phase, size)
        return shifted[:, time_zero:time_zero + count] / paths[:, None]

    direct = propagate(truth, radius) if active else np.zeros((len(points), count))
    if active and echo:
        echo_radius = radius + 1.2
        direct += echo * echo_radius / radius * propagate(truth + 65, echo_radius)
    noise_rms = 10 ** (-snr / 20) / (1 if fixed_noise else radius)
    noise = rng.normal(size=direct.shape)
    if common_noise:
        noise = (1 - common_noise ** 2) ** .5 * noise + common_noise * rng.normal(size=(1, count))
    return direct + noise_rms * noise


class Localizer:
    def __init__(self, points, rate, *, speed=C, band=BAND, step=1, distance=None,
                 peak_floor=PEAK_FLOOR, rms_floor=RMS_FLOOR, offsets_us=None, weight="phat"):
        points = np.asarray(points, dtype=float)
        if (points.ndim != 2 or points.shape[0] < 2 or points.shape[1] != 2
                or not np.all(np.isfinite(points))):
            raise ValueError("Нужны конечные координаты минимум двух каналов в плоскости.")
        if not 8000 <= rate <= 96_000:
            raise ValueError("Требуется частота от 8 до 96 кГц.")
        if not np.isfinite(speed) or speed <= 0:
            raise ValueError("Скорость звука должна быть положительной.")
        if not 0 < band[0] < band[1] < rate / 2:
            raise ValueError("Полоса должна лежать выше нуля и ниже частоты Найквиста.")
        if not isinstance(step, int) or not 1 <= step <= 10 or 360 % step:
            raise ValueError("Угловой шаг должен быть целым делителем 360 от 1 до 10 градусов.")
        if not np.isfinite(peak_floor) or not 0 <= peak_floor <= 1 or not np.isfinite(rms_floor) or rms_floor < 0:
            raise ValueError("Проверьте безразмерный порог пика и порог RMS.")
        self.rate, self.speed = rate, speed
        self.angles = np.arange(0, 360, step)
        self.peak_floor, self.rms_floor = peak_floor, rms_floor
        if weight not in ("phat", "raw"):
            raise ValueError("Допустимые спектральные веса: phat и raw.")
        self.weight = weight
        self.channels = len(points)
        self.i, self.j = np.triu_indices(len(points), 1)
        baselines = points[self.j] - points[self.i]
        rank = np.linalg.matrix_rank(baselines)
        if rank == 0:
            raise ValueError("Датчики совпадают, направление не наблюдается.")
        self.baselines = baselines
        self.baseline_lengths = np.linalg.norm(baselines, axis=1)
        axis = baselines[np.argmax(self.baseline_lengths)]
        self.line_axis = float(np.rad2deg(np.arctan2(axis[1], axis[0]))) % 180 if rank == 1 else None
        offsets = np.zeros(len(points)) if offsets_us is None else np.asarray(offsets_us, float) * 1e-6
        if offsets.shape != (len(points),) or not np.all(np.isfinite(offsets)):
            raise ValueError("Для каждого канала нужна одна конечная поправка в микросекундах.")
        self.pair_offsets = offsets[self.i] - offsets[self.j]
        if distance is None:
            projected = baselines @ unit(self.angles)
        else:
            if not np.isfinite(distance) or distance <= 0:
                raise ValueError("Радиус поиска должен быть положительным.")
            if self.line_axis is not None and np.linalg.norm(points[0] - axis * (points[0] @ axis) / (axis @ axis)) > 1e-10:
                raise ValueError("Для сферического поиска ось линейной матрицы должна проходить через начало координат.")
            source = (distance * unit(self.angles)).T
            paths = np.linalg.norm(source[None, :, :] - points[:, None, :], axis=2)
            projected = paths[self.i] - paths[self.j]
        self.lags = (projected / speed + self.pair_offsets[:, None]) * rate * INTERPOLATION
        self.physical_limit = self.baseline_lengths * rate * INTERPOLATION / speed
        if np.any(self.physical_limit + np.abs(self.pair_offsets * rate * INTERPOLATION) >= FRAME * INTERPOLATION / 2):
            raise ValueError("Максимальный лаг превышает половину окна. Увеличьте окно или уменьшите апертуру.")
        frequencies = np.fft.rfftfreq(FRAME, 1 / rate)
        self.band = (band[0] <= frequencies) & (frequencies <= band[1])
        if not np.any(self.band):
            raise ValueError("В заданной полосе нет ни одного бина FFT.")

    @staticmethod
    def interpolate(correlation, lags):
        indices = np.floor(lags).astype(int)
        fraction = lags - indices
        pairs = np.arange(len(correlation))[:, None]
        left = correlation[pairs, indices % correlation.shape[1]]
        right = correlation[pairs, (indices + 1) % correlation.shape[1]]
        return left * (1 - fraction) + right * fraction

    def correlate(self, channels):
        channels = np.asarray(channels, dtype=float)
        if channels.ndim != 2 or channels.shape[0] != self.channels or channels.shape[1] < FRAME:
            raise ValueError("Проверьте число каналов и длину фрагмента, минимум 1024 отсчёта.")
        if not np.all(np.isfinite(channels)):
            raise ValueError("В записи есть нечисловые отсчёты.")
        starts = range(0, min(channels.shape[1] - FRAME, HOP * 2) + 1, HOP)
        frames = np.stack([channels[:, start:start + FRAME] for start in starts])
        frames -= frames.mean(axis=-1, keepdims=True)
        rms = float(np.sqrt(np.mean(frames ** 2)))
        spectra = np.fft.rfft(frames * np.hanning(FRAME), axis=-1)
        cross = spectra[:, self.i] * spectra[:, self.j].conj()
        magnitude = np.abs(cross)
        if self.weight == "raw":
            magnitude = magnitude[..., self.band].mean(axis=-1, keepdims=True)
        weighted = cross / np.maximum(magnitude, 1e-12)
        weighted[..., ~self.band] = 0
        correlation = np.fft.irfft(weighted.mean(axis=0), FRAME * INTERPOLATION)
        return correlation, rms

    def evaluate(self, channels, method="srp", *, return_map=False):
        if method not in ("srp", "tdoa"):
            raise ValueError("Допустимые методы: srp и tdoa.")
        correlation, rms = self.correlate(channels)
        scores = self.interpolate(correlation, self.lags).mean(axis=0)
        peak = float(scores.max())
        span = peak - float(scores.min())
        if span < 1e-12:
            result = {"estimate_deg": None, "mirror_deg": None, "relative_gap": 0.0,
                      "peak_strength": 0.0, "rms": rms, "status": "no_peak", "lag_residual_us": None}
        else:
            best = int(np.flatnonzero(np.isclose(scores, peak, rtol=0, atol=1e-12))[0])
            estimate = float(self.angles[best])
            lag_residual_us = None
            if method == "tdoa":
                estimate, lag_residual_us = self.fit_tdoa(correlation)
                nearest = int(np.argmin(np.abs(wrap_error(self.angles, estimate))))
                peak = float(scores[nearest])
            strength = max(0.0, peak * correlation.shape[1] / (2 * int(np.sum(self.band))))
            outside = np.abs(wrap_error(self.angles, estimate)) >= 25
            mirror = (2 * self.line_axis - estimate) % 360 if self.line_axis is not None else None
            if mirror is not None and abs(wrap_error(mirror, estimate)) < 1e-8:
                mirror = None
            status = "linear_geometry" if self.line_axis is not None else "ok"
            if rms < self.rms_floor:
                status = "low_energy"
            elif strength < self.peak_floor:
                status = "weak_support"
            accepted = status in ("ok", "linear_geometry")
            result = {
                "estimate_deg": estimate if accepted else None,
                "mirror_deg": mirror if accepted else None,
                "relative_gap": max(0.0, (peak - float(scores[outside].max())) / span),
                "peak_strength": strength,
                "rms": rms, "status": status,
                "lag_residual_us": lag_residual_us,
            }
        if return_map:
            result.update(angles_deg=self.angles.tolist(), spatial_scores=scores.tolist())
        return result

    def fit_tdoa(self, correlation):
        """Return the azimuth and residual lag RMS of the unconstrained least-squares fit."""
        lags = self.pair_peak_lags(correlation)
        measured = lags / (self.rate * INTERPOLATION) - self.pair_offsets
        direction = np.linalg.lstsq(self.baselines, self.speed * measured, rcond=None)[0]
        residual = float(np.sqrt(np.mean((self.baselines @ direction / self.speed - measured) ** 2)) * 1e6)
        if self.line_axis is not None:
            axis = unit(self.line_axis)
            delta = np.rad2deg(np.arccos(np.clip(direction @ axis, -1, 1)))
            direction_angle = min((self.line_axis + delta) % 360, (self.line_axis - delta) % 360)
        else:
            direction_angle = np.rad2deg(np.arctan2(direction[1], direction[0])) % 360
        return float(direction_angle), residual

    def pair_peak_lags(self, correlation, offset_margin_us=0, *, refine=False):
        lags = np.empty(len(self.baselines))
        for index, values in enumerate(correlation):
            center = self.pair_offsets[index] * self.rate * INTERPOLATION
            limit = self.physical_limit[index] + offset_margin_us * 1e-6 * self.rate * INTERPOLATION
            if limit + abs(center) >= len(values) / 2:
                raise ValueError("Расширенный предел лага выходит за половину окна FFT.")
            # Include the exact bounds so a physically possible fractional edge is considered.
            low, high = center - limit, center + limit
            allowed = np.r_[low, np.arange(np.ceil(low), np.floor(high) + 1), high]
            pair_scores = self.interpolate(values[None, :], allowed[None, :])[0]
            peak = allowed[int(np.argmax(pair_scores))]
            if refine and peak == np.floor(peak) and low <= peak - 1 and peak + 1 <= high:
                k = int(peak)
                left, middle, right = values[np.arange(k - 1, k + 2) % len(values)]
                curvature = left - 2 * middle + right
                # A flat maximum or a bound does not determine a parabolic vertex.
                if curvature < 0 and middle >= max(left, right):
                    peak += (left - right) / (2 * curvature)
            lags[index] = peak
        return lags


def wrap_error(estimate, truth):
    return (estimate - truth + 180) % 360 - 180


def read_geometry(path):
    """CSV with rows channel,x_m,y_m,channel_offset_us in file channel order."""
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) < 2 or [int(row["channel"]) for row in rows] != list(range(len(rows))):
        raise ValueError("Строки координат должны идти по каналам 0, 1, 2 и далее.")
    points = np.array([(float(row["x_m"]), float(row["y_m"])) for row in rows])
    offsets = [float(row.get("channel_offset_us") or "0") for row in rows]
    return points, offsets


def write_wave(path, channels, rate):
    scale = max(float(np.max(np.abs(channels))), 1.0)
    interleaved = np.round(channels.T / scale * 32767).astype("<i2")
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels.shape[0])
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(interleaved.tobytes())


def read_wave(path, seconds):
    with wave.open(str(path), "rb") as recorded:
        if recorded.getsampwidth() != 2 or recorded.getcomptype() != "NONE":
            raise ValueError("Нужен несжатый WAV PCM16.")
        rate = recorded.getframerate()
        channels = recorded.getnchannels()
        recorded.setpos(round(seconds * rate))
        pcm = np.frombuffer(recorded.readframes(FRAME + 2 * HOP), dtype="<i2")
    return pcm.reshape(-1, channels).T.astype(float) / 32768, rate


def sweep(path, repeats):
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(("geometry", "series", "distance_m", "snr_db",
                         "truth_deg", "seed", "estimate_deg", "error_deg", "status"))
        for geometry in ("Q4", "G9"):
            points = ARRAYS[geometry]
            localizer = Localizer(points, RATE)
            settings = [("noise", 1.0, snr, False) for snr in (20, 0, -10)]
            settings += [("distance", distance, 10, True) for distance in (0.5, 1, 3)]
            for series, distance, snr, fixed in settings:
                for angle in range(0, 360, 15):
                    for repeat in range(repeats):
                        seed = 2026 + angle * 100 + repeat
                        signal = simulate(points, angle, distance, snr, seed, fixed_noise=fixed)
                        result = localizer.evaluate(signal)
                        estimate = result["estimate_deg"]
                        error = "" if estimate is None else wrap_error(estimate, angle)
                        nominal = snr - 20 * np.log10(distance) if fixed else snr
                        writer.writerow((geometry, series, distance, round(float(nominal), 3),
                                         angle, seed, estimate, error, result["status"]))


def main():
    cli = argparse.ArgumentParser(description="Учебный локализатор азимута SRP-PHAT.")
    commands = cli.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("demo", help="Синтезировать многоканальную запись и оценить азимут.")
    demo.add_argument("--geometry", choices=ARRAYS, default="G9")
    demo.add_argument("--angle", type=float, default=37)
    demo.add_argument("--distance", type=float, default=1)
    demo.add_argument("--snr", type=float, default=10)
    demo.add_argument("--seed", type=int, default=2026)
    demo.add_argument("--echo", type=float, default=0)
    demo.add_argument("--wav", type=Path)
    demo.add_argument("--no-source", action="store_true", help="Оставить только независимый шум.")
    estimate = commands.add_parser("estimate", help="Оценить азимут для окна многоканального WAV.")
    estimate.add_argument("wav", type=Path)
    estimate.add_argument("--geometry", choices=ARRAYS, default="G9")
    estimate.add_argument("--offset", type=float, default=0, help="Начало блока в секундах.")
    for command in (demo, estimate):
        command.add_argument("--geometry-file", type=Path, help="CSV с координатами и поправками каналов.")
        command.add_argument("--method", choices=("srp", "tdoa"), default="srp")
        command.add_argument("--speed", type=float, default=C, help="Скорость звука, м/с.")
        command.add_argument("--radius", type=float, help="Радиус сферического поиска SRP, м.")
        command.add_argument("--peak-floor", type=float, default=PEAK_FLOOR)
        command.add_argument("--map", action="store_true", help="Добавить угловую сетку и значения карты к JSON.")
    series = commands.add_parser("sweep", help="Сравнить Q4 и G9 в сериях по шуму и дальности.")
    series.add_argument("--out", type=Path, default=Path("trials.csv"))
    series.add_argument("--repeats", type=int, default=3)
    args = cli.parse_args()
    if args.command == "sweep":
        if args.repeats < 1:
            cli.error("Число повторов должно быть положительным.")
        sweep(args.out, args.repeats)
        print(args.out)
        return
    points, offsets = read_geometry(args.geometry_file) if args.geometry_file else (ARRAYS[args.geometry], None)
    if args.method == "tdoa" and args.radius is not None:
        cli.error("Базовый TDOA + МНК работает с моделью плоской волны.")
    if args.command == "demo":
        if not (0.25 <= args.distance <= 5 and -40 <= args.snr <= 60 and 0 <= args.echo <= 1.5
                and np.isfinite(args.angle) and args.seed >= 0):
            cli.error("Проверьте дальность, SNR, угол, амплитуду эха и зерно.")
        rate = RATE
        channels = simulate(points, args.angle, args.distance, args.snr, args.seed, args.echo,
                            offsets_us=offsets, speed=args.speed, active=not args.no_source)
        if args.wav is not None:
            write_wave(args.wav, channels, RATE)
    else:
        if not np.isfinite(args.offset) or args.offset < 0:
            cli.error("Начало блока должно быть неотрицательным числом секунд.")
        channels, rate = read_wave(args.wav, args.offset)
    localizer = Localizer(points, rate, speed=args.speed, distance=args.radius,
                          peak_floor=args.peak_floor, offsets_us=offsets)
    result = localizer.evaluate(channels, args.method, return_map=args.map)
    if args.command == "demo":
        result["truth_deg"] = None if args.no_source else args.angle % 360
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
