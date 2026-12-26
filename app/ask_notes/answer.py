"""Answer a question from the notes, with quotes that plain code checks word for word."""

import logging
import re
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from app.ask_notes.agrees import other_side_only, unsupported
from app.ask_notes.best_search import RERANK_CUTOFF, best_search
from app.ask_notes.exact_path import with_exact_filters
from app.ask_notes.input_check import (
    ADVICE_IN_ANSWER,
    NO_ADVICE,
    Scope,
    Verdict,
    check_question,
    gives_advice,
    logged_scope,
    medical_warning_shown,
    scope_message,
    without_help_lines,
)
from app.ask_notes.retrieve import RetrievedChunk, retrieve, with_whole_short_documents
from app.core import query_log
from app.ask_notes.stream_answer import AnswerField, AnswerStream
from app.core.links import passed_on_links
from app.core.llm import chat, chat_stream
from app.core.search_filters import SearchFilters

logger = logging.getLogger(__name__)

REFUSAL = "I couldn't find a reliable answer in your notes."
NOT_FOUND = "I could not find that in your notes."

# Cosine similarity for "the notes clearly talk about this", chosen with app/ask_notes/evaluation/not_found.py.
# It only overrules an "out of scope" label; the agent's searchNotes also lists only the notes above it.
MIN_SCORE = 0.65

SYSTEM = """You answer questions about the user's own injury notes.
Use ONLY the numbered note passages you are given. Never use outside knowledge. Never guess.
Read every passage before you decide. If one of them states the answer, even in a table row, a list or a short sentence, answer from it.
Only if none of them does, return exactly: {"found": false, "answer": "", "quotes": []}
Otherwise return JSON: {"found": true, "quotes": [{"chunkId": 1, "text": "..."}], "answer": "..."}
- quotes: FIRST, copy the exact sentences that answer the question, word for word, with the passage number as chunkId.
- answer: THEN answer in one full sentence that says the same thing as the quotes. Never just "yes" or "no".
Answer what was asked: asked when, give the date; asked what helped, say what made it better, not what caused it.
Speak to the person as "you" and "your". Never write "the user" or "their".
If a quote says something did NOT happen, the answer must say it did not happen.
Every quote must appear exactly in its passage.
Each passage starts with its date. Passages can disagree: for how something is now, the newest date wins.
Every fact in the answer must come from a passage you quote: quote each passage you use."""


class Quote(BaseModel):
    """One quote the model says it used. chunkId is the passage number in the prompt (1, 2, 3...)."""

    model_config = ConfigDict(populate_by_name=True)

    chunk_id: int = Field(alias="chunkId")
    text: str = Field(min_length=5)

    @field_validator("chunk_id", mode="before")
    @classmethod
    def a_title_is_not_a_number(cls, value: Any) -> Any:
        """The small model often writes a title where the passage number belongs ("3. Diagnosis", the file name of a PDF).
        That becomes 0, "no passage", which place_quotes tries to fix from the quote's own words. A number is kept as it is."""
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value)
        return 0


class ModelAnswer(BaseModel):
    """The shape the model must return. Pydantic rejects anything else."""

    found: bool = True  # False = the model says the passages don't answer the question
    answer: str = ""
    quotes: list[Quote] = []

    @model_validator(mode="after")
    def found_needs_answer_and_quotes(self) -> "ModelAnswer":
        if self.found and (not self.answer.strip() or not self.quotes):
            raise ValueError("when found is true, give an answer and at least one quote")
        return self


NOTE_ONLY = ("note_id", "start", "end", "note_date")
PDF_ONLY = ("document_id", "page", "section_title", "title", "doc_date")


