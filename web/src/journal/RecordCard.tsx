import Failed from "./Failed";
import type { InjurySummary } from "./api";

export default function RecordCard({
  injuries,
  error,
  retry,
}: {
  injuries: InjurySummary[] | null; // null = not loaded yet
  error?: string;
  retry?: () => void;
}) {
  if (error && retry) return <Failed message={error} onRetry={retry} />;
  if (injuries === null) return null;
  const counts = [
    { label: "notes", count: injuries.reduce((sum, injury) => sum + injury.note_count, 0) },
    { label: "body parts", count: injuries.filter((injury) => injury.body_part !== null).length },
    { label: "PDFs", count: injuries.reduce((sum, injury) => sum + injury.documents.length, 0) },
  ];
  return (
    <section className="card">
      <h2>Your record</h2>
      <dl className="record">
        {counts.map(({ label, count }) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{count}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
