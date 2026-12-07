"""Paired experiments and a blind WAV archive for the diploma course.

Put this file beside localizer.py. Requires NumPy. Matplotlib is used only by plot.
"""

import argparse
import csv
from collections import defaultdict
from pathlib import Path
from time import perf_counter

import numpy as np

from localizer import ARRAYS, RATE, Localizer, read_geometry, read_wave, simulate, wrap_error, write_wave


FIELDS = ("case_id", "group", "method", "angle_deg", "mirror_deg", "status", "peak_strength", "cpu_ms",
          "lag_residual_us", "peak_floor")
TRUTH_FIELDS = ("case_id", "group", "truth_deg", "active")
METHODS = ("srp", "tdoa")
ABLATIONS = ("srp_raw", "srp_step5")


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_table(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def measure(case_id, group, localizer, samples, method, positive_y=False):
    start = perf_counter()
    result = localizer.evaluate(samples, method)
    elapsed = (perf_counter() - start) * 1000
    angle, mirror = result["estimate_deg"], result["mirror_deg"]
    status = result["status"]
    if positive_y and angle is not None:
        hypotheses = [candidate for candidate in (angle, mirror) if candidate is not None]
        matches = [candidate for candidate in hypotheses if 0 <= candidate <= 180]
        if not matches:
            angle, mirror, status = None, None, "outside_sector"
        elif len(matches) == 2:
            status = "ambiguous"
        elif mirror is not None:
            angle, mirror = matches[0], next(candidate for candidate in hypotheses if candidate != matches[0])
            status = "sector_resolved"
    return dict(case_id=case_id, group=group, method=method,
                angle_deg=angle, mirror_deg=mirror, status=status,
                peak_strength=result["peak_strength"], cpu_ms=elapsed, lag_residual_us=result.get("lag_residual_us"),
                peak_floor=localizer.peak_floor)


def angle_trials(split, repeats):
    """Spread truth angles around the nodes of both grids in each split."""
    seed_base, position = (22_000, .25) if split == "development" else (93_000, .75)
    count = 24 * repeats
    strata = np.random.default_rng(seed_base).permutation(count)
    for index, stratum in enumerate(strata):
        sector, repeat = divmod(index, repeats)
        offset = 5 * (stratum + position) / count - 2.5
        yield sector, repeat, (15 * sector + offset) % 360, seed_base + index


def simulations(output, split, repeats, threshold, thresholds=None):
    """Within a row of the design, both algorithms see the same block."""
    output.mkdir(parents=True, exist_ok=True)
    design = list(angle_trials(split, repeats))
    floors = thresholds or dict.fromkeys((*METHODS, *ABLATIONS), threshold)
    trials, truths = [], []
    cases = [
        # name, distance, nominal SNR, echo, skew per channel, source, fixed noise
        ("snr_20", 1, 20, 0, 0, True, False),
        ("snr_0", 1, 0, 0, 0, True, False),
        ("snr_minus10", 1, -10, 0, 0, True, False),
        ("fixed_snr_near", 0.25, 12, 0, 0, True, False),
        ("fixed_snr_far", 3, 12, 0, 0, True, False),
        ("fixed_noise_near", 0.5, 12, 0, 0, True, True),
        ("fixed_noise_far", 3, 12, 0, 0, True, True),
        ("echo", 1, 12, 0.8, 0, True, False),
        ("skew", 1, 12, 0, 12, True, False),
        ("no_source", 1, 8, 0, 0, False, False),
        ("common_noise", 1, 8, 0, 0, False, False),
    ]
    for geometry in ("Q4", "G9"):
        points = ARRAYS[geometry]
        models = {method: Localizer(points, RATE, peak_floor=floors[method]) for method in METHODS}
        ablations = {"srp_raw": Localizer(points, RATE, weight="raw", peak_floor=floors["srp_raw"]),
                     "srp_step5": Localizer(points, RATE, step=5, peak_floor=floors["srp_step5"])}
        spherical = {radius: Localizer(points, RATE, distance=radius, peak_floor=floors["srp"])
                     for radius in (0.25, 3)}
        for case, radius, snr, echo, skew, active, fixed in cases:
            group = f"{geometry}.{case}"
            for idx, repeat, angle, seed in design:
                offsets = np.random.default_rng(seed + 99).uniform(-skew, skew, len(points))
                record = simulate(points, angle, radius, snr, seed, echo, fixed,
                                  offsets_us=offsets, active=active,
                                  common_noise=.65 if case == "common_noise" else 0)
                key = f"{group}.{idx}.{repeat}"
                truths.append(dict(case_id=key, group=group, truth_deg=angle if active else "", active=int(active)))
                for method, model in models.items():
                    trials.append(measure(key, group, model, record, method))
                if case in {"snr_20", "snr_0", "echo", "no_source", "common_noise"}:
                    for name, alternative in ablations.items():
                        comparable = measure(key, group, alternative, record, "srp")
                        comparable["method"] = name
                        trials.append(comparable)
                if case.startswith("fixed_snr"):
                    comparable = measure(key, group, spherical[radius], record, "srp")
                    comparable["method"] = "srp_sphere"
                    trials.append(comparable)
                if case == "skew":
                    corrected = Localizer(points, RATE, peak_floor=floors["srp"], offsets_us=offsets)
                    comparable = measure(key, group, corrected, record, "srp")
                    comparable["method"] = "srp_offset"
                    trials.append(comparable)
    write_table(output / f"{split}-predictions.csv", FIELDS, trials)
    write_table(output / f"{split}-truth.csv", TRUTH_FIELDS, truths)


def blind_archive(output, seed):
    """A fresh, asymmetric, rotated planar geometry and unknown angles per run."""
    output.mkdir(parents=True, exist_ok=True)
    recordings = output / "input"
    recordings.mkdir(exist_ok=True)
    points = np.array([[-.049, .011], [-.019, -.037], [.026, -.027], [.055, .006], [.005, .042]])
    points -= points.mean(axis=0)
    write_table(recordings / "geometry.csv", ("channel", "x_m", "y_m"),
                (dict(channel=i, x_m=x, y_m=y) for i, (x, y) in enumerate(points)))
    random = np.random.default_rng(seed)
    manifest, truths = [], []
    scenarios = [("direct", True)] * 7 + [("echo", True)] * 4 + [("no_source", False)] * 3
    random.shuffle(scenarios)
    for index, (scenario, active) in enumerate(scenarios, 1):
        key = f"capture-{index:02d}"
        angle = round(float(random.uniform(0, 360)), 2)
        radius = float(random.uniform(.4, 2.4))
        snr = float(random.uniform(3, 18))
        case_seed = int(random.integers(1 << 31))
        # Separate from the regular comparison cases: asymmetric geometry, unseen angles, gain mismatch.
        samples = simulate(points, angle, radius, snr, case_seed, echo=.65 if scenario == "echo" else 0,
                           active=active)
        samples *= random.uniform(.85, 1.15, len(points))[:, None]
        name = key + ".wav"
        write_wave(recordings / name, samples, RATE)
        manifest.append(dict(case_id=key, file=name))
        truths.append(dict(case_id=key, group=scenario, truth_deg=angle if active else "", active=int(active)))
    write_table(recordings / "manifest.csv", ("case_id", "file"), manifest)
    write_table(output / "truth-kept-separate.csv", TRUTH_FIELDS, truths)


def predict(manifest, geometry, output, threshold, positive_y=False):
    points, offsets = read_geometry(geometry)
    pairs = []
    for row in read_table(manifest):
        file = manifest.parent / row["file"]
        samples, rate = read_wave(file, float(row.get("offset_s") or 0))
        localizer = Localizer(points, rate, peak_floor=threshold, offsets_us=offsets)
        for method in METHODS:
            pairs.append(measure(row["case_id"], "", localizer, samples, method, positive_y))
    write_table(output, FIELDS, pairs)


def wilson(successes, total):
    if total <= 0:
        return None, None
    p = successes / total
    z = 1.959963984540054
    factor = 1 + z * z / total
    center = (p + z * z / (2 * total)) / factor
    radius = z * (p * (1 - p) / total + z * z / (4 * total * total)) ** .5 / factor
    low = 0.0 if successes == 0 else max(0.0, center - radius)
    high = 1.0 if successes == total else min(1.0, center + radius)
    return low, high


def joined(predictions, truth):
    labels = read_table(truth)
    mapping = {row["case_id"]: row for row in labels}
    if len(mapping) != len(labels):
        raise ValueError("В файле эталонов повторяются case_id.")
    result = {}
    for row in read_table(predictions):
        key = row["case_id"], row["method"]
        if key in result or key[0] not in mapping:
            raise ValueError(f"Неуникальный прогноз или нет эталона: {key}.")
        label = mapping[key[0]]
        active = label["active"] == "1"
        angle = float(row["angle_deg"]) if row["angle_deg"].strip() else None
        mirror = float(row["mirror_deg"]) if row.get("mirror_deg", "").strip() else None
        bearing = float(label["truth_deg"]) if active else None
        if any(value is not None and not np.isfinite(value) for value in (angle, mirror, bearing)):
            raise ValueError(f"Углы должны быть конечными числами: {key}.")
        if mirror is not None and angle is None:
            raise ValueError(f"Зеркальная гипотеза без основной: {key}.")
        ambiguous = (mirror is not None and row.get("status") != "sector_resolved"
                     and abs(wrap_error(angle, mirror)) > 1e-8)
        error = abs(wrap_error(angle, bearing)) if active and angle is not None else None
        mirror_error = abs(wrap_error(mirror, bearing)) if active and ambiguous else None
        candidate_error = min(error, mirror_error) if mirror_error is not None else error
        result[key] = dict(key=key[0], group=label["group"], method=key[1], active=active,
                           truth_deg=bearing, issued=angle is not None, ambiguous=ambiguous,
                           error=None if ambiguous else error, candidate_error=candidate_error,
                           cpu=float(row["cpu_ms"]), peak_strength=float(row["peak_strength"]),
                           peak_floor=float(row["peak_floor"]) if row.get("peak_floor", "").strip() else None)
    covered = {key[0] for key in result}
    if covered != set(mapping):
        raise ValueError("Обработайте все записи манифеста. Отказ обозначается пустым углом, а не удалением строки.")
    for method in METHODS:
        method_ids = {case_id for case_id, name in result if name == method}
        if method_ids and method_ids != covered:
            raise ValueError(f"В прогнозах метода {method} отсутствуют записи из манифеста.")
    return list(result.values())


def evaluate(predictions, truth, output, independent, false_limit=None):
    groups = defaultdict(list)
    for item in joined(predictions, truth):
        groups[item["group"], item["method"]].append(item)
    results = []
    for (group, method), rows in sorted(groups.items()):
        active = [item for item in rows if item["active"]]
        negative = [item for item in rows if not item["active"]]
        errors = np.array([item["error"] for item in active if item["error"] is not None])
        good = int(np.count_nonzero(errors <= 10))
        ambiguous_matches = sum(item["ambiguous"] and item["candidate_error"] <= 10 for item in active)
        false = sum(item["issued"] for item in negative)
        false_rate = false / len(negative) if negative else None
        low, high = wilson(good, len(active)) if independent else (None, None)
        fl, fh = wilson(false, len(negative)) if independent else (None, None)
        results.append(dict(group=group, method=method, n=len(rows), source_n=len(active), no_source_n=len(negative),
                            issued_n=sum(row["issued"] for row in active),
                            resolved_n=len(errors), ambiguous_n=sum(row["ambiguous"] for row in active),
                            ambiguous_matches_10=ambiguous_matches,
                            hypothesis_success_10=(good + ambiguous_matches) / len(active) if active else None,
                            success_10=good / len(active) if active else None, success_low=low, success_high=high,
                            mae=float(errors.mean()) if errors.size else None,
                            rmse=float(np.sqrt(np.mean(errors ** 2))) if errors.size else None,
                            p90=float(np.quantile(errors, .9)) if errors.size else None,
                            false_alarm=false_rate, false_low=fl, false_high=fh,
                            ambiguous_false_n=sum(item["ambiguous"] for item in negative),
                            false_alarm_limit=false_limit if negative else None,
                            false_alarm_pass=false_rate <= false_limit if negative and false_limit is not None else None,
                            cpu_median_ms=float(np.median([row["cpu"] for row in rows]))))
    if not results:
        raise ValueError("Нет результатов для отчёта.")
    write_table(output, tuple(results[0]), results)
    return results


def tune(predictions, truth, output, false_limit):
    """Sweep one fixed threshold on unfiltered development predictions only."""
    items = joined(predictions, truth)
    rows = []
    for method in sorted({item["method"] for item in items}):
        active = [item for item in items if item["method"] == method and item["active"]]
        negative = [item for item in items if item["method"] == method and not item["active"]]
        if not active or not negative:
            continue
        conditions = defaultdict(list)
        for item in negative:
            conditions[item["group"]].append(item)
        candidates = []
        for threshold_index in range(101):
            threshold = threshold_index / 100
            good = sum(item["error"] is not None and item["error"] <= 10
                       and item["peak_strength"] >= threshold for item in active)
            false_counts = {group: sum(item["issued"] and item["peak_strength"] >= threshold for item in members)
                            for group, members in conditions.items()}
            rates = {group: count / len(conditions[group]) for group, count in false_counts.items()}
            worst = max(rates.values())
            candidates.append(dict(method=method, threshold=threshold, success_10=good / len(active),
                                   false_alarm=sum(false_counts.values()) / len(negative), worst_false_alarm=worst,
                                   worst_conditions=" | ".join(sorted(group for group, rate in rates.items() if rate == worst)),
                                   passes_all=worst <= false_limit, selected=False))
        eligible = [row for row in candidates if row["passes_all"]]
        if eligible:
            best = max(eligible, key=lambda row: (row["success_10"], -row["worst_false_alarm"],
                                                 -row["false_alarm"], -row["threshold"]))
            best["selected"] = True
        rows.extend(candidates)
    if not rows:
        raise ValueError("Нужны разработки с источником и без него для одного метода.")
    write_table(output, tuple(rows[0]), rows)
    return rows


def selected_thresholds(path):
    selected = {}
    for row in read_table(path):
        method = row["method"]
        if row["selected"] == "True" and method in (*METHODS, *ABLATIONS):
            threshold = float(row["threshold"])
            if method in selected or row["passes_all"] != "True" or not 0 <= threshold <= 1:
                raise ValueError(f"Некорректная выбранная строка для {method}.")
            selected[method] = threshold
    missing = set((*METHODS, *ABLATIONS)) - selected.keys()
    if missing:
        raise ValueError(f"Нет допустимого порога для: {', '.join(sorted(missing))}.")
    return selected


def compare_grids(predictions, truth, output):
    blocks = defaultdict(dict)
    for item in joined(predictions, truth):
        if item["active"] and item["method"] in ("srp", "srp_step5"):
            blocks[item["group"], item["key"]][item["method"]] = item
    comparable = {group for (group, _), methods in blocks.items() if "srp_step5" in methods}
    if not comparable:
        raise ValueError("В таблице нет парных прогнозов для двух сеток.")
    groups = defaultdict(list)
    floors = set()
    bands = ("[0; 1)", "[1; 2)", "[2; 2.5]")
    for (group, key), methods in blocks.items():
        if group not in comparable:
            continue
        if set(methods) != {"srp", "srp_step5"}:
            raise ValueError(f"Отсутствует прогноз для одной сетки на {key}.")
        fine, coarse = methods["srp"], methods["srp_step5"]
        if fine["peak_floor"] is None or fine["peak_floor"] != coarse["peak_floor"]:
            raise ValueError("Для сравнения сеток пересчитайте обе при одном --peak-floor.")
        floors.add(fine["peak_floor"])
        distance = abs((fine["truth_deg"] + 2.5) % 5 - 2.5)
        errors = fine["error"], coarse["error"]
        groups[group, "all"].append(errors)
        groups[group, bands[min(int(distance), 2)]].append(errors)
    if len(floors) != 1:
        raise ValueError("Для всех групп укажите один фиксированный --peak-floor.")
    rows = []
    for (group, phase), comparisons in sorted(groups.items()):
        paired_errors = np.array([pair for pair in comparisons if None not in pair])
        rows.append(dict(group=group, distance_to_5deg_node=phase, n=len(comparisons), paired_n=len(paired_errors),
                         success_1deg=sum(first is not None and first <= 10 for first, _ in comparisons) / len(comparisons),
                         success_5deg=sum(second is not None and second <= 10 for _, second in comparisons) / len(comparisons),
                         mae_1deg=float(paired_errors[:, 0].mean()) if paired_errors.size else None,
                         mae_5deg=float(paired_errors[:, 1].mean()) if paired_errors.size else None,
                         mae_5deg_minus_1deg=float(np.diff(paired_errors, axis=1).mean()) if paired_errors.size else None))
    write_table(output, tuple(rows[0]), rows)


def paired(predictions, truth, output, seed, repetitions):
    pairs = defaultdict(dict)
    for item in joined(predictions, truth):
        if item["active"] and item["method"] in METHODS:
            pairs[item["group"], item["key"]][item["method"]] = (
                item["error"] is not None and item["error"] <= 10)
    groups = defaultdict(list)
    for (group, key), methods in pairs.items():
        if set(methods) != set(METHODS):
            raise ValueError(f"Нет пары методов для блока {key}.")
        groups[group].append(int(methods["srp"]) - int(methods["tdoa"]))
    rng = np.random.default_rng(seed)
    rows = []
    for group, differences in sorted(groups.items()):
        delta = np.array(differences)
        boot = rng.choice(delta, (repetitions, len(delta)), replace=True).mean(axis=1)
        low, high = np.quantile(boot, (.025, .975))
        rows.append(dict(group=group, n=len(delta), srp_minus_tdoa=float(delta.mean()), low95=low, high95=high))
    write_table(output, ("group", "n", "srp_minus_tdoa", "low95", "high95"), rows)


def plot(summary, output):
    import matplotlib.pyplot as plt

    records = read_table(summary)
    groups = list(dict.fromkeys(row["group"] for row in records))
    active = [row for row in records if row["success_10"]]
    negative = [row for row in records if row["false_alarm"]]
    figure, axes = plt.subplots(2, 1, figsize=(max(8, len(groups) * 0.55), 7), layout="constrained")
    for ax, rows, value, title in (
        (axes[0], active, "success_10", "Успехи в пределах 10° среди всех блоков с источником"),
        (axes[1], negative, "false_alarm", "Ложные выдачи среди блоков без источника"),
    ):
        for method, marker in (("srp", "o"), ("tdoa", "x"), ("srp_sphere", "^"),
                               ("srp_raw", "s"), ("srp_step5", "+"), ("srp_offset", "v")):
            points = [row for row in rows if row["method"] == method]
            if points:
                ax.scatter([groups.index(row["group"]) for row in points],
                           [float(row[value]) * 100 for row in points], marker=marker, label=method)
        if rows:
            ax.legend()
        ax.set(title=title, ylabel="Доля, %", ylim=(-2, 102))
        ax.set_xticks(range(len(groups)), groups, rotation=40, ha="right")
        ax.grid(alpha=.25, axis="y")
    figure.savefig(output, dpi=150)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    sim = commands.add_parser("simulate")
    sim.add_argument("output", type=Path)
    sim.add_argument("--split", choices=("development", "test"), default="test")
    sim.add_argument("--repeats", type=int, default=3)
    floors = sim.add_mutually_exclusive_group()
    floors.add_argument("--peak-floor", type=float, default=.12)
    floors.add_argument("--thresholds", type=Path, help="Замороженные пороги из tune для контрольного набора.")
    blind = commands.add_parser("blind")
    blind.add_argument("output", type=Path)
    blind.add_argument("--seed", type=int, default=90537)
    run = commands.add_parser("predict")
    run.add_argument("manifest", type=Path)
    run.add_argument("geometry", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--peak-floor", type=float, default=.12)
    run.add_argument("--positive-y", action="store_true", help="Заранее известный сектор 0–180°, например для DICIT.")
    report = commands.add_parser("report")
    report.add_argument("predictions", type=Path)
    report.add_argument("truth", type=Path)
    report.add_argument("output", type=Path)
    report.add_argument("--independent", action="store_true", help="Печатать интервалы Уилсона для независимых блоков.")
    report.add_argument("--false-limit", type=float,
                        help="Проверить допуск отдельно по каждому условию без источника и методу.")
    dev = commands.add_parser("tune")
    dev.add_argument("predictions", type=Path, help="Файл development-predictions.csv с --peak-floor 0.")
    dev.add_argument("truth", type=Path)
    dev.add_argument("output", type=Path)
    dev.add_argument("--false-limit", type=float, default=.05)
    grids = commands.add_parser("grid", help="Сравнить сетки 1° и 5° на общих блоках при одном пороге.")
    grids.add_argument("predictions", type=Path)
    grids.add_argument("truth", type=Path)
    grids.add_argument("output", type=Path)
    comparison = commands.add_parser("paired")
    comparison.add_argument("predictions", type=Path)
    comparison.add_argument("truth", type=Path)
    comparison.add_argument("output", type=Path)
    comparison.add_argument("--seed", type=int, default=7)
    comparison.add_argument("--repetitions", type=int, default=2000)
    graph = commands.add_parser("plot")
    graph.add_argument("summary", type=Path)
    graph.add_argument("output", type=Path)
    args = cli.parse_args()
    if args.command == "simulate":
        if args.repeats < 1:
            cli.error("Число повторов должно быть положительным.")
        if args.thresholds and args.split != "test":
            cli.error("Замороженные пороги применяются только к --split test.")
        thresholds = selected_thresholds(args.thresholds) if args.thresholds else None
        simulations(args.output, args.split, args.repeats, args.peak_floor, thresholds)
    elif args.command == "blind":
        blind_archive(args.output, args.seed)
    elif args.command == "predict":
        predict(args.manifest, args.geometry, args.output, args.peak_floor, args.positive_y)
    elif args.command == "report":
        if args.false_limit is not None and not 0 <= args.false_limit <= 1:
            cli.error("Допуск ложных выдач должен быть в пределах от 0 до 1.")
        results = evaluate(args.predictions, args.truth, args.output, args.independent, args.false_limit)
        if args.false_limit is not None:
            checked = [row for row in results if row["no_source_n"]]
            if not checked:
                cli.exit(1, "Недостаточно данных для приёмки: отсутствуют условия без источника.\n")
            failed = [f"{row['group']}/{row['method']}" for row in checked if not row["false_alarm_pass"]]
            if failed:
                cli.exit(1, f"Допуск ложных выдач превышен: {', '.join(failed)}. Подробности в CSV.\n")
    elif args.command == "tune":
        if not 0 <= args.false_limit <= 1 or args.predictions.name != "development-predictions.csv":
            cli.error("Используйте development-predictions.csv и долю ложных выдач между 0 и 1.")
        if any(row["status"] == "weak_support" or float(row.get("peak_floor") or 0) != 0
               for row in read_table(args.predictions)):
            cli.error("Пересчитайте development с --peak-floor 0 до подбора порога.")
        rows = tune(args.predictions, args.truth, args.output, args.false_limit)
        missing = {row["method"] for row in rows} - {row["method"] for row in rows if row["selected"]}
        if missing:
            cli.exit(1, f"Допустимого порога нет для: {', '.join(sorted(missing))}. Подробности в CSV.\n")
    elif args.command == "grid":
        compare_grids(args.predictions, args.truth, args.output)
    elif args.command == "paired":
        if not 100 <= args.repetitions <= 100_000:
            cli.error("Число бутстреп-выборок должно быть от 100 до 100000.")
        paired(args.predictions, args.truth, args.output, args.seed, args.repetitions)
    else:
        plot(args.summary, args.output)


if __name__ == "__main__":
    main()
