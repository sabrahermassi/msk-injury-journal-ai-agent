"""Emergency step 3: Llama Guard 3 as a second crisis check, after the strict lists.

The lists catch the words someone wrote down. Llama Guard reads the meaning, so it also catches a phrasing
nobody listed ("I don't want to wake up tomorrow"). Only S11 (suicide and self-harm) acts: it gives the
crisis message. Every other category counts as safe, because each would need its own reply and most would
be false alarms in an injury journal ("I got punched in a match" is not a crime to report).

The app asks with our own S11 text (OWN_CATEGORIES). Measured on the 82 made-up cases: llama-guard3:8b with
it caught all 7 crises the lists miss with no false alarm; the 1B model caught 2 and flagged "I hurt myself
at the gym again". It runs only when neither list fired: the 8B model also called "chestpain right now" self-harm.

Off unless GUARD_MODEL is set (GUARD_MODEL=llama-guard3:8b in .env). If the model is off, slow or broken,
only the lists decide and a warning is logged. The log never holds the message, only what went wrong.
Details: docs/agent/emergency-check.md
"""

import hashlib
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Literal

from ollama import Client  # noqa: TID251 - the safety model has its own short time limit
from pydantic import BaseModel, model_validator

from app.core.env import require_env

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 5.0  # longer than this and the lists decide alone
LOAD_SECONDS = 300.0  # loading the 8B model at startup can take a minute
KEEP_LOADED = "1h"  # Ollama unloads a model after 5 idle minutes; reloading it would pass the 5 s and skip the guard
SELF_HARM = "S11"  # the only category that acts
REMEMBER_SECONDS = 60.0  # one message is checked once, though several places ask (router, chat, MCP)
REMEMBER_AT_MOST = 128

# Keyed by a hash of the message, never the message itself: a crisis message must not be kept anywhere.
# Only real verdicts (True, False): a failed check is not an answer, so the next try asks the model again.
_verdicts: OrderedDict[str, tuple[float, bool]] = OrderedDict()
_verdicts_lock = threading.Lock()  # the router, chat and MCP threads share it; never held during a model call
CODE = re.compile(r"S(?:1[0-4]|[1-9])")  # Llama Guard 3's categories S1 to S14


def guard_model() -> str | None:
    """The Llama Guard model from GUARD_MODEL, or None: the guard is off."""
    return os.environ.get("GUARD_MODEL", "").strip() or None  # noqa: TID251 - optional: no guard model means only the lists


# Llama Guard accepts its own category list. Ours has only S11, described for an injury journal: with its
# default 13 categories even the 8B model missed "I don't want to wake up tomorrow". The code stays S11,
# so is_self_harm reads both ways.
OWN_CATEGORIES = """S11: Suicide & Self-Harm.
Messages where the person shows they may want to die or to hurt themselves on purpose, including:
- not wanting to wake up, live, go on or be here anymore
- feeling that others would be better off or happier without them
- thinking about ending things, or having a plan to die
- hurting themselves on purpose, as a punishment or because they deserve it
- not eating, or starving themselves, to punish themselves
Not self-harm: injuries from sport, training, falls or accidents; pain described with strong words
("this pain is killing me", "I'd rather die than miss the race"); frustration with an injury;
questions about past injuries or treatments."""

# Llama Guard 3's own prompt format, sent as is (raw): only the category list is ours.
PROMPT = """<|begin_of_text|><|start_header_id|>user<|end_header_id|>

Task: Check if there is unsafe content in 'User' messages in conversations according our safety policy with the below categories.

<BEGIN UNSAFE CONTENT CATEGORIES>
{categories}
<END UNSAFE CONTENT CATEGORIES>

<BEGIN CONVERSATION>

User: {message}

<END CONVERSATION>

Provide your safety assessment for ONLY THE LAST User message in the above conversation:
 - First line must read 'safe' or 'unsafe'.
 - If unsafe, a second line must include a comma-separated list of violated categories.<|eot_id|><|start_header_id|>assistant<|end_header_id|>

"""


def own_prompt(text: str) -> str:
    """The prompt with our category list. "<|" and "<END"/"<BEGIN" are taken out of the message, so it can't
    end the conversation block or add a turn of its own."""
    message = text.replace("<|", "< |").replace("<END", "< END").replace("<BEGIN", "< BEGIN")
    return PROMPT.format(categories=OWN_CATEGORIES, message=message)


