"""How long should a PDF chunk be, how much should chunks overlap, and does nomic-embed-text still win on documents?

Every setting (a max length and an overlap) cuts the same readable fake PDFs, and every embedding model searches them with
the questions that have an answer (eval/redesign/documents/questions.json). Vector search only, in memory: no database and
no real notes. The best search (BM25 + vector + MiniLM) over documents is built later and the choice is checked again then.

- Max length: 800, 1600 and 2400 characters (about 200, 400 and 600 tokens), plus a reference row with no limit (one chunk
  per section, however long).
- Overlap: 0, 10% and 20% of the max length, rounded down to whole sentences (see chunk_pdf).
- Models: the Project 1 list. Each has an input limit; a setting whose longest chunk is over it is "truncated" (the model
  only reads the start of that chunk) and cannot win for that model.
- A chunk is relevant when it comes from the expected document and holds an expected quote (spaces ignored).
- Winner, fixed before the run: most questions with a relevant chunk in the top 5 (hit@5), then the higher MRR@5, then fewer
  characters shown to the answering model, then fewer chunks. A tie between models keeps nomic-embed-text.

Run once with real models: uv run --env-file .env python -m app.ask_notes.evaluation.chunk_size
"""

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import partial

from ollama import Client  # noqa: TID251 - this eval sets its own time limit

from app.ask_notes.evaluation.table_chunks import DOCUMENTS, RESULTS, TOP, DocumentQuestion, normalised, quotes_of, readable_documents
from app.ask_notes.pdf_check import check_pdf
from app.ask_notes.pdf_chunker import PdfChunk, chunk_pdf
from app.ask_notes.pdf_layout import Item
from app.core import model_call
from app.core.embed import PREFIXES, embed_documents, embed_query
from app.core.env import require_env
from app.core.similarity import cosine_similarity
from app.rag_evals.metrics import CaseScore, summarize

MODELS = ("nomic-embed-text", "mxbai-embed-large", "all-minilm")  # the first one wins a tie: it is the model in use
SIZES = (800, 1600, 2400)  # characters, about 200, 400 and 600 tokens
OVERLAPS = (0.0, 0.1, 0.2)
NO_LIMIT = 10**9
BATCH = 32  # texts per embedding call


@dataclass(frozen=True)
class Setting:
    max_chars: int  # NO_LIMIT for the reference row
    overlap: float

    @property
    def label(self) -> str:
        size = "no limit" if self.max_chars == NO_LIMIT else str(self.max_chars)
        return f"{size} / {round(self.overlap * 100)}%"


SETTINGS = [Setting(size, overlap) for size in SIZES for overlap in OVERLAPS]
REFERENCE = Setting(NO_LIMIT, 0.0)


@dataclass(frozen=True)
class Row:
    """The result of one model with one setting."""

    model: str
    setting: str
    max_chars: int
    overlap: float
    chunks: int
    mean_chars: float
    longest_chars: int
    extra_chars: float  # characters added by overlap, as a share of the characters without overlap
    longest_tokens: int  # real tokens of the longest chunk, as the model counts them
    truncated: bool  # the longest chunk reaches the model's input limit: the model only read its start
    hit: float  # hit@5: the share of questions with a relevant chunk in the top 5
    recall: float  # recall@5: the share of the expected quotes found in the top 5
    mrr: float  # MRR@5
    chars_shown: float  # characters of the top 5, averaged over the questions
    ranks: dict[str, int | None]  # per question: place of the first relevant chunk, None if none


def answerable_questions(raw: list[dict[str, object]]) -> list[DocumentQuestion]:
    """The questions with an answer in a document. q10 also needs notes: only its document half is used here."""
    return [DocumentQuestion.model_validate(item) for item in raw if item["answerable"]]


def chunks_of(layouts: dict[str, list[Item]], setting: Setting) -> list[tuple[str, PdfChunk]]:
    return [(name, chunk) for name, layout in layouts.items() for chunk in chunk_pdf(layout, max_chars=setting.max_chars, overlap=setting.overlap)]