class Citation(BaseModel):
    """A checked quote, with where it comes from, so the UI can show and highlight it.

    Two kinds, as in api-reference.md: a note citation (note_id, start, end, note_date) and a PDF citation (document_id, page,
    section_title, title, doc_date, no offsets: a PDF has no saved text to point into). A citation has note_id or document_id,
    never both, and it is written out with the keys of its own kind only, so a note citation looks as it always did."""

    note_id: int | None = None
    document_id: int | None = None
    chunk_id: int
    start: int | None = None  # where the quote is in the note's text (the whole chunk if it can't be pinned down)
    end: int | None = None
    quote: str
    note_date: date | None = None  # the note's date, so "When was that?" can be answered from memory
    page: int | None = None
    section_title: str | None = None
    title: str | None = None
    doc_date: date | None = None

    @model_validator(mode="after")
    def one_kind(self) -> "Citation":
        if (self.note_id is None) == (self.document_id is None):
            raise ValueError("a citation names a note or a document: exactly one of note_id and document_id")
        if self.note_id is not None and (self.start is None or self.end is None):
            raise ValueError("a note citation needs start and end")
        if self.document_id is not None and (self.page is None or self.start is not None or self.end is not None):
            raise ValueError("a PDF citation needs a page and has no start or end")
        return self

    @model_serializer(mode="wrap")
    def only_its_own_keys(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for key in PDF_ONLY if self.note_id is not None else NOTE_ONLY:
            data.pop(key, None)
        return data


class AskResult(BaseModel):
    answer: str
    citations: list[Citation]
    refused: bool  # True when no checked answer could be given
    scope: Scope = "in_scope"  # out_of_scope (advice too) and urgent questions are never searched


def normalize(text: str) -> str:
    """Collapse runs of spaces and line breaks into one space, so line breaks don't break a match."""
    return " ".join(text.split())


# The model starts a quote with a note's date line, sometimes another note's ("May 21" over May 29's words)
DATE_LINE = re.compile(r"\s*(?:[A-Z][a-z]+ \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})[ \t]*\n")


def without_date_line(quote: Quote, chunks: list[RetrievedChunk]) -> Quote:
    """The quote without its leading date line, only when the whole of it is in no passage."""
    found = DATE_LINE.match(quote.text)
    if found is None or any(normalize(quote.text) in normalize(chunk.text) for chunk in chunks):
        return quote
    rest = quote.text[found.end():].strip()
    return quote.model_copy(update={"text": rest}) if rest else quote


def without_label(quote: Quote, chunks: list[RetrievedChunk]) -> Quote:
    """The quote without a passage's "(document ..., page 1)" header, which the model copies in front of its words."""
    for chunk in chunks:
        head = r"\s+".join(map(re.escape, f"({passage_label(chunk)})".split()))
        found = re.search(head, quote.text)
        rest = quote.text[found.end():].strip() if found else ""
        if len(rest) >= 5:  # cut from the original text, so the words still match the note line for line
            return quote.model_copy(update={"text": rest})
    return quote


def split_across_passages(quote: Quote, chunks: list[RetrievedChunk]) -> list[Quote]:
    """A quote the model joined from several lines, as one quote per line. Only when every line of it is word for word
    in exactly one passage: otherwise it stays whole and is rejected."""
    if any(normalize(quote.text) in normalize(chunk.text) for chunk in chunks):
        return [quote]
    split: list[Quote] = []
    for line in filter(str.strip, quote.text.splitlines()):
        text = normalize(line)
        holders = [number for number, chunk in enumerate(chunks, start=1) if text in normalize(chunk.text)]
        if len(text) < 5 or len(holders) != 1:
            return [quote]
        split.append(Quote(chunkId=holders[0], text=line.strip()))
    return split if len(split) > 1 else [quote]


def place_quotes(quotes: list[Quote], chunks: list[RetrievedChunk], fix_wrong_number: bool = False) -> list[Quote]:
    """A quote that points to no passage (a title in place of the number, or a number that is out of range) is moved to the
    one passage that holds its words. With fix_wrong_number, so is a quote whose number points to a passage that does not
    hold its words (the small model often writes 1 for every quote), a copied passage header is removed, and a quote joined from
    several passages is split: Ask turns this on. The doctor summary highlights do
    not: there a quote from another note than the one named must be dropped. Two passages with the same words, or none,
    leave it as it is: find_bad_quotes then rejects it. This never accepts a quote that is not word for word in a passage:
    the check after it is unchanged."""
    placed = []
    quotes = [without_date_line(quote, chunks) for quote in quotes]
    if fix_wrong_number:
        quotes = [part for quote in quotes for part in split_across_passages(without_label(quote, chunks), chunks)]
    for quote in quotes:
        text = normalize(quote.text)
        pointed = chunks[quote.chunk_id - 1].text if 1 <= quote.chunk_id <= len(chunks) else None
        if text and (pointed is None or (fix_wrong_number and text not in normalize(pointed))):
            holders = [number for number, chunk in enumerate(chunks, start=1) if text in normalize(chunk.text)]
            if len(holders) == 1:
                quote = quote.model_copy(update={"chunk_id": holders[0]})
        placed.append(quote)
    return placed


# Core function: the check that makes answers trustworthy. Plain code, no AI.
def find_bad_quotes(quotes: list[Quote], chunks: list[RetrievedChunk]) -> list[Quote]:
    """Quotes that are NOT word for word in the passage they point to (or point to no passage)."""
    bad = []
    for quote in quotes:
        text = normalize(quote.text)
        if len(text) < 5:
            bad.append(quote)  # empty or almost empty after removing spaces: quotes nothing
        elif not 1 <= quote.chunk_id <= len(chunks):
            bad.append(quote)  # points to a passage that doesn't exist
        elif text not in normalize(chunks[quote.chunk_id - 1].text):
            bad.append(quote)  # the words are not in that passage
    return bad


# "How is my knee?" quoted only April but added facts from October. A word is flagged when it is in an unquoted passage and not in
# a quoted one, the question or a quoted note's date. Demanding every word be in a quote refused 11 of 20 test questions.
MIN_MIXED_WORDS = 2  # one shared word ("pain", "doctor") is common across notes; two or more is mixing
SMALL_TEXT = """
a an the and or but so if then than that this these those there here it its it's is are was were be been being
am do does did done have has had having will would can could should may might must shall not no nor yes
i i'm i've i'd me my mine you you're your yours we our us he she they them their his her him
to of in on at by for with from about into over under up down out off as also too very just only still
again more most less much many some any all both each every few one ones what which who whom whose when
where why how while because after before during since until note notes journal wrote write written said
say says according mention mentioned mentions passage passages quote quotes answer
"""
SMALL_WORDS = frozenset(SMALL_TEXT.split())
WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
SUFFIXES = ("ing", "ed", "es", "s", "ly")


def stem(word: str) -> str:
    """A rough stem, enough to match "walked" and "walking", "knees" and "knee": not a dictionary."""
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    return word[:5]


def content_stems(text: str) -> set[str]:
    return {stem(w) for w in WORD.findall(text.lower().replace("\u2019", "'")) if w not in SMALL_WORDS}


def dated(day: date | None) -> str:
    """'2026-10-19 (October 19, 2026)': both forms, so an answer may say either."""
    return f"{day.isoformat()} ({day:%B} {day.day}, {day.year})" if day else "unknown"


def mixed_in_words(answer: str, quotes: list[Quote], chunks: list[RetrievedChunk], question: str) -> list[str]:
    """Words of the answer that come from a passage it didn't quote, in answer order. [] when fewer than
    MIN_MIXED_WORDS: the answer sticks to its quoted passages."""
    quoted = {q.chunk_id for q in quotes if 1 <= q.chunk_id <= len(chunks)}
    used = [chunks[n - 1] for n in sorted(quoted)]
    allowed = content_stems(" ".join([question, *(c.text for c in used), *(dated(c.note_date) for c in used)]))
    elsewhere = content_stems(" ".join(c.text for n, c in enumerate(chunks, start=1) if n not in quoted))
    mixed: list[str] = []
    for word in WORD.findall(answer.lower().replace("\u2019", "'")):
        root = stem(word)
        if word not in SMALL_WORDS and root not in allowed and root in elsewhere and word not in mixed:
            mixed.append(word)
    return mixed if len(mixed) >= MIN_MIXED_WORDS else []


def proof(quotes: list[Quote], chunks: list[RetrievedChunk]) -> str:
    """What the answer's facts must come from: the quoted passages, each with its date, title, section and saved doctor.
    The saved body part counts too: a passage about "left hip" often says only "the pain".
    Not the question: "What did Dr. Smith say?" doesn't make Dr. Smith the one who said it."""
    used = [chunks[n - 1] for n in sorted({q.chunk_id for q in quotes})]
    return "\n".join(part for c in used for part in (dated(c.note_date), c.title, c.section_title, c.body_part, c.doctor, c.text) if part)


def without_pages(answer: str, quotes: list[Quote], chunks: list[RetrievedChunk]) -> str:
    """The answer without "page 8" when a quoted passage is on page 8. In the proof, that 8 would also prove "8 days"."""
    pages = {chunks[q.chunk_id - 1].page for q in quotes}
    return re.sub(r"\bpage\s+(\d{1,4})\b", lambda m: "" if int(m[1]) in pages else m[0], answer, flags=re.IGNORECASE)


def passage_label(chunk: RetrievedChunk) -> str:
    """What comes before a passage: a note's date, or for a PDF its title, date, page and section (the spec's fixed form)."""
    if chunk.document_id is None:
        return f"dated {dated(chunk.note_date)}"
    section = f', section "{chunk.section_title}"' if chunk.section_title else ""
    return f'document "{chunk.title}", dated {dated(chunk.note_date)}, page {chunk.page}{section}'


def build_messages(question: str, chunks: list[RetrievedChunk]) -> list[dict[str, str]]:
    """The system rules, then the numbered passages, each with its note's date, and the question last."""
    passages = "\n\n".join(f"[{number}] ({passage_label(chunk)}) {chunk.text}" for number, chunk in enumerate(chunks, start=1))
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Passages:\n\n{passages}\n\nQuestion: {question}"},
    ]


