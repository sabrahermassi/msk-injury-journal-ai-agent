"""Comparison UI: pick two configurations and see, question by question, what changed.

It only reads saved results (eval/rag_evals/results/*.json: ids and numbers) and the golden questions.
No database, no model, no notes: safe to put online as the live demo.

Run: uv run streamlit run app/rag_evals/ui.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # Streamlit runs this file as a script

import pandas as pd
import streamlit as st

from app.rag_evals import comparison

CHANGE_LABELS = {
    "fixed": "✅ fixed",
    "broke": "❌ broke",
    "ranked higher": "⬆ higher",
    "ranked lower": "⬇ lower",
    "same": "same",
}



def shown_rank(position: int | None) -> str:
    return "miss" if position is None else str(position)


st.set_page_config(page_title="RAG evals: compare", layout="wide")
st.title("Compare two search configurations")
st.caption("80 golden questions over 20 test notes. A question is a hit when a right passage is in the top 5.")

if comparison.CHART_PATH.exists():
    with st.expander("All modes at a glance (results chart)"):
        st.image(str(comparison.CHART_PATH))

configs = comparison.load_configs(comparison.RESULTS_DIR)
if len(configs) < 2:
    st.info(
        "Not enough results yet. Save at least two modes first, for example:\n\n"
        "`uv run --env-file .env.eval python -m app.rag_evals.compare --modes bm25 vector --save baselines`"
    )
    st.stop()

labels = list(configs)
left, right = st.columns(2)
label_a = left.selectbox("Configuration A", labels, index=0)
label_b = right.selectbox("Configuration B", labels, index=min(1, len(labels) - 1))
a, b = configs[label_a], configs[label_b]

# Headline numbers, with B's difference from A.
for column, label, result, other in ((left, label_a, a, None), (right, label_b, b, a)):
    column.subheader(label)
    m1, m2, m3, m4 = column.columns(4)
    m1.metric("Hit@5", f"{result.hit_rate:.0%}", None if other is None else f"{result.hit_rate - other.hit_rate:+.0%}")
    m2.metric("Recall@5", f"{result.recall:.0%}", None if other is None else f"{result.recall - other.recall:+.0%}")
    m3.metric("MRR", f"{result.mrr:.2f}", None if other is None else f"{result.mrr - other.mrr:+.2f}")
    m4.metric(
        "Avg ms", f"{result.avg_ms:.0f}", None if other is None else f"{result.avg_ms - other.avg_ms:+.0f}",
        delta_color="inverse",
    )

rows = comparison.per_question(a, b, comparison.load_questions())
counts = comparison.count_changes(rows)
st.markdown(
    f"**From A to B:** {counts['fixed']} fixed · {counts['broke']} broke · "
    f"{counts['ranked higher']} ranked higher · {counts['ranked lower']} ranked lower · {counts['same']} same"
)

f1, f2 = st.columns([1, 2])
only_changes = f1.toggle("Only questions that changed", value=True)
kinds = f2.multiselect("Kinds", ["keyword", "paraphrase", "multi", "filtered"], default=[])

table = pd.DataFrame(
    [
        {
            "id": r.case_id, "kind": r.kind, "question": r.question,
            "A rank": shown_rank(r.a_rank), "B rank": shown_rank(r.b_rank), "change": CHANGE_LABELS[r.change],
            "A ms": r.a_ms, "B ms": r.b_ms,
        }
        for r in rows
        if (not only_changes or r.change != "same") and (not kinds or r.kind in kinds)
    ],
    columns=["id", "kind", "question", "A rank", "B rank", "change", "A ms", "B ms"],
)
st.dataframe(
    table,
    hide_index=True,
    column_config={
        "A rank": st.column_config.TextColumn(help="Position of the first right chunk in the top 5"),
        "B rank": st.column_config.TextColumn(help="Position of the first right chunk in the top 5"),
        "A ms": st.column_config.NumberColumn(format="%.0f"),
        "B ms": st.column_config.NumberColumn(format="%.0f"),
    },
)
st.caption(f"{len(table)} of {len(rows)} questions shown.")
