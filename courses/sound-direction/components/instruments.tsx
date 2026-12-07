import { useEffect, useRef, useState } from "react";
import type { Curve, Point, Signal } from "./acoustics";

const ru = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
export const fmt = (value: number) => ru.format(Object.is(value, -0) ? 0 : value);

type Tokens = { paper: string; line: string; ink: string; green: string; lav: string; amber: string };

function useCanvas(draw: (ctx: CanvasRenderingContext2D, width: number, height: number, colors: Tokens) => void) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    function paint() {
      if (!canvas || !ctx) return;
      const { width, height } = canvas.getBoundingClientRect();
      if (width < 1 || height < 1) return;
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      const style = getComputedStyle(canvas);
      const token = (name: string) => style.getPropertyValue(name).trim();
      draw(ctx, width, height, {
        paper: token("--paper"), line: token("--line-2"), ink: token("--ink-2"),
        green: token("--green"), lav: token("--lav"), amber: token("--warn"),
      });
    }
    const resize = new ResizeObserver(paint);
    const theme = new MutationObserver(paint);
    resize.observe(canvas);
    theme.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class"] });
    paint();
    return () => { resize.disconnect(); theme.disconnect(); };
  }, [draw]);
  return ref;
}

type Series = Curve & { color?: "green" | "lav" | "ink"; dots?: boolean; dash?: boolean };
type Guide = { at: number; color: "green" | "lav" | "amber"; dashed?: boolean };

export function Plot({ label, unit, yUnit, min, max, series, guides = [], scale }: {
  label: string; unit: string; yUnit: string; min: number; max: number;
  series: Series[]; guides?: Guide[]; scale?: [number, number];
}) {
  const ref = useCanvas((ctx, width, height, colors) => {
    const left = 54;
    const right = width - 19;
    const top = 20;
    const bottom = height - 41;
    let low = scale?.[0] ?? Math.min(...series.flatMap(({ ys }) => Array.from(ys)));
    let high = scale?.[1] ?? Math.max(...series.flatMap(({ ys }) => Array.from(ys)));
    if (high - low < 1e-9) { low -= 1; high += 1; }
    const x = (value: number) => left + (value - min) / (max - min) * (right - left);
    const y = (value: number) => bottom - (value - low) / (high - low) * (bottom - top);
    ctx.font = "11px system-ui, sans-serif";
    ctx.fillStyle = colors.paper;
    ctx.fillRect(0, 0, width, height);
    const grid = (x1: number, y1: number, x2: number, y2: number) => {
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    };
    ctx.strokeStyle = colors.line;
    ctx.fillStyle = colors.ink;
    ctx.lineWidth = 0.7;
    for (let k = 0; k <= 4; k++) {
      const value = low + (high - low) * k / 4;
      const position = y(value);
      grid(left, position, right, position);
      ctx.textAlign = "right";
      ctx.fillText(fmt(value), left - 7, position + 4);
    }
    const tickCount = width > 490 ? 6 : 4;
    for (let k = 0; k <= tickCount; k++) {
      const value = min + (max - min) * k / tickCount;
      const position = x(value);
      grid(position, top, position, bottom);
      ctx.textAlign = "center";
      ctx.fillText(fmt(value), position, bottom + 16);
    }
    ctx.textAlign = "right";
    ctx.fillText(unit, right, height - 8);
    ctx.textAlign = "left";
    ctx.fillText(yUnit, 8, 12);
    ctx.save();
    ctx.beginPath();
    ctx.rect(left - 3, top - 3, right - left + 6, bottom - top + 6);
    ctx.clip();
    for (const guide of guides) {
      if (guide.at < min || guide.at > max) continue;
      ctx.strokeStyle = colors[guide.color];
      ctx.lineWidth = 1.5;
      ctx.setLineDash(guide.dashed ? [5, 4] : []);
      grid(x(guide.at), top, x(guide.at), bottom);
    }
    for (const line of series) {
      ctx.strokeStyle = ctx.fillStyle = colors[line.color ?? "green"];
      ctx.setLineDash(line.dash ? [6, 4] : []);
      ctx.lineWidth = 1.8;
      let begun = false;
      ctx.beginPath();
      line.xs.forEach((value, i) => {
        if (value < min || value > max) return;
        const cx = x(value);
        const cy = y(line.ys[i]);
        if (line.dots) {
          ctx.moveTo(cx + 2.5, cy);
          ctx.arc(cx, cy, 2.5, 0, 2 * Math.PI);
        } else if (begun) ctx.lineTo(cx, cy);
        else { ctx.moveTo(cx, cy); begun = true; }
      });
      if (line.dots) ctx.fill();
      else ctx.stroke();
    }
    ctx.restore();
  });
  return <canvas className="sound-plot" ref={ref} role="img" aria-label={label}>{label}</canvas>;
}

