export const SAMPLE_RATE = 16_000;
export const SOUND_SPEED = 343;
export const FRAME = 1024;
const HOP = 512;
const INTERPOLATION = 4;
const ANGLE_STEP = 1;
export const PEAK_FLOOR = .12;

export type Point = readonly [number, number];

export const geometries = {
  L4: [[-0.045, 0], [-0.015, 0], [0.015, 0], [0.045, 0]],
  Q4: [[-0.03, -0.03], [0.03, -0.03], [0.03, 0.03], [-0.03, 0.03]],
  R8: Array.from({ length: 8 }, (_, m): Point => [
    0.045 * Math.cos(m * Math.PI / 4), 0.045 * Math.sin(m * Math.PI / 4),
  ]),
  G9: [-0.03, 0, 0.03].flatMap((y) => [-0.03, 0, 0.03].map((x): Point => [x, y])),
} satisfies Record<string, readonly Point[]>;

export type Geometry = keyof typeof geometries;
export type Signal = Float64Array;

const TAU = 2 * Math.PI;
const radians = (degree: number) => degree * Math.PI / 180;
export const wrapError = (estimate: number, truth: number) =>
  ((estimate - truth + 180) % 360 + 360) % 360 - 180;

export function foldedFrequency(frequency: number, rate: number) {
  return Math.abs(((frequency + rate / 2) % rate + rate) % rate - rate / 2);
}

