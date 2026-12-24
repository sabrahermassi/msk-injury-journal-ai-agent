import type { InjurySummary } from "./api";
import { sentenceCase } from "./words";

export default function BodyPartsCard({
  title,
  injuries,
  limit,
}: {
  title: string;
  injuries: InjurySummary[];
  limit?: number;
}) {
  const named = injuries
    .filter((injury): injury is InjurySummary & { body_part: string } => injury.body_part !== null)
    .slice(0, limit);
  if (named.length === 0) return null;
  return (
    <section className="card">
      <h2>{title}</h2>
      <ul>
        {named.map((injury) => (
          <li key={injury.body_part}>
            {sentenceCase(injury.body_part)} · {injury.note_count}{" "}
            {injury.note_count === 1 ? "note" : "notes"}
          </li>
        ))}
      </ul>
    </section>
  );
}
