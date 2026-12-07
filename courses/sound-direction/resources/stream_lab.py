"""Replay or capture a synchronised array with explicit frame counters.

Requires NumPy and localizer.py alongside this file. The capture subcommand
uses the optional sounddevice package and opens the selected audio input.
"""

import argparse
from contextlib import ExitStack
import csv
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
import signal
from threading import Event
from time import perf_counter, sleep
import wave

import numpy as np

from localizer import FRAME, HOP, Localizer, read_geometry


WINDOW = FRAME + 2 * HOP
FIELDS = ("start_sample", "end_sample_exclusive", "tag", "estimate_deg",
          "mirror_deg", "processing_ms", "adc_to_result_ms", "adc_window_end_s", "result_clock_s",
          "input_blocks", "input_samples", "processed_samples", "driver_overflows", "queue_overflows",
          "queue_dropped_samples", "queue_high_water_observed")


@dataclass(frozen=True)
class AudioBlock:
    start: int
    samples: np.ndarray
    driver_overflow: bool = False
    adc_end: float | None = None


class FrameAssembler:
    def __init__(self, channels):
        self.channels = channels
        self.buffer = np.empty((channels, 0))
        self.start = 0
        self.expected = None

    def append(self, first, samples, discontinuity=False):
        if samples.ndim != 2 or samples.shape[0] != self.channels or not samples.shape[1]:
            raise ValueError("Ожидается непустой синхронный блок channels × frames.")
        gap = discontinuity or (self.expected is not None and first != self.expected)
        if self.expected is None or gap:
            self.buffer = np.empty((self.channels, 0))
            self.start = first
        self.expected = first + samples.shape[1]
        self.buffer = np.concatenate((self.buffer, samples), axis=1)
        windows = []
        while self.buffer.shape[1] >= WINDOW:
            # Keep overlap, but never carry samples across a discontinuity.
            windows.append((self.start, self.buffer[:, :WINDOW]))
            self.start += HOP
            self.buffer = self.buffer[:, HOP:]
        return gap, windows


def replay(path, drop, realtime):
    with wave.open(str(path), "rb") as record:
        rate = record.getframerate()
        count = record.getnchannels()
        if record.getsampwidth() != 2 or record.getcomptype() != "NONE":
            raise ValueError("Для воспроизведения нужен PCM16.")
        clock = perf_counter()
        index = 0
        while buffer := record.readframes(HOP):
            samples = np.frombuffer(buffer, dtype="<i2").reshape(-1, count).T / 32768
            first = index * HOP
            end = clock + (first + samples.shape[1]) / rate
            if realtime:
                sleep(max(0.0, end - perf_counter()))
            if index != drop:
                # A WAV has no hardware timestamp. The replay result has no ADC latency.
                yield AudioBlock(first, samples)
            else:
                yield dict(tag="replay_drop", start_sample=first, end_sample_exclusive=first + samples.shape[1])
            index += 1
        yield dict(tag="replay_end", input_blocks=index, input_samples=record.getnframes())


def capture(device, rate, channels, seconds, queue_blocks, *, stop=None):
    import sounddevice as sd

    sd.check_input_settings(device=device, channels=channels, samplerate=rate, dtype="float32")
    queue = Queue(maxsize=queue_blocks)
    notices = []
    counter = 0
    input_blocks = driver_overflows = queue_overflows = queue_dropped_samples = observed_depth = 0

    def callback(indata, frames, timestamps, status):
        nonlocal counter, input_blocks, driver_overflows, queue_overflows, queue_dropped_samples, observed_depth
        first = counter
        counter += frames
        input_blocks += 1
        overflow = bool(status.input_overflow)
        if overflow:
            driver_overflows += 1
            # This flag cannot tell how many samples the driver lost before this block.
            notices.append(dict(tag="driver_overflow", start_sample=first))
        # Translate the ADC endpoint into the local perf_counter clock at this callback.
        adc_end = perf_counter() + (
            timestamps.inputBufferAdcTime + frames / rate - timestamps.currentTime)
        try:
            queue.put_nowait(AudioBlock(first, indata.T.copy(), overflow, adc_end))
            observed_depth = max(observed_depth, queue.qsize())
        except Full:
            queue_overflows += 1
            queue_dropped_samples += frames
            notices.append(dict(tag="queue_overflow", start_sample=first, end_sample_exclusive=counter))

    with sd.InputStream(device=device, samplerate=rate, blocksize=HOP,
                        channels=channels, dtype="float32", callback=callback):
        until = perf_counter() + seconds
        while perf_counter() < until and (stop is None or not stop.is_set()):
            try:
                yield queue.get(timeout=.2)
            except Empty:
                continue
    # After the stream is closed this queue has no producer. Drain every accepted block.
    while not queue.empty():
        yield queue.get_nowait()
    # Log hardware flags independently of whether the associated callback fit into the audio queue.
    yield from notices
    yield dict(tag="capture_end", input_blocks=input_blocks, input_samples=counter,
               driver_overflows=driver_overflows, queue_overflows=queue_overflows,
               queue_dropped_samples=queue_dropped_samples, queue_high_water_observed=observed_depth)


