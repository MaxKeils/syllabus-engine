import { useMemo, useState } from "react";
import clip1 from "../resources/locata-audio/dicit-1.wav?url";
import clip2 from "../resources/locata-audio/dicit-2.wav?url";
import clip3 from "../resources/locata-audio/dicit-3.wav?url";
import clip4 from "../resources/locata-audio/dicit-4.wav?url";
import geometry from "../resources/locata-audio/geometry.csv?raw";
import truth from "../resources/locata-audio/truth.csv?raw";
import { FRAME, PEAK_FLOOR, readPcm16Wave, scanPositions } from "./acoustics";
import type { Point } from "./acoustics";
import { AzimuthPlot, fmt, Listen, Plot, Slider } from "./instruments";

const clips = [clip1, clip2, clip3, clip4];
const attribution = new URL("../resources/locata-audio/attribution.md", import.meta.url).href;
const positions = geometry.trim().split(/\r?\n/).slice(1).map((line): Point => {
  const [, x, y] = line.split(",").map(Number);
  return [x, y];
});
const references = truth.trim().split(/\r?\n/).slice(1).map((line) => {
  const [, , degrees, active] = line.split(",");
  return active === "1" ? Number(degrees) : null;
});

export function LocataLab() {
  const [clip, setClip] = useState(0);
  const [channel, setChannel] = useState(0);
  const [offsetMs, setOffsetMs] = useState(0);
  const [threshold, setThreshold] = useState(PEAK_FLOOR);
  const [showTruth, setShowTruth] = useState(false);
  const [wave, setWave] = useState<ReturnType<typeof readPcm16Wave>>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function openClip(index: number) {
    setClip(index);
    setLoading(true);
    setWave(undefined);
    setError("");
    setOffsetMs(0);
    setShowTruth(false);
    try {
      const response = await fetch(clips[index]);
      if (!response.ok) throw new Error("Запись недоступна. Повторите загрузку фрагмента.");
      const decoded = readPcm16Wave(await response.arrayBuffer());
      if (decoded.channels.length !== positions.length) throw new Error("Дорожки записи не совпадают с геометрией.");
      setWave(decoded);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Запись недоступна.");
    } finally {
      setLoading(false);
    }
  }

  const result = useMemo(() => wave && scanPositions(positions, wave.channels, wave.sampleRate,
    Math.floor(offsetMs * wave.sampleRate / 1000), { peakFloor: threshold }), [offsetMs, threshold, wave]);
  const reference = references[clip];
  const estimate = result?.informative ? result.estimate : null;
  const mirror = result?.informative ? result.mirror : null;

  return <section className="sound-lab" aria-label="Анализ реальных записей LOCATA">
    <div className="sound-lab-head">
      <h3>Записи LOCATA DICIT</h3>
      {result && <div className="sound-reading">
        <span>Гипотезы SRP-PHAT</span>
        <output aria-label="Гипотезы LOCATA">{estimate === null ? "Нет оценки" :
          [estimate, mirror].filter((value) => value !== null).sort((a, b) => a - b).map((value) => `${fmt(value)}°`).join(" / ")}</output>
      </div>}
    </div>
    <div className="sound-actions">
      <label className="sound-control">Фрагмент LOCATA
        <select value={clip} disabled={loading} onChange={(event) => void openClip(Number(event.target.value))}>
          {clips.map((url, i) => <option value={i} key={url}>Фрагмент {i + 1}</option>)}
        </select>
      </label>
      {!wave && <button type="button" className="btn sm" disabled={loading} onClick={() => void openClip(clip)}>
        {loading ? "Загрузка записи…" : "Загрузить запись"}
      </button>}
    </div>
    {error && <p className="sound-error" role="alert">{error}</p>}
    {wave && result && <>
      <div className="sound-matrix-plots">
        <AzimuthPlot positions={positions} truth={showTruth ? reference : null} estimate={estimate} mirror={mirror} />
        <Plot label="Карта SRP-PHAT записи LOCATA" unit="Азимут, °" yUnit="SRP, отн. ед."
          min={0} max={360} series={[result.curve]} />
      </div>
      <div className="sound-controls">
        <Slider label="Начало фрагмента LOCATA" value={offsetMs} min={0}
          max={Math.floor((wave.channels[0].length - FRAME) * 1000 / wave.sampleRate)}
          suffix="мс" change={setOffsetMs} />
        <Slider label="Порог LOCATA" value={threshold} min={0} max={0.95} step={0.01} suffix="" change={setThreshold} />
        <label className="sound-control">Дорожка для прослушивания
          <select value={channel} onChange={(event) => setChannel(Number(event.target.value))}>
            {positions.map((_, i) => <option key={i} value={i}>Канал {i + 1}</option>)}
          </select>
        </label>
      </div>
      <p className="sound-note">Величина нормированного пика <b>{fmt(result.peakStrength)}</b></p>
      <div className="sound-actions">
        <Listen key={`${clip}-${channel}`} button="Прослушать дорожку" make={() => ({
          channels: [wave.channels[channel].map((sample) => sample * 12)], rate: wave.sampleRate,
        })} />
        <button type="button" className="btn sm soft" aria-expanded={showTruth}
          onClick={() => setShowTruth(!showTruth)}>{showTruth ? "Скрыть эталон" : "Показать эталон"}</button>
        {showTruth && <output aria-label="Эталон LOCATA">{reference === null ?
          "По VAD речь отсутствует" : `Эталон ${fmt(reference)}° по оптическим координатам`}</output>}
      </div>
    </>}
    <p className="sound-note">Фрагменты из одной сессии. При прослушивании дорожки усилены одинаково. <a href={attribution} download="locata-attribution.md">Источник и лицензия</a>.</p>
  </section>;
}
