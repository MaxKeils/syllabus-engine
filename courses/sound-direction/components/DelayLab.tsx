import { useMemo } from "react";
import { usePageState } from "@syllabus/sdk";
import { maxIndex, randomSequence, SAMPLE_RATE, timeCorrelation } from "./acoustics";
import { fmt, Listen, Plot, Slider } from "./instruments";

const RATE = 4000;
const LENGTH = 160;
const MAX_LAG = 22;

export function DelayLab() {
  const [lag, setLag] = usePageState("known-lag", 8);
  const [noise, setNoise] = usePageState("lag-noise", 0);
  const [waveform, setWaveform] = usePageState<"pulse" | "tone">("lag-waveform", "pulse");
  const result = useMemo(() => {
    const random = randomSequence(6542);
    const clean = (n: number) => {
      const position = n - 76;
      if (waveform === "tone") return Math.sin(2 * Math.PI * position / 10);
      return Math.exp(-((position / 10) ** 2)) *
        (0.65 * Math.cos(position * 0.65) + 0.35 * Math.cos(position * 1.45));
    };
    const build = (shift: number) => Float64Array.from({ length: LENGTH }, (_, n) =>
      clean(n - shift) + noise * (2 * random() - 1));
    const first = build(lag);
    const second = build(0);
    const curve = timeCorrelation(first, second, MAX_LAG);
    return { first, second, curve, found: curve.xs[maxIndex(curve.ys)] };
  }, [lag, noise, waveform]);
  const times = Float64Array.from({ length: LENGTH }, (_, i) => i * 1000 / RATE);
  function stereo() {
    // Stretch time fourfold and repeat the pulse to make the pedagogical cue audible.
    const make = (track: Float64Array) => Float64Array.from({ length: SAMPLE_RATE }, (_, i) => {
      const position = i % 5000;
      const index = Math.floor(position / 16);
      return index < LENGTH ? track[index] * Math.min(index / 8, (LENGTH - index - 1) / 8, 1) : 0;
    });
    return { rate: SAMPLE_RATE, channels: [make(result.first), make(result.second)] };
  }
  return <section className="sound-lab" aria-label="Измерение задержки двух каналов">
    <div className="sound-lab-head">
      <h3>Межканальная задержка</h3>
      <div className="sound-reading"><span>Лаг по корреляции</span>
        <output>{fmt(result.found)} отсч. / {fmt(result.found * 1000 / RATE)} мс</output>
      </div>
    </div>
    <Plot label="Сигналы первого и второго канала" unit="Время, мс" yUnit="Амплитуда" min={0} max={40}
      series={[{ xs: times, ys: result.first }, { xs: times, ys: result.second, color: "lav", dash: true }]} />
    <div className="sound-legend">
      <span className="sound-key green">Канал i</span><span className="sound-key lav dashed">Канал j</span>
    </div>
    <Plot label="Нормированная взаимная корреляция по лагам" unit="Лаг, отсч." yUnit="Корреляция" min={-MAX_LAG} max={MAX_LAG}
      series={[result.curve]} scale={[-1, 1]}
      guides={[{ at: lag, color: "lav", dashed: true }, { at: result.found, color: "green" }]} />
    <div className="sound-legend">
      <span className="sound-key lav dashed">Заданный лаг</span><span className="sound-key green">Найденный максимум</span>
    </div>
    <div className="sound-controls">
      <Slider label="Заданный лаг" value={lag} min={-16} max={16} suffix="отсч." change={setLag} />
      <Slider label="Амплитуда шума" value={noise} min={0} max={1} step={0.05} suffix="" change={setNoise} />
      <label className="sound-control">Тестовый сигнал
        <select value={waveform} onChange={(e) => setWaveform(e.target.value as typeof waveform)}>
          <option value="pulse">Широкополосный импульс</option><option value="tone">Чистый тон</option>
        </select>
      </label>
    </div>
    <Listen button="Прослушать замедленную пару" make={stereo} />
  </section>;
}
