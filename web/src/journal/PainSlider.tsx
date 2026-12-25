import type { CSSProperties } from "react";
import { painClass } from "./words";
import "./PainSlider.css";

// A pain level from 1 to 10; the far left is 0, for none chosen.
export default function PainSlider({
  label,
  name,
  value,
  words,
  onChange,
}: {
  label: string; // before the chosen level
  name: string; // the slider's own name, for a screen reader
  value: number;
  words: string; // the chosen level, in words
  onChange: (level: number) => void;
}) {
  return (
    <label className="filter pain-filter" data-band={value ? painClass(value) : undefined}>
      <span>
        {label}: <b>{words}</b>
      </span>
      <span className="pain-track">
        <input
          type="range"
          aria-label={name}
          aria-valuetext={words}
          min={0}
          max={10}
          value={value}
          style={{ "--at": `${value * 10}%` } as CSSProperties}
          onChange={(event) => onChange(Number(event.target.value))}
        />
      </span>
    </label>
  );
}