def search_chunks(
    question: str, embed_model: str, filters: SearchFilters | None, top_k: int, user_id: str
) -> list[RetrievedChunk]:
    """The chunks to answer from: Project 3's search, top_k, without the ones MiniLM scores under RERANK_CUTOFF (unless a named
    doctor or date narrowed the search: see below), then each short PDF among them whole.

    With none left the answer is "I could not find that in your notes." and no model is called. Otherwise "not in the
    notes" is still the model's call (found: false), and every quote is checked word for word, so a weak chunk can't turn
    into a made-up answer. The query log gets the id and score of every chunk the model is given, in the order it numbers
    them, and how many chunks the cutoff removed.
    """
    with query_log.timed("retrieval_ms"):
        asked = filters
        filters = with_exact_filters(question, filters, user_id, embed_model)  # a named doctor or date narrows the PDFs first
        narrowed = filters is not asked
        found = best_search(question, embed_model, filters, top_k, user_id)
    # A named doctor or date already limited the search to that doctor's or day's documents, so the cutoff, which exists to
    # refuse questions the documents don't talk about, is skipped: the right section there often scores just under it.
    chunks = found if narrowed else [c for c in found if c.score >= RERANK_CUTOFF]
    dropped = len(found) - len(chunks)
    chunks = with_whole_short_documents(chunks, embed_model, user_id)
    trace = query_log.current()
    if trace is not None:
        trace.chunk_ids = [c.chunk_id for c in chunks]
        trace.scores = [c.score for c in chunks]
        trace.dropped_by_threshold = dropped
    return chunks


