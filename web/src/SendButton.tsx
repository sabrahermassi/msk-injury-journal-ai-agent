// The arrow that sends what is in a box, or a square that stops it. label is its name for a screen reader: it shows no words.
export default function SendButton({ label, disabled, idle, onStop }: { label: string; disabled?: boolean; idle?: boolean; onStop?: () => void }) {
  // Its own key: the arrow taking its place must not receive the click that stopped.
  if (onStop)
    return (
      <button key="stop" type="button" className="send" aria-label="Stop" title="Stop" onClick={onStop}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="7" y="7" width="10" height="10" rx="2" />
        </svg>
      </button>
    );
  return (
    <button key="send" type="submit" className={idle ? "send idle" : "send"} aria-label={label} title={label} disabled={disabled}>
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 19V5M6 11l6-6 6 6" />
      </svg>
    </button>
  );
}