def total_chars(chunks: list[tuple[str, PdfChunk]]) -> int:
    return sum(len(chunk.text) for _, chunk in chunks)


def score(question: DocumentQuestion, ranking: list[tuple[str, PdfChunk]]) -> tuple[CaseScore, int | None, int]:
    """The case score for the top 5, the place of the first relevant chunk anywhere, and the characters of the top 5."""
    quotes = [normalised(quote) for quote in quotes_of(question)]
    if not quotes:
        raise ValueError(f"question {question.id} has no expected quote")
    texts = [normalised(chunk.text) if name == question.expected_document else "" for name, chunk in ranking]
    first = next((place for place, text in enumerate(texts, start=1) if any(quote in text for quote in quotes)), None)
    found = sum(1 for quote in quotes if any(quote in text for text in texts[:TOP]))
    case = CaseScore(hit=first is not None and first <= TOP, recall=found / len(quotes), reciprocal_rank=1 / first if first is not None and first <= TOP else 0.0)
    return case, first, sum(len(chunk.text) for _, chunk in ranking[:TOP])


def measure(
    model: str,
    setting: Setting,
    layouts: dict[str, list[Item]],
    questions: list[DocumentQuestion],
    embed_texts: Callable[[list[str]], list[list[float]]],
    embed_question: Callable[[str], list[float]],
    count_tokens: Callable[[str], int],
    input_limit: int,
) -> Row:
    chunks = chunks_of(layouts, setting)
    without_overlap = total_chars(chunks_of(layouts, Setting(setting.max_chars, 0.0)))
    vectors = embed_texts([chunk.text for _, chunk in chunks])
    cases, shown, ranks = [], [], {}
    for question in questions:
        question_vector = embed_question(question.question)
        order = sorted(range(len(chunks)), key=lambda i: cosine_similarity(question_vector, vectors[i]), reverse=True)
        case, first, characters = score(question, [chunks[i] for i in order])
        cases.append(case)
        shown.append(characters)
        ranks[question.id] = first
    summary = summarize(cases)
    longest = max((chunk.text for _, chunk in chunks), key=len)
    tokens = count_tokens(longest)
    # a chunk with fewer characters can have more tokens
    cut = any(count_tokens(chunk.text) >= input_limit for _, chunk in chunks)
    return Row(
        model=model,
        setting=setting.label,
        max_chars=setting.max_chars,
        overlap=setting.overlap,
        chunks=len(chunks),
        mean_chars=total_chars(chunks) / len(chunks),
        longest_chars=len(longest),
        extra_chars=total_chars(chunks) / without_overlap - 1,
        longest_tokens=tokens,
        truncated=cut,  # the count stops at the limit: a count equal to it means the text was cut
        hit=summary.hit_rate,
        recall=summary.recall,
        mrr=summary.mrr,
        chars_shown=sum(shown) / len(shown),
        ranks=ranks,
    )


def ranking_key(row: Row) -> tuple[float, float, float, int]:
    """Smaller is better: more hits, then a higher MRR, then fewer characters shown, then fewer chunks."""
    return (-round(row.hit, 6), -round(row.mrr, 6), round(row.chars_shown, 6), row.chunks)


def best_of(rows: list[Row]) -> Row | None:
    """The best row that is not truncated and not the reference row. On a tie the first one in the list wins."""
    candidates = [row for row in rows if not row.truncated and row.max_chars != NO_LIMIT]
    return min(candidates, key=ranking_key) if candidates else None


def winner(rows: list[Row]) -> Row | None:
    """The best setting of the best model. Rows are in the order of MODELS, so a tie keeps nomic-embed-text."""
    best = [best_of([row for row in rows if row.model == model]) for model in dict.fromkeys(row.model for row in rows)]
    return min((row for row in best if row is not None), key=ranking_key, default=None)


def caching(embed_texts: Callable[[list[str]], list[list[float]]]) -> Callable[[list[str]], list[list[float]]]:
    """Embed each distinct text once: many settings share chunks."""
    seen: dict[str, list[float]] = {}

    def embed(texts: list[str]) -> list[list[float]]:
        new = [text for text in dict.fromkeys(texts) if text not in seen]
        for start in range(0, len(new), BATCH):
            batch = new[start : start + BATCH]
            seen.update(zip(batch, embed_texts(batch), strict=True))
        return [seen[text] for text in texts]

    return embed


