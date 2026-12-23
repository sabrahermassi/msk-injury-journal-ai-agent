"""PII redaction: names, emails and phone numbers become placeholders before text reaches a log.

The app keeps no question text in its query log (ids and numbers only), so this is the second wall: if a question, or
anything cut from it, reaches a log line by mistake (a web server's access line with a query string, an error that echoes
its input), the line is rewritten first. `install_log_redaction()` does that for every logger in the process.

What it catches, and what it does not (it is a few patterns, not a model, and a miss is possible):

- emails: `name@host.tld` -> `[EMAIL]`
- phone numbers: 7 to 15 digits, with a plus sign, spaces, dashes, dots or brackets -> `[PHONE]`. A bare run of digits
  counts only when it starts with 0 or +, so a byte count or a timestamp in a log line stays ("1048576 bytes"), and a bare
  US number ("5551234567") is missed. A date ("2024-03-12", "12/03/2024"), an IPv4 address, a decimal list or a shorter
  number ("3 sets of 12", "5/10", "400 mg") is left alone.
- names: a title and its name ("Dr. Sarah Lee", "Mr Okafor"), a name after "my name is", "I am" or "I'm", a name after a
  role word ("my physio Ines"), and two capitalised words in a row that are not a month, a weekday, a side, a body part or a
  question word ("Sarah Lee"). -> `[NAME]`
- not caught: a first name alone with no cue ("Ines said so"), a name in lower case, a name in another script, and the text
  of a traceback (the log handler writes it after this runs).

It is not used on answers or notes: the user's own notes keep their words.
"""

import logging
import re

# At most 64 characters before the "@", the longest an address allows: with no limit, a line of 64,000 letters took 2.7 s.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

# A run of digits with the separators a phone number uses. The digit count and the shapes below decide if it is a number.
PHONE_RUN = re.compile(r"(?<![\w.])\+?\(?\d[\d ()./-]{5,}\d(?![\w])")
DATE_SHAPES = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]\d{2,4}|\d{4}/\d{1,2}/\d{1,2}")
DECIMAL = re.compile(r"\d\.\d{1,2}(?!\d)")
IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
SEPARATOR = re.compile(r"[ ()./-]")

TITLE_NAME = re.compile(r"\b(?:Dr|Mr|Mrs|Ms|Miss|Prof)\b\.?[ \t]+[A-Z][A-Za-z'-]+(?:[ \t]+[A-Z][A-Za-z'-]+){0,2}")
CUED_NAME = re.compile(r"(?i:\b(?:my name is|i am|i'm))[ \t]+[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+)?\b")
ROLE_NAME = re.compile(
    r"(?i:\b(?:physio|physiotherapist|doctor|nurse|therapist|surgeon|specialist|consultant|gp|coach|trainer))"
    r"[ \t]+[A-Z][a-z]+\b"
)
CAPITALISED = re.compile(r"\b[A-Z][a-z]{1,}\b")

# Capitalised words that are not a first or last name.
NOT_NAMES = {
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "left", "right", "both", "bilateral",
    "knee", "ankle", "shoulder", "elbow", "wrist", "hip", "neck", "back", "foot", "hand", "heel", "thigh", "calf", "spine",
    "lumbar", "achilles", "finger", "toe", "arm", "leg", "head",
    "what", "which", "when", "where", "who", "why", "how", "did", "does", "do", "is", "are", "was", "were", "can", "could",
    "should", "would", "show", "find", "tell", "list", "compare", "give", "save", "add", "ask", "my", "the", "and", "for",
    "with", "from", "about", "after", "before", "notes", "note", "report", "clinic", "hospital", "centre", "center",
    "physiotherapy", "physiotherapist", "emergency", "department", "general", "sports", "family", "practice", "laboratory",
}


def redact_phones(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        found = match[0]
        digits = len(re.sub(r"\D", "", found))
        if not 7 <= digits <= 15 or DATE_SHAPES.search(found) or DECIMAL.search(found) or IPV4.fullmatch(found):
            return found
        if not SEPARATOR.search(found) and not found.startswith(("0", "+")):  # a bare number: a size, a time, an id
            return found
        return "[PHONE]"

    return PHONE_RUN.sub(replace, text)


def redact_name_pairs(text: str) -> str:
    """Two capitalised words in a row, neither of them a month, weekday, side, body part or question word."""
    words = list(CAPITALISED.finditer(text))
    spans: list[tuple[int, int]] = []
    for first, second in zip(words, words[1:]):
        gap = text[first.end():second.start()]
        if gap in (" ", "\t") and first[0].lower() not in NOT_NAMES and second[0].lower() not in NOT_NAMES:
            spans.append((first.start(), second.end()))
    for start, end in reversed(spans):
        text = text[:start] + "[NAME]" + text[end:]
    return text


def redact(text: str) -> str:
    """The text with emails, phone numbers and names replaced by [EMAIL], [PHONE] and [NAME]."""
    text = EMAIL.sub("[EMAIL]", text)
    text = redact_phones(text)
    text = TITLE_NAME.sub("[NAME]", text)
    text = CUED_NAME.sub(lambda match: re.sub(r"[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+)?$", "[NAME]", match[0]), text)
    text = ROLE_NAME.sub(lambda match: re.sub(r"[A-Z][a-z]+$", "[NAME]", match[0]), text)
    return redact_name_pairs(text)


def redact_argument(argument: object) -> object:
    """A log argument with its text redacted. Numbers, booleans and None stay as they are, so %d and %f still format."""
    if isinstance(argument, str):
        return redact(argument)
    if argument is None or isinstance(argument, (bool, int, float)):
        return argument
    return redact(str(argument))  # an error or another object: its text is what the line would show


_installed = False


def install_log_redaction() -> None:
    """Every log line of every logger in this process is redacted when its record is made. Safe to call twice.

    The message text and each argument are redacted one by one, and `args` stays a tuple (or a dict) of the same size:
    uvicorn's access log reads its five arguments itself, so setting `args` to None would break every access line."""
    global _installed
    if _installed:
        return
    make_record = logging.getLogRecordFactory()

    def make_redacted_record(*args: object, **kwargs: object) -> logging.LogRecord:
        record = make_record(*args, **kwargs)
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact_argument(argument) for argument in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: redact_argument(value) for key, value in record.args.items()}
        return record

    logging.setLogRecordFactory(make_redacted_record)
    _installed = True