class AudioSegments:
    def __init__(self, directory, channels, rate, stack):
        directory.mkdir(parents=True, exist_ok=False)
        self.directory, self.channels, self.rate = directory, channels, rate
        index = stack.enter_context((directory / "segments.csv").open("w", newline="", encoding="utf-8"))
        self.index = csv.writer(index)
        self.index.writerow(("file", "start_sample", "end_sample_exclusive"))
        self.wav, self.first, self.length, self.name = None, 0, 0, ""
        stack.callback(self.close_segment)

    def close_segment(self):
        if self.wav is not None:
            self.wav.close()
            self.index.writerow((self.name, self.first, self.first + self.length))
            self.wav = None

    def append(self, first, block, gap):
        if gap:
            self.close_segment()
        if self.wav is None:
            self.first, self.length = first, 0
            self.name = f"segment-{first:012d}.wav"
            self.wav = wave.open(str(self.directory / self.name), "wb")
            self.wav.setparams((self.channels, 2, self.rate, 0, "NONE", "not compressed"))
        pcm = np.rint(np.clip(block.T, -1, 1) * 32767).astype("<i2")
        self.wav.writeframesraw(pcm.tobytes())
        self.length += block.shape[1]


def process(blocks, points, offsets, rate, output, threshold, audio_directory=None):
    localizer = Localizer(points, rate, peak_floor=threshold, offsets_us=offsets)
    assembler = FrameAssembler(len(points))
    with ExitStack() as stack:
        audio = AudioSegments(audio_directory, len(points), rate, stack) if audio_directory else None
        stream = stack.enter_context(output.open("w", newline="", encoding="utf-8"))
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        processed_samples = 0
        for item in blocks:
            if not isinstance(item, AudioBlock):
                writer.writerow({**item, "processed_samples": processed_samples} if item["tag"].endswith("_end") else item)
                continue
            first, block = item.start, item.samples
            gap, windows = assembler.append(first, block, item.driver_overflow)
            if audio:
                audio.append(first, block, gap)
            if gap:
                writer.writerow(dict(start_sample=first, tag="discontinuity"))
            processed_samples += block.shape[1]
            block_end = first + block.shape[1]
            for start, window in windows:
                begin = perf_counter()
                estimate = localizer.evaluate(window)
                produced = perf_counter()
                end = start + WINDOW
                # When several windows end in one callback, account for their distinct end samples.
                window_adc = None if item.adc_end is None else item.adc_end - (block_end - end) / rate
                writer.writerow(dict(start_sample=start, end_sample_exclusive=end, tag=estimate["status"],
                                     estimate_deg=estimate["estimate_deg"], mirror_deg=estimate["mirror_deg"],
                                     processing_ms=(produced - begin) * 1000,
                                     adc_to_result_ms=None if window_adc is None else (produced - window_adc) * 1000,
                                     adc_window_end_s=window_adc, result_clock_s=produced))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    saved = commands.add_parser("replay")
    saved.add_argument("wav", type=Path)
    saved.add_argument("--drop-block", type=int, help="Номер искусственно пропущенного блока по 512 отсчётов.")
    saved.add_argument("--real-time", action="store_true")
    live = commands.add_parser("capture")
    live.add_argument("--device", type=int, required=True)
    live.add_argument("--rate", type=int, default=16000)
    live.add_argument("--seconds", type=float, default=10)
    live.add_argument("--queue-blocks", type=int, default=16)
    for command in (saved, live):
        command.add_argument("--geometry", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--audio-dir", type=Path, help="Новый каталог WAV-сегментов и их индекса.")
        command.add_argument("--peak-floor", type=float, default=.12)
    args = cli.parse_args()
    points, offsets = read_geometry(args.geometry)
    if args.command == "replay":
        with wave.open(str(args.wav), "rb") as record:
            rate = record.getframerate()
            if record.getnchannels() != len(points):
                cli.error("Число дорожек WAV отличается от числа строк геометрии.")
            if args.drop_block is not None and not 0 <= args.drop_block * HOP < record.getnframes():
                cli.error("Указанный номер пропускаемого блока отсутствует в WAV.")
        blocks = replay(args.wav, args.drop_block, args.real_time)
        process(blocks, points, offsets, rate, args.output, args.peak_floor, args.audio_dir)
        return
    if not 0 < args.seconds <= 300 or not 1 <= args.queue_blocks <= 512:
        cli.error("Задайте длительность до 300 секунд и от 1 до 512 блоков очереди.")
    rate = args.rate
    stop = Event()
    previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        blocks = capture(args.device, rate, len(points), args.seconds, args.queue_blocks, stop=stop)
        process(blocks, points, offsets, rate, args.output, args.peak_floor, args.audio_dir)
    finally:
        signal.signal(signal.SIGINT, previous)


if __name__ == "__main__":
    main()