def notes_talk_about(question: str, embed_model: str, filters: SearchFilters | None, user_id: str) -> bool:
    """True if a chunk is close in meaning (cosine at least MIN_SCORE): the notes or the PDFs clearly talk about it."""
    return any(c.score >= MIN_SCORE for c in retrieve(question, embed_model, filters, 1, user_id=user_id, documents=True))


def scoped_chunks(
    question: str, embed_model: str, filters: SearchFilters | None, top_k: int, user_id: str, model: str | None = None
) -> tuple[Verdict, list[RetrievedChunk]]:
    """The input check, then the search. Returns the final verdict and the chunks to answer from.

    Urgent: stop at once, no search. Out of scope: check the notes anyway, because the small model often
    calls real note questions "out of scope" ("What was my 10 km time?"). If the notes clearly talk about
    it, the question is in scope after all. Advice is never overruled: a question about what to take for
    "my knee" always talks about the notes, and it still asks for advice.
    """
    scope = check_question(question, model)
    if scope == "out_of_scope" and notes_talk_about(question, embed_model, filters, user_id):
        scope = "in_scope"
    trace = query_log.current()
    if trace is not None:
        trace.scope = logged_scope(scope)
    if scope != "in_scope":
        return scope, []
    return scope, search_chunks(question, embed_model, filters, top_k, user_id)


def about(chunk: RetrievedChunk, parts: Sequence[str]) -> bool:
    """False for a passage saved under another body part that never names one of these. One with no body part stays."""
    if chunk.body_part is None:
        return True
    said = f"{chunk.body_part} {chunk.title or ''} {chunk.text}".lower()
    return any(re.search(rf"\b{re.escape(part)}", said) for part in parts)


