import Icon from "../Icon";
import type { SectionId } from "./sheet";

const PATHS = {
  started: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM3 10h18M8 3v4M16 3v4",
  where: "M12 21s7-6 7-11a7 7 0 0 0-14 0c0 5 7 11 7 11ZM12 7.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Z",
  gone: "M3 12h4l3-8 4 16 3-8h4",
  tried: "M5 3v6a5 5 0 0 0 10 0V3M10 14v2a5 5 0 0 0 10 0v-3M20 9a2 2 0 1 0 0 4 2 2 0 0 0 0-4Z",
  helped: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM8 12l3 3 5-6",
  not_helped: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM9 9l6 6M15 9l-6 6",
  tests: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM12 8v8M8 12h8",
  medicines: "M10.5 3.5a5 5 0 0 1 7 7l-7 7a5 5 0 0 1-7-7ZM7 7l7 7",
  now: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM12 7v5l3 2",
  info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM12 11v5M12 8h.01",
  body: "M12 2.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5ZM6 21v-9a3 3 0 0 1 3-3h6a3 3 0 0 1 3 3v9M10 21v-6h4v6",
  pain: "M4 18a9 9 0 1 1 16 0M12 15l4-5",
  entries: "M8 4h8a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 4V3h6v1M9 11h6M9 15h6",
  print: "M7 9V3h10v6M7 17H4v-6h16v6h-3M7 14h10v7H7Z",
} satisfies Record<SectionId, string> & Record<string, string>;

export default function SummaryIcon({ name }: { name: keyof typeof PATHS }) {
  return (
    <Icon>
      <path d={PATHS[name]} />
    </Icon>
  );
}