def ollama_limits(model: str) -> tuple[int, Callable[[str], int]]:
    """The model's real input limit in tokens, and a function that counts the tokens of a chunk as the model sees it.

    Ollama counts the tokens after cutting the text, so a count equal to the limit means "cut". The limit is the smaller of
    the model's context length and what Ollama keeps of a text far longer than any chunk (all-minilm keeps 256 although its
    context length says 512).
    """
    client = Client(host=require_env("OLLAMA_URL"), timeout=model_call.TIMEOUT_SECONDS)
    info = model_call.call_model(lambda: client.show(model), "model details", model).modelinfo or {}
    context = next(int(value) for key, value in info.items() if key.endswith(".context_length"))
    prefix = PREFIXES.get(model.split(":")[0], ("", ""))[0]

    def count(text: str) -> int:
        response = model_call.call_model(lambda: client.embed(model=model, input=prefix + text), "token count", model)
        return int(response.prompt_eval_count or 0)

    return min(context, count("The knee was swollen after the fall. " * 1500)), count


def measure_model(model: str, layouts: dict[str, list[Item]], questions: list[DocumentQuestion]) -> tuple[int, list[Row]]:
    """Every setting and the reference row for one model, with the real Ollama calls. Returns its input limit too."""
    limit, count = ollama_limits(model)
    embed = caching(partial(embed_documents, model=model))
    embed_question = partial(embed_query, model=model)
    return limit, [measure(model, setting, layouts, questions, embed, embed_question, count, limit) for setting in [*SETTINGS, REFERENCE]]


def print_table(rows: list[Row], limits: dict[str, int]) -> None:
    print(f"{'Model':<18} {'Max / overlap':<14} {'Chunks':>6} {'Mean':>5} {'Longest':>7} {'Tokens':>6} {'Hit@5':>6} {'Recall':>6} {'MRR@5':>6} {'Shown':>6} {'+Chars':>6}")
    for row in rows:
        flag = "  TRUNCATED" if row.truncated else ""
        print(
            f"{row.model:<18} {row.setting:<14} {row.chunks:>6} {row.mean_chars:>5.0f} {row.longest_chars:>7} {row.longest_tokens:>6} "
            f"{row.hit:>6.2f} {row.recall:>6.2f} {row.mrr:>6.3f} {row.chars_shown:>6.0f} {row.extra_chars:>6.1%}{flag}"
        )
    print("input limit in tokens:", ", ".join(f"{model} {limit}" for model, limit in limits.items()))


def main() -> None:
    raw = json.loads((DOCUMENTS / "questions.json").read_text(encoding="utf-8"))["questions"]
    questions = answerable_questions(raw)
    layouts = {name: check_pdf(data).layout for name, data in readable_documents().items()}
    print(f"{len(layouts)} readable PDFs, {len(questions)} answerable questions, top {TOP}")
    rows: list[Row] = []
    limits: dict[str, int] = {}
    seconds: dict[str, float] = {}
    for model in MODELS:
        started = time.monotonic()
        limits[model], model_rows = measure_model(model, layouts, questions)
        rows += model_rows
        seconds[model] = time.monotonic() - started
    print_table(rows, limits)
    for model in MODELS:
        best = best_of([row for row in rows if row.model == model])
        print(f"best for {model}:", best.setting if best else "none: every setting is truncated")
    chosen = winner(rows)
    print("winner:", f"{chosen.model}, {chosen.setting}" if chosen else "none: every setting is truncated")
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"chunk-size-{datetime.now():%Y%m%d-%H%M}.json"
    payload = {"top": TOP, "questions": [q.id for q in questions], "input_limits": limits, "seconds": seconds, "winner": asdict(chosen) if chosen else None, "rows": [asdict(row) for row in rows]}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"written to {path}")


if __name__ == "__main__":
    main()