def only_about(
    parts: Sequence[str], chunks: list[RetrievedChunk], search: Callable[[str], list[RetrievedChunk]], top_k: int
) -> list[RetrievedChunk]:
    """The passages about the body parts asked about, topped up from a search of only those parts: with another part's
    passage in the list, "what helped my shoulder" was answered with what helped somewhere else."""
    kept = [chunk for chunk in chunks if about(chunk, parts)]
    if len(kept) == len(chunks) and chunks:
        return chunks
    seen = {chunk.chunk_id for chunk in kept}
    for part in parts:
        if len(kept) >= top_k:
            break
        for chunk in search(part):
            if chunk.chunk_id not in seen and len(kept) < top_k:
                seen.add(chunk.chunk_id)
                kept.append(chunk)
    return kept


def make_citations(quotes: list[Quote], chunks: list[RetrievedChunk]) -> list[Citation]:
    """Checked quotes with their place in the note, so the page can highlight exactly the quoted words."""
    citations = []
    for q in quotes:
        chunk = chunks[q.chunk_id - 1]
        if chunk.note_id is None or chunk.start is None or chunk.end is None:  # a PDF chunk: the page and section, no offsets
            citations.append(Citation(document_id=chunk.document_id, chunk_id=chunk.chunk_id, quote=q.text, page=chunk.page,
                                      section_title=chunk.section_title, title=chunk.title, doc_date=chunk.note_date))
            continue
        found_at = chunk.text.find(q.text)
        if found_at >= 0:  # exact match: highlight just the quote
            start, end = chunk.start + found_at, chunk.start + found_at + len(q.text)
        else:  # matched only after normalizing spaces: highlight the whole chunk
            start, end = chunk.start, chunk.end
        citations.append(Citation(note_id=chunk.note_id, chunk_id=chunk.chunk_id, start=start, end=end, quote=q.text,
                                  note_date=chunk.note_date))
    return citations


def log_result(result: AskResult, quote_check: query_log.QuoteCheck | None = None) -> AskResult:
    """Record how the question ended in the query log (if one is active), then return the result unchanged."""
    trace = query_log.current()
    if trace is not None:
        trace.quote_check = quote_check
        if not result.refused:
            trace.outcome = "answered"
        elif result.answer == NOT_FOUND:
            trace.outcome = "not_found"
        else:
            trace.outcome = "refused"
    return result


def forget_last_call() -> None:
    """Clear what an earlier ask() in the same trace recorded, so the row describes this call alone.

    The agent can call askNotes twice in one question. Without this, an urgent second call (no search)
    would keep the first call's chunks. Tokens and timings stay: they add up over the whole question.
    """
    trace = query_log.current()
    if trace is not None:
        trace.scope, trace.chunk_ids, trace.scores = None, [], []
        trace.dropped_by_threshold = trace.quote_check = trace.outcome = None


def ask(
    question: str,
    embed_model: str,
    filters: SearchFilters | None = None,
    top_k: int = 5,
    *,
    user_id: str,
    stream: AnswerStream | None = None,
    model: str | None = None,
    on_found: Callable[[list[RetrievedChunk]], None] | None = None,
    body_parts: Sequence[str] = (),
) -> AskResult:
    """Check the question, retrieve passages, ask the model, check every quote. Retry once, then refuse.

    body_parts: the ones the question names; passages about another one are left out.
    model: the model for the scope check and the answer (default LLM_MODEL), so an eval can compare two."""
    forget_last_call()
    scope, chunks = scoped_chunks(question, embed_model, filters, top_k, user_id, model)
    if scope != "in_scope":
        return log_result(AskResult(answer=scope_message(scope), citations=[], refused=True, scope=logged_scope(scope)))
    if body_parts:
        base = filters or SearchFilters()
        trace = query_log.current()
        dropped = trace.dropped_by_threshold if trace else None
        chunks = only_about(
            body_parts, chunks,
            lambda part: search_chunks(question, embed_model, base.model_copy(update={"body_part": part}), top_k, user_id), top_k,
        )
        if trace is not None:  # each top-up search logged its own results: the row holds what the model is given
            trace.chunk_ids, trace.scores = [c.chunk_id for c in chunks], [c.score for c in chunks]
            trace.dropped_by_threshold = dropped
    if not chunks:
        return log_result(AskResult(answer=NOT_FOUND, citations=[], refused=True))
    if on_found:  # before the model writes: the page can say what is being read
        on_found(chunks)
    return answer_from_chunks(question, chunks, stream, model)