export function randomSequence(seed: number) {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(1664525, state) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

function fft(real: Signal, imag: Signal, inverse = false) {
  const count = real.length;
  for (let index = 1, flipped = 0; index < count; index++) {
    let bit = count >> 1;
    for (; flipped & bit; bit >>= 1) flipped ^= bit;
    flipped ^= bit;
    if (index < flipped) {
      [real[index], real[flipped]] = [real[flipped], real[index]];
      [imag[index], imag[flipped]] = [imag[flipped], imag[index]];
    }
  }
  for (let width = 2; width <= count; width *= 2) {
    const half = width / 2;
    const angle = (inverse ? TAU : -TAU) / width;
    const rotationX = Math.cos(angle);
    const rotationY = Math.sin(angle);
    for (let start = 0; start < count; start += width) {
      let phaseX = 1;
      let phaseY = 0;
      for (let k = 0; k < half; k++) {
        const a = start + k;
        const b = a + half;
        const x = phaseX * real[b] - phaseY * imag[b];
        const y = phaseX * imag[b] + phaseY * real[b];
        real[b] = real[a] - x;
        imag[b] = imag[a] - y;
        real[a] += x;
        imag[a] += y;
        const nextX = phaseX * rotationX - phaseY * rotationY;
        phaseY = phaseX * rotationY + phaseY * rotationX;
        phaseX = nextX;
      }
    }
  }
  if (inverse) {
    for (let index = 0; index < count; index++) {
      real[index] /= count;
      imag[index] /= count;
    }
  }
}

function spectrum(channel: Signal, offset = 0, hann = true) {
  const mean = channel.slice(offset, offset + FRAME).reduce((sum, x) => sum + x, 0) / FRAME;
  const real = Float64Array.from({ length: FRAME }, (_, n) => {
    const window = hann ? (1 - Math.cos(TAU * n / (FRAME - 1))) / 2 : 1;
    return ((channel[n + offset] ?? 0) - mean) * window;
  });
  const imag = new Float64Array(FRAME);
  fft(real, imag);
  return { real, imag };
}

export function magnitudes(signal: Signal, hann: boolean) {
  const { real, imag } = spectrum(signal, 0, hann);
  return real.slice(0, FRAME / 2 + 1).map((x, i) => Math.hypot(x, imag[i]));
}

export type Curve = { xs: Signal; ys: Signal };

/** Positive lag means that the feature in i arrived after the feature in j. */
export function timeCorrelation(i: Signal, j: Signal, maxLag: number): Curve {
  const xs = Float64Array.from({ length: 2 * maxLag + 1 }, (_, k) => k - maxLag);
  const ys = xs.map((lag) => {
    let numerator = 0;
    let a2 = 0;
    let b2 = 0;
    for (let k = Math.max(0, lag); k < Math.min(i.length, j.length + lag); k++) {
      const a = i[k];
      const b = j[k - lag];
      numerator += a * b;
      a2 += a ** 2;
      b2 += b ** 2;
    }
    const norm = Math.sqrt(a2 * b2);
    return norm > 0 ? numerator / norm : 0;
  });
  return { xs, ys };
}

export function maxIndex(values: Signal) {
  return values.reduce((best, value, index) => value > values[best] + 1e-12 ? index : best, 0);
}

function pointAt(angle: number, distance: number): Point {
  return [distance * Math.cos(radians(angle)), distance * Math.sin(radians(angle))];
}

function pairDelay(i: Point, j: Point, angle: number) {
  const unit = pointAt(angle, 1);
  return ((j[0] - i[0]) * unit[0] + (j[1] - i[1]) * unit[1]) / SOUND_SPEED;
}

export type Scene = {
  angle: number;
  distance: number;
  snr: number;
  echo: number;
  seed: number;
  active?: boolean;
};

/** A deterministic, unit-RMS multisine; the frame generator adds independent channel noise. */
export function makeScene(geometry: Geometry, scene: Scene): Signal[] {
  const phases = randomSequence(scene.seed);
  const tones = Array.from({ length: 37 }, (_, k) => ({
    phase: phases() * TAU,
    frequency: 515 + k * 78 + 24 * phases(),
  }));
  const direct = pointAt(scene.angle, scene.distance);
  const reflectionDistance = scene.distance + 1.2;
  const echo = pointAt(scene.angle + 65, reflectionDistance);
  const maxTravel = Math.ceil((reflectionDistance + 0.1) * SAMPLE_RATE / SOUND_SPEED);
  const count = FRAME + 2 * HOP;
  const source = Float64Array.from({ length: count + maxTravel + 2 }, (_, n) =>
    Math.sqrt(2 / tones.length) * tones.reduce(
      (sum, tone) => sum + Math.sin(TAU * tone.frequency * n / SAMPLE_RATE + tone.phase), 0,
    ),
  );
  const sampleAt = (index: number) => {
    const low = Math.floor(index);
    const fraction = index - low;
    return source[low] * (1 - fraction) + source[low + 1] * fraction;
  };
  // Center SNR is defined before band selection, for the direct path alone.
  const noiseRms = 10 ** (-scene.snr / 20) / scene.distance;
  return geometries[geometry].map(([x, y], channel) => {
    const d = Math.hypot(direct[0] - x, direct[1] - y);
    const r = Math.hypot(echo[0] - x, echo[1] - y);
    const delay = d * SAMPLE_RATE / SOUND_SPEED;
    const reflectedDelay = r * SAMPLE_RATE / SOUND_SPEED;
    const echoGain = scene.echo * reflectionDistance / (scene.distance * r);
    const noise = randomSequence(scene.seed + (channel + 1) * 6569);
    return Float64Array.from({ length: count }, (_, n) => {
      const start = n + maxTravel;
      const white = (noise() + noise() + noise() - 1.5) * 2;
      const signal = scene.active === false ? 0 : sampleAt(start - delay) / d + echoGain * sampleAt(start - reflectedDelay);
      return signal + noiseRms * white;
    });
  });
}

function phatCorrelation(framesI: ReturnType<typeof spectrum>[], framesJ: ReturnType<typeof spectrum>[], sampleRate: number) {
  const count = FRAME * INTERPOLATION;
  const real = new Float64Array(count);
  const imag = new Float64Array(count);
  const first = Math.max(1, Math.ceil(500 * FRAME / sampleRate));
  const last = Math.min(FRAME / 2 - 1, Math.floor(3500 * FRAME / sampleRate));
  for (let frame = 0; frame < framesI.length; frame++) {
    const i = framesI[frame];
    const j = framesJ[frame];
    for (let k = first; k <= last; k++) {
      const x = i.real[k] * j.real[k] + i.imag[k] * j.imag[k];
      const y = i.imag[k] * j.real[k] - i.real[k] * j.imag[k];
      const mag = Math.hypot(x, y);
      if (mag < 1e-12) continue;
      real[k] += x / mag;
      imag[k] += y / mag;
    }
  }
  for (let k = first; k <= last; k++) {
    real[k] /= framesI.length;
    imag[k] /= framesI.length;
    real[count - k] = real[k];
    imag[count - k] = -imag[k];
  }
  fft(real, imag, true);
  return real;
}

function atLag(signal: Signal, lag: number) {
  const index = Math.floor(lag);
  const lo = (index + signal.length) % signal.length;
  const hi = (lo + 1) % signal.length;
  return signal[lo] + (lag - index) * (signal[hi] - signal[lo]);
}

/** Same sign as the course model: Xi * conjugate(Xj), lag = (dj baseline projection)/c. */
export function scanAzimuth(geometry: Geometry, channels: Signal[], sampleRate = SAMPLE_RATE, offset = 0,
  options: { radius?: number; peakFloor?: number } = {}) {
  return scanPositions(geometries[geometry], channels, sampleRate, offset, options);
}

export function scanPositions(positions: readonly Point[], channels: Signal[], sampleRate: number, offset: number,
  options: { radius?: number; peakFloor?: number } = {}) {
  const frameCount = Math.min(3, 1 + Math.floor((channels[0].length - offset - FRAME) / HOP));
  const frames = channels.map((channel) =>
    Array.from({ length: frameCount }, (_, i) => spectrum(channel, offset + i * HOP)));
  const pairs = frames.flatMap((channel, i) => frames.slice(i + 1).map((other, relative) => ({
    i,
    j: i + relative + 1,
    correlation: phatCorrelation(channel, other, sampleRate),
  })));
  const angles = Float64Array.from({ length: 360 / ANGLE_STEP }, (_, i) => i * ANGLE_STEP);
  const scores = angles.map((angle) => pairs.reduce((sum, pair) => {
    const first = positions[pair.i];
    const second = positions[pair.j];
    let delay = pairDelay(first, second, angle);
    if (options.radius !== undefined) {
      const [x, y] = pointAt(angle, options.radius);
      delay = (Math.hypot(x - first[0], y - first[1]) - Math.hypot(x - second[0], y - second[1])) / SOUND_SPEED;
    }
    const lag = delay * sampleRate * INTERPOLATION;
    return sum + atLag(pair.correlation, lag);
  }, 0) / pairs.length);
  const peakIndex = maxIndex(scores);
  const estimate = angles[peakIndex];
  const peak = scores[peakIndex];
  const span = peak - Math.min(...scores);
  const firstBin = Math.max(1, Math.ceil(500 * FRAME / sampleRate));
  const lastBin = Math.min(FRAME / 2 - 1, Math.floor(3500 * FRAME / sampleRate));
  const peakStrength = Math.max(0, peak * FRAME * INTERPOLATION / (2 * (lastBin - firstBin + 1)));
  const alternate = scores.reduce((best, score, i) =>
    Math.abs(wrapError(angles[i], estimate)) >= 25 ? Math.max(best, score) : best, -Infinity);
  const [originX, originY] = positions[0];
  const [axisX, axisY] = positions.reduce<Point>((longest, [x, y]) => {
    const length = Math.hypot(x - originX, y - originY);
    return length > Math.hypot(...longest) ? [x - originX, y - originY] : longest;
  }, [0, 0]);
  const linear = positions.every(([x, y]) => Math.abs(axisX * (y - originY) - axisY * (x - originX)) < 1e-10);
  const axisDegrees = Math.atan2(axisY, axisX) * 180 / Math.PI;
  const mirror = (2 * axisDegrees - estimate + 720) % 360;
  return {
    curve: { xs: angles, ys: scores } satisfies Curve,
    estimate,
    separation: span > 1e-12 ? (peak - alternate) / span : 0,
    peakStrength,
    status: span <= 1e-12 ? "no_peak" : peakStrength < (options.peakFloor ?? PEAK_FLOOR) ? "weak_support" : "supported",
    informative: span > 1e-12 && peakStrength >= (options.peakFloor ?? PEAK_FLOOR),
    mirror: linear && Math.abs(wrapError(mirror, estimate)) > 1e-8 ? mirror : null,
  };
}

export function sine(frequency: number, rate: number, count: number) {
  return Float64Array.from({ length: count }, (_, n) => Math.sin(TAU * frequency * n / rate));
}

export function readPcm16Wave(buffer: ArrayBuffer) {
  const view = new DataView(buffer);
  const tag = (offset: number) => String.fromCharCode(
    view.getUint8(offset), view.getUint8(offset + 1), view.getUint8(offset + 2), view.getUint8(offset + 3),
  );
  if (view.byteLength < 44 || tag(0) !== "RIFF" || tag(8) !== "WAVE") throw new Error("Нужен файл WAV.");
  let format: { encoding: number; channels: number; rate: number; alignment: number; bits: number } | undefined;
  let data: { offset: number; size: number } | undefined;
  for (let offset = 12; offset + 8 <= view.byteLength;) {
    const size = view.getUint32(offset + 4, true);
    const start = offset + 8;
    if (start + size > view.byteLength) throw new Error("Блок WAV заканчивается за пределами файла.");
    if (tag(offset) === "fmt " && size >= 16) {
      format = { encoding: view.getUint16(start, true), channels: view.getUint16(start + 2, true),
        rate: view.getUint32(start + 4, true), alignment: view.getUint16(start + 12, true),
        bits: view.getUint16(start + 14, true) };
    }
    if (tag(offset) === "data") data = { offset: start, size };
    offset = start + size + size % 2;
  }
  if (!format || !data || format.encoding !== 1 || format.bits !== 16) {
    throw new Error("Поддерживается WAV с целочисленным PCM 16 бит.");
  }
  const { channels, rate, alignment } = format;
  if (channels < 2 || channels > 16 || alignment !== channels * 2 || data.size % alignment !== 0) {
    throw new Error("Нужна синхронная запись из 2–16 целых каналов PCM16.");
  }
  if (rate < 8000 || rate > 96_000) throw new Error("Частота WAV должна быть от 8 до 96 кГц.");
  const count = Math.floor(data.size / alignment);
  if (count < FRAME) throw new Error("Для анализа нужно не менее 1024 отсчётов на канал.");
  const start = data.offset;
  return {
    sampleRate: rate,
    channels: Array.from({ length: channels }, (_, channel) =>
      Float64Array.from({ length: count }, (_, n) =>
        view.getInt16(start + n * alignment + channel * 2, true) / 32768)),
  };
}

export function encodePcm16Wave(channels: Signal[], sampleRate: number) {
  const frames = channels[0].length;
  const alignment = channels.length * 2;
  const size = frames * alignment;
  const buffer = new ArrayBuffer(44 + size);
  const view = new DataView(buffer);
  const tag = (offset: number, value: string) =>
    Array.from(value).forEach((char, i) => view.setUint8(offset + i, char.charCodeAt(0)));
  tag(0, "RIFF");
  view.setUint32(4, 36 + size, true);
  tag(8, "WAVE");
  tag(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels.length, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * alignment, true);
  view.setUint16(32, alignment, true);
  view.setUint16(34, 16, true);
  tag(36, "data");
  view.setUint32(40, size, true);
  const peak = channels.reduce((largest, channel) =>
    channel.reduce((p, value) => Math.max(p, Math.abs(value)), largest), 1);
  for (let n = 0; n < frames; n++) {
    for (let channel = 0; channel < channels.length; channel++) {
      view.setInt16(44 + n * alignment + 2 * channel, Math.round(channels[channel][n] / peak * 32767), true);
    }
  }
  return buffer;
}
