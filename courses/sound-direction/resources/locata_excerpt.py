"""Create the course excerpts from LOCATA dev/task1/recording1/dicit (SciPy required)."""

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly

from localizer import write_wave
from study import TRUTH_FIELDS, write_table


CHANNELS = (4, 5, 6, 7, 9, 10, 11)
CLIPS = ((.24, .64, True), (1.2, 1.6, True), (2, 2.4, True), (2.64, 3.04, False))
WAV = "audio_array_dicit.wav"
TIMES = "audio_array_timestamps_dicit.txt"
ARRAY = "position_array_dicit.txt"
SOURCE = "position_source_loudspeaker1.txt"
VAD = "VAD_dicit_loudspeaker1.txt"
ATTRIBUTION = """# LOCATA development corpus, Task 1 / recording 1 / DICIT

These excerpts contain data from the LOCATA corpus, made available by the
LOCATA Challenge under the Open Data Commons Attribution License 1.0.
Credit: the LOCATA Challenge consortium (Christine Evers et al.). Cite the
LOCATA corpus, DOI 10.5281/zenodo.3630471, and Evers et al., *The LOCATA
Challenge: Acoustic Source Localization and Tracking*, DOI 10.1109/TASLP.2020.2990485.

- Corpus: https://www.locata.lms.tf.fau.de/corpus/
- Data: https://zenodo.org/records/3630471
- License: https://opendatacommons.org/licenses/by/1-0/

Course modifications: cut four subclips from one recording; selected seven
collinear microphones; resampled channels together to 16 kHz and quantized
to PCM16; projected microphone coordinates to their nominal x axis; computed
local azimuth from optical poses and used the supplied VAD to label activity.
The clips share one room, array and source session. See provenance.json.
"""


def stamp(row):
    fields = [int(row[key]) for key in ("year", "month", "day", "hour", "minute")]
    return (datetime(*fields) - datetime(2017, 1, 1)).total_seconds() + float(row["second"])


def tracking(path):
    import csv

    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    return np.array([stamp(row) for row in rows]), rows


def nearest(table, moment):
    time, rows = table
    index = int(np.argmin(np.abs(time - moment)))
    if abs(time[index] - moment) > .1:
        raise ValueError("No optical pose within 100 ms of reference time.")
    return rows[index], float(time[index] - moment)


def pose(row):
    rotation = np.array([[float(row[f"rotation_{i}{j}"]) for j in range(1, 4)] for i in range(1, 4)])
    return rotation, xyz(row)


def xyz(row, prefix=""):
    return np.array([float(row[prefix + name]) for name in "xyz"])


def extract(source, output):
    output.mkdir(parents=True, exist_ok=True)
    rate, pcm = wavfile.read(source / WAV)
    if rate != 48000 or pcm.ndim != 2 or pcm.shape[1] != 15 or pcm.dtype.kind != "f":
        raise ValueError("Expected original DICIT floating-point WAV: 15 channels, 48 kHz.")
    activity = np.loadtxt(source / VAD, skiprows=1, dtype=int)
    if len(activity) != len(pcm):
        raise ValueError("Audio and activity lengths differ.")
    array, emitter = tracking(source / ARRAY), tracking(source / SOURCE)
    with (source / TIMES).open(encoding="utf-8-sig") as file:
        start = stamp(dict(zip(file.readline().split(), file.readline().split())))
    snapshot, _ = nearest(array, start)
    rotation, center = pose(snapshot)
    local = [rotation.T @ (xyz(snapshot, f"mic{i}_") - center) for i in CHANNELS]
    if np.max(np.abs(np.asarray(local)[:, 1:])) > .005:
        raise ValueError("Selected channels depart from the expected x-axis by over 5 mm.")
    write_table(output / "geometry.csv", ("channel", "x_m", "y_m"),
                (dict(channel=i, x_m=round(float(point[0]), 3), y_m=0) for i, point in enumerate(local)))
    downsampled = resample_poly(pcm[:, np.asarray(CHANNELS) - 1], 1, 3, axis=0)
    manifest, truth, clips = [], [], []
    for number, (begin, end, active) in enumerate(CLIPS, 1):
        key = f"dicit-{number}"
        moment = start + (begin + end) / 2
        array_pos, array_dt = nearest(array, moment)
        source_pos, source_dt = nearest(emitter, moment)
        rotation, center = pose(array_pos)
        local_source = rotation.T @ (xyz(source_pos) - center)
        angle = float(np.rad2deg(np.arctan2(local_source[1], local_source[0])) % 360)
        if not np.all(activity[round(begin * rate):round(end * rate)] == int(active)):
            raise ValueError(f"VAD is not constant in {key}.")
        name = key + ".wav"
        write_wave(output / name, downsampled[round(begin * 16000):round(end * 16000)].T, 16000)
        manifest.append(dict(case_id=key, file=name))
        truth.append(dict(case_id=key, group="active" if active else "inactive", active=int(active),
                          truth_deg=round(angle, 3) if active else ""))
        clips.append(dict(case_id=key, begin_s=begin, end_s=end, tracking_midpoint_s=(begin + end) / 2,
                          array_tracking_offset_s=array_dt, source_tracking_offset_s=source_dt))
    write_table(output / "manifest.csv", ("case_id", "file"), manifest)
    write_table(output / "truth.csv", TRUTH_FIELDS, truth)
    provenance = dict(dataset="LOCATA", doi="10.5281/zenodo.3630471", subset="dev/task1/recording1/dicit",
                      input_sha256={name: hashlib.sha256((source / name).read_bytes()).hexdigest()
                                    for name in (WAV, TIMES, ARRAY, SOURCE, VAD)},
                      original_channels_one_based=CHANNELS, clips=clips)
    (output / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    (output / "attribution.md").write_text(ATTRIBUTION, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    extract(args.original, args.output)
    if args.zip:
        names = [f"dicit-{i}.wav" for i in range(1, len(CLIPS) + 1)]
        names += ["attribution.md", "geometry.csv", "manifest.csv", "provenance.json", "truth.csv"]
        with ZipFile(args.zip, "w", ZIP_DEFLATED) as archive:
            for name in sorted(names):
                archive.write(args.output / name, name)
