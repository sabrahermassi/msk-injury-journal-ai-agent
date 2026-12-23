import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { fetchTimeline, type TimelinePoint } from "./api";
import { messageFor } from "../server-message";
import Failed from "./Failed";

// Project 4.1: severity over time for one body part, from the saved fields. No language model.
// Notes without a date, a severity or a body part can't be placed, so they aren't on the chart.
// `version` goes up each time the Journal is shown or a note is deleted: the chart reloads (0 = not shown yet, nothing loads).

const HEIGHT = 240;
const LEFT = 36; // room for the severity labels
const RIGHT = 16;
const TOP = 12;
const BOTTOM = 28; // room for the date labels
const DAY = 24 * 60 * 60 * 1000;

export default function Timeline({ version }: { version: number }) {
  const [points, setPoints] = useState<TimelinePoint[] | null>(null);
  const [error, setError] = useState("");
  const [chosen, setChosen] = useState(""); // "" = the body part with the most notes
  const [hovered, setHovered] = useState<TimelinePoint | null>(null);
  const [attempt, setAttempt] = useState(0); // "Try again" adds one: the timeline loads again

  useEffect(() => {
    if (version === 0) return; // the page has not been shown yet
    let current = true; // false once a newer request started: a late, older answer is ignored
    fetchTimeline()
      .then((found) => {
        if (!current) return;
        setPoints(found);
        setError("");
      })
      .catch((failure: unknown) => {
        if (current) setError(messageFor(failure, "Could not load the timeline. Are all 3 services running?"));
      });
    return () => {
      current = false;
    };
  }, [version, attempt]);

  function retry() {
    setError("");
    setAttempt((n) => n + 1);
  }

  if (points === null) {
    return (
      <section className="timeline">
        <div className="timeline-top">
          <h2>How you've been feeling</h2>
        </div>
        {error ? <Failed message={error} onRetry={retry} /> : <p className="loading">Loading the timeline…</p>}
      </section>
    );
  }

  // Body parts, the one with the most notes first.
  const counts = new Map<string, number>();
  for (const point of points) counts.set(point.body_part, (counts.get(point.body_part) ?? 0) + 1);
  const parts = [...counts.keys()].sort((a, b) => counts.get(b)! - counts.get(a)! || a.localeCompare(b));
  const part = counts.has(chosen) ? chosen : (parts[0] ?? "");
  const shown = points.filter((point) => point.body_part === part);

  return (
    <section className="timeline">
      <div className="timeline-top">
        <div>
          <h2>How you've been feeling</h2>
          <p className="sub">Severity over time{part ? ` · ${part}` : ""}</p>
        </div>
        {parts.length > 0 && (
          <label>
            <span className="visually-hidden">Body part</span>
            <select value={part} onChange={(event) => setChosen(event.target.value)}>
              {parts.map((name) => (
                <option key={name} value={name}>
                  {name} ({counts.get(name)})
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      {error && <Failed message={error} onRetry={retry} />}
      {shown.length === 0 ? (
        <p className="empty">No notes with a date, a severity and a body part yet.</p>
      ) : (
        <>
          <Chart points={shown} hovered={hovered} onHover={setHovered} />
          <details className="timeline-table">
            <summary>Show as a table</summary>
            <table>
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Severity</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((point) => (
                  <tr key={point.note_id}>
                    <td>{point.note_date}</td>
                    <td>{point.severity}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </>
      )}
    </section>
  );
}

function Chart({
  points,
  hovered,
  onHover,
}: {
  points: TimelinePoint[];
  hovered: TimelinePoint | null;
  onHover: (point: TimelinePoint | null) => void;
}) {
  // Drawn at its real width, so the labels stay readable on a phone. Measured before the first paint
  // (no jump from a guessed width), and a hidden page (width 0) keeps the last width.
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(700);
  useLayoutEffect(() => {
    const element = box.current;
    if (!element) return;
    if (element.clientWidth > 0) setWidth(Math.max(240, element.clientWidth));
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width > 0) setWidth(Math.max(240, entry.contentRect.width));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const times = points.map((point) => Date.parse(point.note_date));
  const first = Math.min(...times);
  const last = Math.max(...times);
  const span = Math.max(last - first, DAY); // one day at least, so one note sits in the middle
  const x = (time: number) =>
    first === last ? (LEFT + width - RIGHT) / 2 : LEFT + ((time - first) / span) * (width - LEFT - RIGHT);
  const y = (severity: number) => TOP + ((10 - severity) / 10) * (HEIGHT - TOP - BOTTOM);
  const line = points.map((point, i) => `${x(times[i])},${y(point.severity)}`).join(" ");
  const tip = hovered && points.includes(hovered) ? hovered : null;

  return (
    <div className="chart" ref={box}>
      <svg viewBox={`0 0 ${width} ${HEIGHT}`} role="img" aria-label="Severity over time">
        {[0, 2, 4, 6, 8, 10].map((level) => (
          <g key={level}>
            <line className="grid" x1={LEFT} x2={width - RIGHT} y1={y(level)} y2={y(level)} />
            <text className="axis" x={LEFT - 8} y={y(level) + 4} textAnchor="end">
              {level}
            </text>
          </g>
        ))}
        <text className="axis" x={x(first)} y={HEIGHT - 8} textAnchor={first === last ? "middle" : "start"}>
          {points[0].note_date}
        </text>
        {first !== last && (
          <text className="axis" x={x(last)} y={HEIGHT - 8} textAnchor="end">
            {points[points.length - 1].note_date}
          </text>
        )}
        {tip && (
          <line
            className="crosshair"
            x1={x(Date.parse(tip.note_date))}
            x2={x(Date.parse(tip.note_date))}
            y1={TOP}
            y2={HEIGHT - BOTTOM}
          />
        )}
        <polyline className="series" points={line} />
        {points.map((point, i) => (
          <g key={point.note_id}>
            <circle className={point === tip ? "dot active" : "dot"} cx={x(times[i])} cy={y(point.severity)} r={5} />
            {/* a bigger, invisible target: easier to hover than the dot */}
            <circle
              className="hit"
              cx={x(times[i])}
              cy={y(point.severity)}
              r={14}
              tabIndex={0}
              aria-label={`${point.note_date}: severity ${point.severity}`}
              onMouseEnter={() => onHover(point)}
              onMouseLeave={() => onHover(null)}
              onFocus={() => onHover(point)}
              onBlur={() => onHover(null)}
            />
          </g>
        ))}
      </svg>
      {tip && (
        <div
          className="tooltip"
          style={{
            left: `${(x(Date.parse(tip.note_date)) / width) * 100}%`,
            top: `${(y(tip.severity) / HEIGHT) * 100}%`,
          }}
        >
          <strong>{tip.severity}/10</strong> · {tip.note_date}
        </div>
      )}
    </div>
  );
}
