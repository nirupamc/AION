"use client";

import { useEffect, useRef } from "react";

type AsciiFieldProps = {
  active?: boolean;
  connecting?: boolean;
};

const MIN_CODE = 33;
const CODE_RANGE = 94;
const FRAME_MS = 40; // 25 FPS ceiling

export function AsciiField({ active = false, connecting = false }: AsciiFieldProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const textRef = useRef<HTMLPreElement>(null);

  useEffect(() => {
    const container = containerRef.current;
    const target = textRef.current;
    if (!container || !target) return;

    const reducedQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    let reducedMotion = reducedQuery.matches;
    let frameId = 0;
    let lastFrame = 0;
    let time = 0;
    let columns = 48;
    let rows = 24;

    const measure = () => {
      const rect = container.getBoundingClientRect();
      const styles = window.getComputedStyle(target);
      const fontSize = Number.parseFloat(styles.fontSize) || 10;
      const letterSpacing = Number.parseFloat(styles.letterSpacing) || 0;
      const lineHeight = Number.parseFloat(styles.lineHeight) || fontSize * 1.2;
      const characterWidth = fontSize * 0.61 + letterSpacing;

      // Render enough cells to cover the full-bleed container, with a small
      // overscan so resize rounding never exposes an empty edge.
      columns = Math.max(22, Math.min(320, Math.ceil(rect.width / characterWidth) + 2));
      rows = Math.max(14, Math.min(160, Math.ceil(rect.height / lineHeight) + 2));
    };

    const render = () => {
      const cx = columns * 0.52;
      const cy = rows * 0.47;
      const lines: string[] = [];
      for (let y = 0; y < rows; y += 1) {
        let line = "";
        for (let x = 0; x < columns; x += 1) {
          const wave = Math.cos((x - cx) / 8 + time) + Math.sin((y - cy) / 8 - time * 0.72);
          const ripple = Math.sin(Math.hypot(x - cx, y - cy) / 5.5 - time * 0.55) * 0.42;
          const normalized = Math.max(0, Math.min(0.999, (wave + ripple + 2.42) / 4.84));
          line += String.fromCharCode(MIN_CODE + Math.floor(normalized * CODE_RANGE));
        }
        lines.push(line);
      }
      target.textContent = lines.join("\n");
    };

    const animate = (timestamp: number) => {
      if (document.hidden || reducedMotion) return;
      if (timestamp - lastFrame >= FRAME_MS) {
        const speed = connecting ? 0.068 : active ? 0.046 : 0.032;
        time += speed;
        render();
        lastFrame = timestamp;
      }
      frameId = window.requestAnimationFrame(animate);
    };

    const start = () => {
      window.cancelAnimationFrame(frameId);
      measure();
      render();
      if (!document.hidden && !reducedMotion) frameId = window.requestAnimationFrame(animate);
    };
    const onVisibility = () => {
      if (document.hidden) window.cancelAnimationFrame(frameId);
      else start();
    };
    const onMotionChange = (event: MediaQueryListEvent) => {
      reducedMotion = event.matches;
      start();
    };

    const observer = new ResizeObserver(start);
    observer.observe(container);
    document.addEventListener("visibilitychange", onVisibility);
    reducedQuery.addEventListener("change", onMotionChange);
    start();

    return () => {
      window.cancelAnimationFrame(frameId);
      observer.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
      reducedQuery.removeEventListener("change", onMotionChange);
    };
  }, [active, connecting]);

  return (
    <div
      ref={containerRef}
      aria-hidden="true"
      className={`aion-ascii-field ${active ? "is-active" : ""} ${connecting ? "is-connecting" : ""}`}
    >
      <pre ref={textRef} className="aion-ascii-text" />
    </div>
  );
}
