import { useMemo, useRef, useState } from "react";
import { usePageState } from "@syllabus/sdk";
import {
  encodePcm16Wave, FRAME, geometries, makeScene, PEAK_FLOOR, readPcm16Wave, SAMPLE_RATE, scanAzimuth, wrapError,
} from "./acoustics";
import type { Geometry } from "./acoustics";
import { AzimuthPlot, fmt, Listen, Plot, Slider } from "./instruments";

const names: Record<Geometry, string> = {
  L4: "L4 · линия, 4 канала",
  Q4: "Q4 · квадрат, 4 канала",
  R8: "R8 · кольцо, 8 каналов",
  G9: "G9 · сетка, 9 каналов",
};
const fileLimit = 12 * 1024 * 1024;

export function ArrayLab() {
  const [geometry, setGeometry] = usePageState<Geometry>("array-shape", "G9");
  const [angle, setAngle] = usePageState("source-bearing", 67);
  const [distance, setDistance] = usePageState("source-distance", 1);
  const [snr, setSnr] = usePageState("source-snr", 10);
  const [echo, setEcho] = usePageState("echo-amplitude", 0);
  const [seed, setSeed] = usePageState("noise-seed", 2026);
  const [active, setActive] = usePageState("source-present", true);
  const [spherical, setSpherical] = usePageState("sphere-search", false);
  const [threshold, setThreshold] = usePageState("peak-threshold", PEAK_FLOOR);
  const [recording, setRecording] = useState<(ReturnType<typeof readPcm16Wave> & { name: string }) | null>(null);
  const [fileError, setFileError] = useState("");
  const [offsetMs, setOffsetMs] = useState(0);
  const fileGeneration = useRef(0);
  const count = geometries[geometry].length;
  const synthetic = useMemo(() => recording ? null : makeScene(geometry, { angle, distance, snr, echo, seed, active }),
    [active, angle, distance, echo, geometry, recording, seed, snr]);
  const channels = recording?.channels ?? synthetic;
  const rate = recording?.sampleRate ?? SAMPLE_RATE;
  const limitMs = Math.max(0, Math.floor(((channels?.[0].length ?? FRAME) - FRAME) * 1000 / rate));
  const offset = Math.floor(Math.min(offsetMs, limitMs) * rate / 1000);
  const radius = recording || !spherical ? undefined : distance;
  const result = useMemo(() => channels?.length === count
    ? scanAzimuth(geometry, channels, rate, offset, { radius, peakFloor: threshold }) : null,
    [channels, count, geometry, offset, radius, rate, threshold]);
  const truth = recording || !active ? null : angle;
  const estimate = result?.informative ? result.estimate : null;
  const mirror = result?.informative && result.mirror !== estimate ? result.mirror : null;

  async function accept(file: File) {
    const generation = ++fileGeneration.current;
    setFileError("");
    try {
      if (file.size > fileLimit) throw new Error("Выберите WAV размером до 12 МиБ.");
      const wave = readPcm16Wave(await file.arrayBuffer());
      if (generation !== fileGeneration.current) return;
      if (wave.channels.length !== count) {
        throw new Error("Число дорожек WAV не совпадает с выбранной геометрией. Выберите матрицу и повторите загрузку.");
      }
      setRecording({ ...wave, name: file.name });
      setOffsetMs(0);
    } catch (error) {
      if (generation === fileGeneration.current) {
        setFileError(error instanceof Error ? error.message : "Файл не удалось прочитать.");
      }
    }
  }

  function download() {
    if (!synthetic) return;
    const url = URL.createObjectURL(new Blob([encodePcm16Wave(synthetic, SAMPLE_RATE)], { type: "audio/wav" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = geometry + "-angle" + angle + "-seed" + seed + ".wav";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return <section className="sound-lab" aria-label="Симулятор микрофонной матрицы">
    <div className="sound-lab-head">
      <h3>Карта направлений SRP-PHAT</h3>
      <div className="sound-reading"><span>{mirror !== null ? "Два симметричных угла" : "Оценка азимута"}</span>
        <output aria-label="Оценка азимута">{estimate === null ? "Нет оценки" : estimate + "°" + (mirror === null ? "" : " / " + mirror + "°")}</output>
      </div>
    </div>
    <div className="sound-matrix-plots">
      <AzimuthPlot positions={geometries[geometry]} truth={truth} estimate={estimate} mirror={mirror} />
      {result ? <Plot label="Пространственная карта SRP-PHAT по азимуту" unit="Азимут, °" yUnit="SRP, отн. ед."
        min={0} max={360} series={[result.curve]}
        guides={[
          ...(truth === null ? [] : [{ at: truth, color: "lav" as const, dashed: true }]),
          ...(estimate === null ? [] : [{ at: estimate, color: "green" as const }]),
          ...(mirror === null ? [] : [{ at: mirror, color: "amber" as const, dashed: true }]),
        ]} /> : <p className="sound-note">Для анализа выберите геометрию с {recording?.channels.length} каналами.</p>}
    </div>
    <div className="sound-legend">
      <span className="sound-key green">Максимум карты</span>
      {truth !== null && <span className="sound-key lav dashed">Эталонный азимут</span>}
      {mirror !== null && <span className="sound-key amber dashed">Зеркальный угол</span>}
    </div>
    {result && <div className="sound-metrics">
      {truth !== null && estimate !== null && mirror === null && <span>Ошибка по короткой дуге <b>{fmt(wrapError(estimate, truth))}°</b></span>}
      <span>Величина нормированного пика <b>{fmt(result.peakStrength)}</b></span>
      <span>Отрыв от значения вне ±25° <b>{fmt(result.separation * 100)}%</b></span>
    </div>}
    {result && !result.informative && <p className="sound-note" role="status">
      {result.status === "no_peak" ? "Карта плоская. В этом фрагменте угол определить нельзя." : "Величина пика ниже заданного порога. Угол не выдан."}
    </p>}
    {geometry === "L4" && <p className="sound-note">Линия датчиков не различает зеркальные направления по обе стороны оси x.</p>}
    <div className="sound-controls">
      <label className="sound-control">Геометрия
        <select value={geometry} onChange={(e) => setGeometry(e.target.value as Geometry)}>
          {(Object.keys(names) as Geometry[]).map((name) => <option key={name} value={name}>{names[name]}</option>)}
        </select>
      </label>
      <Slider label="Порог нормированного пика" value={threshold} min={0} max={0.95} step={0.01}
        suffix="" change={setThreshold} />
      {recording ? <>
        <div className="sound-recording">
          <b>{recording.name}</b>
          <span>{recording.channels.length} кан. · {fmt(recording.sampleRate / 1000)} кГц</span>
        </div>
        {limitMs > 0 && <Slider label="Начало фрагмента" value={offsetMs} min={0} max={limitMs}
          suffix="мс" change={setOffsetMs} />}
      </> : <>
        <Slider label="Эталонный азимут" value={angle} min={0} max={359} suffix="°" change={setAngle} />
        <Slider label="Расстояние" value={distance} min={0.25} max={5} step={0.25} suffix="м" change={setDistance} />
        <Slider label="Номинальный SNR" value={snr} min={-20} max={30} suffix="дБ" change={setSnr} />
        <Slider label="Отражение" value={echo} min={0} max={1.4} step={0.05} suffix="" change={setEcho} />
        <div className="sound-switches">
          <label><input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} /> Источник включён</label>
          <label><input type="checkbox" checked={spherical} onChange={(e) => setSpherical(e.target.checked)} /> Поиск по известному радиусу</label>
        </div>
        <div className="sound-seed">
          <button type="button" className="btn sm soft" onClick={() => setSeed(seed + 1)}>Другой шум</button>
          <span>Зерно {seed}</span>
        </div>
      </>}
    </div>
    <div className="sound-actions">
      {channels && <Listen button="Прослушать канал 1" make={() => ({
        channels: [channels[0].slice(offset, offset + Math.ceil(rate * 0.8))], rate,
      })} />}
      {synthetic && <button type="button" className="btn sm soft" onClick={download}>Скачать WAV опыта</button>}
      {recording && <button type="button" className="btn sm soft" onClick={() => {
        fileGeneration.current++;
        setFileError("");
        setRecording(null);
        setOffsetMs(0);
      }}>Вернуться к модели</button>}
    </div>
    <label className="sound-file">
      <span>Открыть многоканальный WAV на устройстве</span>
      <input type="file" accept=".wav,audio/wav,audio/x-wav" onChange={(event) => {
        const file = event.target.files?.[0];
        if (file) void accept(file);
        event.target.value = "";
      }} />
    </label>
    <p className="sound-note">PCM 16 бит, до 12 МиБ. Порядок дорожек должен совпадать с выбранной матрицей. Файл анализируется в этой вкладке.</p>
    {fileError && <p className="sound-error" role="alert">{fileError}</p>}
  </section>;
}