export function AzimuthPlot({ positions, truth, estimate, mirror }: {
  positions: readonly Point[]; truth: number | null; estimate: number | null; mirror: number | null;
}) {
  const ref = useCanvas((ctx, width, height, colors) => {
    ctx.fillStyle = colors.paper;
    ctx.fillRect(0, 0, width, height);
    const cx = width / 2;
    const cy = height / 2;
    const radius = Math.min(width, height) / 2 - 23;
    ctx.font = "11px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.strokeStyle = colors.line;
    ctx.fillStyle = colors.ink;
    const centerTo = (angle: number, ratio: number) => {
      const rad = angle * Math.PI / 180;
      return [cx + Math.cos(rad) * radius * ratio, cy - Math.sin(rad) * radius * ratio] as const;
    };
    for (const ring of [0.5, 1]) {
      ctx.beginPath();
      ctx.arc(cx, cy, radius * ring, 0, Math.PI * 2);
      ctx.stroke();
    }
    for (const degree of [0, 90, 180, 270]) {
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(...centerTo(degree, 1));
      ctx.stroke();
      const textPoint = centerTo(degree, 1.15);
      ctx.fillText(degree + "°", ...textPoint);
    }
    function direction(angle: number | null, color: string, dashed = false) {
      if (angle === null) return;
      ctx.save();
      ctx.strokeStyle = ctx.fillStyle = color;
      ctx.lineWidth = dashed ? 2 : 2.8;
      ctx.setLineDash(dashed ? [5, 4] : []);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(...centerTo(angle, dashed ? 0.74 : 0.94));
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(...centerTo(angle, dashed ? 0.74 : 0.94), 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
    direction(estimate, colors.green);
    direction(truth, colors.lav, true);
    direction(mirror, colors.amber, true);
    ctx.fillStyle = colors.ink;
    for (const [x, y] of positions) {
      ctx.beginPath();
      ctx.arc(cx + x * radius * 8, cy - y * radius * 8, 3, 0, Math.PI * 2);
      ctx.fill();
    }
  });
  const label = "Положение микрофонов и направления" +
    (truth === null ? "" : ", эталон " + truth + "°") +
    (estimate === null ? "" : ", максимум " + estimate + "°") +
    (mirror === null ? "" : ", зеркальный угол " + mirror + "°");
  return <canvas className="sound-azimuth" ref={ref} role="img" aria-label={label}>{label}</canvas>;
}

/** Playback is user-triggered and uses a fixed safe digital gain and short fades. */
export function Listen({ make, button = "Прослушать" }: {
  make: () => { channels: Signal[]; rate: number }; button?: string;
}) {
  const context = useRef<AudioContext | null>(null);
  const node = useRef<AudioBufferSourceNode | null>(null);
  const alive = useRef(false);
  const [status, setStatus] = useState<"ready" | "loading" | "playing" | "failed">("ready");
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (node.current) {
        node.current.onended = null;
        node.current.stop();
        node.current = null;
      }
      if (context.current) void context.current.close().catch(() => undefined);
      context.current = null;
    };
  }, []);
  async function play() {
    if (node.current) {
      node.current.stop();
      return;
    }
    setStatus("loading");
    try {
      const ctx = context.current ?? new AudioContext();
      context.current = ctx;
      await ctx.resume();
      if (!alive.current || context.current !== ctx) return;
      const { channels, rate } = make();
      const samples = channels[0].length;
      const buffer = ctx.createBuffer(channels.length, samples, rate);
      const fade = Math.max(1, Math.floor(rate * 0.018));
      const peak = channels.reduce((largest, channel) =>
        channel.reduce((p, value) => Math.max(p, Math.abs(value)), largest), 1);
      channels.forEach((channel, index) => {
        const target = buffer.getChannelData(index);
        channel.forEach((value, n) => {
          const gain = 0.14 * Math.max(0, Math.min(n / fade, (samples - n - 1) / fade, 1));
          target[n] = value / peak * gain;
        });
      });
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(ctx.destination);
      node.current = source;
      source.onended = () => {
        if (node.current === source) node.current = null;
        if (alive.current) setStatus("ready");
      };
      source.start();
      setStatus("playing");
    } catch {
      if (alive.current) setStatus("failed");
    }
  }
  return <div className="sound-listen">
    <button type="button" className="btn sm" disabled={status === "loading"} onClick={() => void play()}>
      {status === "playing" ? "Остановить" : button}
    </button>
    <span role="status">{status === "playing" ? "Воспроизведение" : status === "failed" ? "Звук недоступен в этом браузере" : ""}</span>
  </div>;
}

export function Slider({ label, value, min, max, step = 1, suffix, change }: {
  label: string; value: number; min: number; max: number; step?: number; suffix: string;
  change: (value: number) => void;
}) {
  return <label className="sound-control">
    <span>{label}<b>{fmt(value)} {suffix}</b></span>
    <input type="range" aria-label={label} aria-valuetext={fmt(value) + " " + suffix}
      min={min} max={max} step={step} value={value} onChange={(event) => change(Number(event.target.value))} />
  </label>;
}