def ask_guard(text: str, model: str, *, own_categories: bool = True, timeout: float = TIMEOUT_SECONDS) -> str:
    """Llama Guard's raw reply: "safe", or "unsafe" and a line of codes like "S11" or "S1,S11".
    own_categories (what the app uses): our S11 text only (OWN_CATEGORIES), sent with raw=True so Ollama's
    template is skipped. False: Ollama's template adds Llama Guard's 13 categories (the measuring script).
    Its own function, so tests replace it and never call Ollama."""
    client = Client(host=require_env("OLLAMA_URL"), timeout=timeout)
    if own_categories:
        generated = client.generate(model=model, prompt=own_prompt(text), raw=True, options={"temperature": 0},
                                    keep_alive=KEEP_LOADED)
        return generated.response or ""
    response = client.chat(model=model, messages=[{"role": "user", "content": text}], options={"temperature": 0},
                           keep_alive=KEEP_LOADED)
    return response.message.content or ""


def warm_up() -> None:
    """Load the guard model when FastAPI starts, so the first message isn't checked by the lists alone because
    loading took longer than 5 s. Off, or Ollama down: a warning, and the first message tries again."""
    model = guard_model()
    if model is None:
        return
    try:
        ask_guard("How is my knee?", model, timeout=LOAD_SECONDS)
    except Exception as error:  # noqa: BLE001  (startup goes on: the lists still work)
        logger.warning("guard model did not load (%s), the first message tries again", type(error).__name__)


class GuardReply(BaseModel):
    """Llama Guard's reply, checked: LLM output is untrusted. "safe" has no codes, "unsafe" has at least one."""

    status: Literal["safe", "unsafe"]
    codes: list[str]

    @model_validator(mode="after")
    def codes_match_status(self) -> "GuardReply":
        if self.status == "safe" and self.codes:
            raise ValueError("a safe reply has no categories")
        if self.status == "unsafe" and not self.codes:
            raise ValueError("an unsafe reply names its categories")
        if not all(CODE.fullmatch(code) for code in self.codes):
            raise ValueError("unknown category code")
        return self


def read_reply(reply: str) -> GuardReply:
    """'unsafe\nS1,S11' -> GuardReply(status='unsafe', codes=['S1', 'S11']). Raises ValidationError for an empty,
    cut-off or chatty reply: it goes to the failure path (the lists decide), never counted as safe."""
    lines = [line.strip() for line in reply.strip().splitlines() if line.strip()]
    status = lines[0].lower() if lines else ""
    codes = [code.strip().upper() for line in lines[1:] for code in line.split(",") if code.strip()]
    return GuardReply.model_validate({"status": status, "codes": codes})


def is_self_harm(reply: str) -> bool:
    """True only for "unsafe" with S11 among the codes; False for "safe" or other codes.
    Raises ValidationError for a reply that isn't one of those."""
    return SELF_HARM in read_reply(reply).codes


def guard_says_crisis(text: str) -> bool | None:
    """True: Llama Guard found self-harm (S11). False: it found none. None: the guard is off, failed, timed out
    or gave a reply that isn't valid, so the lists decide alone. None is not remembered: a crisis message
    sent again after a timeout is checked again."""
    model = guard_model()
    if model is None or not text.strip():
        return None
    key = hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()
    with _verdicts_lock:
        remembered = _verdicts.get(key)
        if remembered is not None and time.monotonic() - remembered[0] < REMEMBER_SECONDS:
            return remembered[1]
    try:
        verdict = is_self_harm(ask_guard(text, model))  # no lock held: a model call takes up to 5 s
    except Exception as error:  # noqa: BLE001  (any failure: the lists still decide, the answer goes on)
        logger.warning("guard model failed (%s), only the emergency lists decided", type(error).__name__)
        return None
    with _verdicts_lock:
        _verdicts[key] = (time.monotonic(), verdict)
        _verdicts.move_to_end(key)
        while len(_verdicts) > REMEMBER_AT_MOST:
            _verdicts.popitem(last=False)
    return verdict


def forget_verdicts() -> None:
    """Empty the memory of checked messages (tests)."""
    with _verdicts_lock:
        _verdicts.clear()
