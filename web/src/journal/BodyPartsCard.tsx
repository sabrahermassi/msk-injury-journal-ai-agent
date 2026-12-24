import type { InjurySummary } from "./api";

export default function BodyPartsCard({
  title,
  injuries,
  limit,
}: {
  title: string;
  injuries: InjurySummary[];
  limit?: number;
}) {
  const named = injuries.filter((injury) => injury.body_part !== null).slice(0, limit);
  if (named.length === 0) return null;
  return (
    <section className="card">
      <h2>{title}</h2>
      <ul>
        {named.map((injury) => (
          <li key={injury.body_part}>
            <span className="name">{injury.body_part}</span> · {injury.note_count}{" "}
            {injury.note_count === 1 ? "note" : "notes"}
          </li>
        ))}
      </ul>
    </section>
  );
}
