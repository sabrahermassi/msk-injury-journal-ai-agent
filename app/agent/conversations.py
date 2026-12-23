"""The web chat's conversations, kept in this process like the terminal chat's memory.

Each browser tab sends a conversation id. Its memory and its proposed writes live here, on the server:
the browser never sends history or write arguments, so it can't plant fake earlier messages or change
what a Confirm click saves. Nothing here is logged or written to disk. A restart forgets everything,
like quitting the terminal chat. Only the newest MAX_CONVERSATIONS are kept.
"""

import threading
from collections import OrderedDict
from dataclasses import dataclass, field

from app.agent.agent import PausedRun, PendingWrite
from app.agent.memory import Memory

MAX_CONVERSATIONS = 50


@dataclass
class Proposal:
    """A write the agent proposed, waiting for the user's Confirm or Cancel."""

    pending: PendingWrite
    question: str  # remembered with the outcome once the user decides
    waiting: bool = False  # a Confirm got "still running": cancelling now must not say "Not saved."


@dataclass
class Conversation:
    memory: Memory = field(default_factory=Memory)
    proposals: dict[str, Proposal] = field(default_factory=dict)  # idempotency key -> proposal
    paused: PausedRun | None = None  # the agent asked a question: the next message answers it
    turn: int = 0  # counts messages: only the newest one may store or restore a paused run
    lock: threading.Lock = field(default_factory=threading.Lock)  # Memory is not thread-safe


class Conversations:
    def __init__(self, limit: int = MAX_CONVERSATIONS) -> None:
        self.limit = limit
        self.items: OrderedDict[str, Conversation] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, conversation_id: str) -> Conversation:
        """The conversation, made if new. The least recently used one is dropped past the limit."""
        with self.lock:
            conversation = self.items.pop(conversation_id, None) or Conversation()
            self.items[conversation_id] = conversation
            while len(self.items) > self.limit:
                self.items.popitem(last=False)
            return conversation

    def find(self, conversation_id: str) -> Conversation | None:
        with self.lock:
            return self.items.get(conversation_id)

    def forget_memories(self) -> None:
        """After a delete: every chat forgets its earlier messages, its summary and a waiting question, so the agent
        can't repeat what was deleted. Waiting Confirm cards stay, and so does the fact that a medical warning was shown."""
        with self.lock:
            conversations = list(self.items.values())
        for conversation in conversations:
            # Without conversation.lock, which is held during a summary's model call: a delete must not wait for it.
            # A new Memory, not a cleared one: a summary still being written ends up in the old object.
            old, conversation.memory = conversation.memory, Memory()
            conversation.memory.warned |= old.warned
            conversation.paused = None
            conversation.turn += 1  # a run still going must not put its question back