def generate(messages: list[dict[str, str]], stream: AnswerStream | None, model: str | None = None) -> tuple[str, bool]:
    """The model's reply, and whether any of its answer was sent to the page while it was written."""
    if stream is None:
        return chat(messages, model=model), False
    field, parts, sent = AnswerField(), [], False
    for piece in chat_stream(messages, model=model):
        parts.append(piece)
        if text := field.feed(piece):
            sent = True
            stream.text(text)
    return "".join(parts), sent


def answer_from_chunks(
    question: str, chunks: list[RetrievedChunk], stream: AnswerStream | None = None, model: str | None = None
) -> AskResult:
    """Ask the model to answer from these chunks, check every quote, that the answer's numbers, dates, sides and doctors are in the
    quoted passages, that they aren't about the other side from the one asked, and that it gives no medical advice of its own.
    Retry once, then refuse.

    Its own function so Project 3 can answer from the chunks of any search mode and judge the answers.
    stream: the answer's text goes to the page as it is written, not checked yet. If the check fails the text
    is cleared (stream.reset) before the second try, or before the refusal.
    """
    messages = build_messages(question, chunks)
    for attempt in (1, 2):
        refusal = REFUSAL
        with query_log.timed("generation_ms"):
            raw, sent = generate(messages, stream, model)
        try:
            result = ModelAnswer.model_validate_json(raw)
        except ValidationError as error:
            problem = f"Your reply was not valid JSON in the required shape: {error.errors()[0]['msg']}."
        else:
            # Layer 2, the instruction: the model is allowed to say the passages don't answer.
            if not result.found:
                if sent and stream is not None:
                    stream.reset()
                return log_result(AskResult(answer=NOT_FOUND, citations=[], refused=True))
            result.quotes = place_quotes(result.quotes, chunks, fix_wrong_number=True)
            bad = find_bad_quotes(result.quotes, chunks)
            extra = [] if bad else mixed_in_words(result.answer, result.quotes, chunks, question)
            warned = medical_warning_shown(question)
            stated = without_help_lines(result.answer) if warned else result.answer
            wrong = [] if bad else unsupported(without_pages(stated, result.quotes, chunks), proof(result.quotes, chunks))
            side = [] if bad else other_side_only(question, proof(result.quotes, chunks))
            # a note or PDF can plant a link for the answer to pass on
            links = passed_on_links(result.answer, question)
            advises = gives_advice(result.answer, "\n".join(chunk.text for chunk in chunks), warned)
            if not bad and not extra and not wrong and not side and not links and not advises:
                citations = make_citations(result.quotes, chunks)
                answered = AskResult(answer=result.answer, citations=citations, refused=False)
                return log_result(answered, "passed" if attempt == 1 else "retried")
            if links:
                problem = "The answer has a link or email address the user didn't give. Never pass one on."
            elif advises:
                problem = NO_ADVICE
                refusal = ADVICE_IN_ANSWER
            elif bad:
                problem = "These quotes are not word for word in their passage: " + "; ".join(
                    f'[{q.chunk_id}] "{q.text}"' for q in bad
                )
            elif side:
                problem = (f"The question asks about the {', '.join(side)}, but the passages you quoted are about the other side. "
                           "Quote a passage about the side asked about, or return found false.")
            elif extra:
                problem = (f"The answer uses facts from a passage you didn't quote ({', '.join(extra)}). Quote the "
                           "sentence from that passage too, or leave those facts out.")
            else:
                problem = (f"The answer says {', '.join(wrong)}, but the passages you quoted don't. Use the number, date, side or "
                           "doctor your quotes give, quote the passage that says it, or leave it out.")
        if sent and stream is not None:
            stream.reset()  # the text that was shown is not the answer
        logger.warning("answer attempt %s rejected", attempt)  # never log the question or note text
        messages = messages + [
            {"role": "assistant", "content": raw},
            {"role": "user", "content": f"{problem} Fix it, with every quote copied exactly from its passage. Return JSON only."},
        ]
    return log_result(AskResult(answer=refusal, citations=[], refused=True), "failed")
