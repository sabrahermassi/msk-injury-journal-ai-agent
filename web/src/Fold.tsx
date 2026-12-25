import { useEffect, useRef, useState, type ReactNode } from "react";

// Something that opens in place: the room for it grows and shrinks, so what is around it slides instead of jumping.
// `reveal` scrolls to it, or to its marked words, once it is open.
export default function Fold({ open, reveal = false, children }: { open: boolean; reveal?: boolean; children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const [kept, setKept] = useState<ReactNode>(null); // still shown while it closes
  if (open && kept !== children) setKept(children);
  const [moves, setMoves] = useState(!open); // one that was open from the start does not slide in
  if (!open && !moves) setMoves(true);
  const [opening, setOpening] = useState(0); // a new child each time, so one reopened while closing starts clean
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setOpening(opening + 1);
  }

  useEffect(() => {
    const moving = box.current?.getAnimations() ?? []; // none with reduced motion
    let current = true; // false once it is opened or closed again
    void Promise.allSettled(moving.map((one) => one.finished)).then(() => {
      if (!current) return;
      if (!open) return setKept(null);
      setMoves(false); // or it would slide in again each time its page is shown
      if (reveal) (box.current?.querySelector("mark") ?? box.current)?.scrollIntoView({ block: "nearest", behavior: moving.length ? "smooth" : "auto" });
    });
    return () => {
      current = false;
    };
  }, [open, reveal]);

  if (!open && kept === null) return null;
  return (
    <div className={["fold", moves && "moves", !open && "closing"].filter(Boolean).join(" ")} inert={!open} ref={box}>
      <div key={opening}>{open ? children : kept}</div>
    </div>
  );
}
