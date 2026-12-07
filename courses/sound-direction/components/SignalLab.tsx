import { useMemo } from "react";
import { usePageState } from "@syllabus/sdk";
import { foldedFrequency, FRAME, magnitudes, SAMPLE_RATE, sine } from "./acoustics";
import { fmt, Listen, Plot, Slider } from "./instruments";

type Mode = "wave" | "sampling" | "spectrum";

export function SignalLab({ mode = "wave" }: { mode?: Mode }) {
  const [frequency, setFrequency] = usePageState("tone-frequency", mode === "sampling" ? 3000 : mode === "spectrum" ? 1050 : 440);
  const [samplingRate, setSamplingRate] = usePageState("tone-rate", 4000);
  const [hann, setHann] = usePageState("tone-hann", true);
  const [second, setSecond] = usePageState("tone-second", false);
  const rate = mode === "sampling" ? samplingRate : SAMPLE_RATE;
  const alias = foldedFrequency(frequency, rate);
  const spectral = mode === "spectrum";
  const silent = mode === "sampling" && (alias === 0 || alias === rate / 2);
  const useSecond = spectral && second;
  const windowMs = mode === "wave" ? 12 : 3;
  const makeSignal = (rateHz: number, count: number, tone: number, dual: boolean) =>
    sine(tone, rateHz, count).map((y, n) => y + (dual ? 0.5 * Math.sin(2 * Math.PI * 630 * n / rateHz) : 0));

  const data = useMemo(() => {
    if (spectral) {
      const raw = magnitudes(makeSignal(rate, FRAME, frequency, useSecond), hann);
      const ys = raw.slice(0, Math.floor(4000 * FRAME / rate) + 1);
      const peak = Math.max(...ys);
      const index = ys.findIndex((value) => value === peak);
      return {
        series: [{ xs: ys.map((_, k) => k * rate / FRAME), ys: ys.map((y) => peak ? y / peak : 0) }],
        peakHz: index * rate / FRAME,
      };
    }
    const times = Float64Array.from({ length: 361 }, (_, n) => n * windowMs / 360);
    const points = Float64Array.from({ length: Math.floor(windowMs * rate / 1000) + 1 }, (_, n) => 1000 * n / rate);
    return {
      series: [
        { xs: times, ys: times.map((t) => Math.sin(2 * Math.PI * frequency * t / 1000)), color: "green" as const },
        ...(mode === "sampling" ? [{ xs: points, ys: points.map((t) => Math.sin(2 * Math.PI * frequency * t / 1000)), color: "lav" as const, dots: true }] : []),
      ],
      peakHz: 0,
    };
  }, [frequency, hann, mode, rate, spectral, useSecond, windowMs]);

  return <section className="sound-lab" aria-label={spectral ? "Анализ спектра" : "Лаборатория звукового тона"}>
    <div className="sound-lab-head">
      <h3>{spectral ? "Частотный спектр" : mode === "sampling" ? "Тон и его отсчёты" : "Период звуковой волны"}</h3>
      <div className="sound-reading">
        <span>{spectral ? "Максимальный бин" : mode === "sampling" ? "Наблюдаемая частота" : "Период"}</span>
        <output>{spectral ? fmt(data.peakHz) + " Гц" : mode === "sampling" ? fmt(silent ? 0 : alias) + " Гц" : fmt(1000 / frequency) + " мс"}</output>
      </div>
    </div>
    <Plot label={spectral ? "Спектр амплитуд" : "График амплитуды звукового сигнала"} unit={spectral ? "Частота, Гц" : "Время, мс"}
      yUnit={spectral ? "Модуль / максимум" : "Амплитуда"}
      min={0} max={spectral ? 4000 : windowMs} series={data.series} scale={spectral ? [0, 1] : [-1, 1]} />
    {mode === "sampling" && <div className="sound-legend">
      <span className="sound-key green">Исходная волна</span><span className="sound-key lav dotted">Отсчёты</span>
    </div>}
    <div className="sound-controls">
      <Slider label="Частота тона" value={frequency} min={100} max={mode === "sampling" ? 7000 : spectral ? 3000 : 1000}
        step={mode === "sampling" ? 100 : 5} suffix="Гц" change={setFrequency} />
      {mode === "sampling" && <label className="sound-control">Частота дискретизации
        <select value={samplingRate} onChange={(e) => setSamplingRate(Number(e.target.value))}>
          <option value={4000}>4 кГц</option><option value={8000}>8 кГц</option><option value={16000}>16 кГц</option>
        </select>
      </label>}
      {spectral && <div className="sound-switches">
        <label><input type="checkbox" checked={hann} onChange={(e) => setHann(e.target.checked)} /> Окно Ханна</label>
        <label><input type="checkbox" checked={second} onChange={(e) => setSecond(e.target.checked)} /> Второй тон 630 Гц</label>
      </div>}
    </div>
    {silent && <p className="sound-note">При выбранной частоте и нулевой начальной фазе все отсчёты равны нулю.</p>}
    <Listen button={mode === "sampling" ? "Прослушать восстановленный тон" : "Прослушать тон"}
      make={() => ({ channels: [silent ? new Float64Array(SAMPLE_RATE) : makeSignal(SAMPLE_RATE, SAMPLE_RATE, alias, useSecond)], rate: SAMPLE_RATE })} />
  </section>;
}
