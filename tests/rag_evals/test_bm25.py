from app.rag_evals.bm25 import BM25Retriever, Doc, bm25_scores
from app.rag_evals.golden import load_golden, load_notes
from app.rag_evals.harness import resolve_note_ids, run_eval
from app.core.search_filters import SearchFilters


def doc(terms: dict[str, int]) -> Doc:
    return Doc(chunk_id=1, note_id=1, position=0, start=0, end=1, text="", body_part=None, severity=None,
               note_date=None, terms=terms)


def test_no_shared_word_scores_zero() -> None:
    assert bm25_scores(["knee"], [doc({"ankl": 1})]) == [0.0]


def test_rare_words_count_more_than_common_ones() -> None:
    """'pain' is in every chunk, 'scaphoid' in one: matching 'scaphoid' must score higher."""
    docs = [doc({"pain": 1, "scaphoid": 1}), doc({"pain": 1, "wrist": 1}), doc({"pain": 1, "knee": 1})]
    rare = bm25_scores(["scaphoid"], docs)[0]
    common = bm25_scores(["pain"], docs)[0]
    assert rare > common > 0


def test_repeating_a_word_helps_less_and_less() -> None:
    docs = [doc({"knee": 1, "x": 9}), doc({"knee": 2, "x": 8}), doc({"knee": 8, "x": 2}), doc({"y": 10})]
    once, twice, eight, _ = bm25_scores(["knee"], docs)
    assert once < twice < eight
    assert eight - twice < (twice - once) * 6  # diminishing returns (k1)


def test_long_chunks_are_penalised() -> None:
    short, long, _ = bm25_scores(["knee"], [doc({"knee": 1}), doc({"knee": 1, "a": 20}), doc({"b": 1})])
    assert short > long


def test_empty_corpus() -> None:
    assert bm25_scores(["knee"], []) == []


# --- with a real database: Postgres stems the words, Python scores them ---


def test_keyword_search_finds_exact_rare_words(eval_user: str) -> None:
    retriever = BM25Retriever("nomic-embed-text", eval_user)
    [best, *_] = retriever.search("What is the scaphoid?", top_k=5)
    assert "scaphoid" in best.text
    assert best.score > 0


def test_stemming_matches_other_word_forms(eval_user: str) -> None:
    """'sprains' in the question matches 'sprain' in the note: Postgres reduces both to 'sprain'."""
    results = BM25Retriever("nomic-embed-text", eval_user).search("sprains ligaments", top_k=3)
    assert any("sprain" in r.text for r in results)


def test_stop_words_alone_find_nothing(eval_user: str) -> None:
    assert BM25Retriever("nomic-embed-text", eval_user).search("what did I do", top_k=5) == []


def test_filters_apply(eval_user: str) -> None:
    """The knee pinch is in several notes; an October filter leaves only the half marathon note."""
    october = SearchFilters.model_validate({"date_from": "2026-10-01", "date_to": "2026-10-31"})
    results = BM25Retriever("nomic-embed-text", eval_user).search("knee pinch", top_k=5, filters=october)
    assert results and all(r.note_date is not None and r.note_date.month == 10 for r in results)


def test_bm25_on_the_golden_set(eval_user: str) -> None:
    """Real BM25 on the real chunks: keyword questions are its strength."""
    results = run_eval(BM25Retriever("nomic-embed-text", eval_user), load_golden(), resolve_note_ids(load_notes(), eval_user))
    keyword = [r for r in results if r.case.kind == "keyword"]
    assert sum(r.score.hit for r in keyword) / len(keyword) >= 0.8
