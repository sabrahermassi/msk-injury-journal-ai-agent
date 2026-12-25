"""The web chat's conversations, kept in this process like the terminal chat's memory.

Each browser tab sends a conversation id. Its memory and its proposed writes live here, on the server:
the browser never sends history or write arguments, so it can't plant fake earlier messages or change
what a Confirm click saves. Nothing here is logged or written to disk. A restart forgets everything,
like quitting the terminal chat. Only the newest MAX_CONVERSATIONS are kept.

A conversation is found by its user and its id together, so another user's id is just an unknown one.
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
    question: str | None  # remembered with the outcome once the user decides; None after a delete: nothing is remembered
    waiting: bool = False  # a Confirm got "still running": cancelling now must not say "Not saved."


@dataclass
class Conversation:
    memory: Memory = field(default_factory=Memory)
    proposals: dict[str, Proposal] = field(default_factory=dict)  # idempotency key -> proposal
    paused: PausedRun | None = None  # the agent asked a question: the next message answers it
    turn: int = 0  # counts messages: only the newest one may store or restore a paused run
    lock: threading.Lock = field(default_factory=threading.Lock)  # Memory is not thread-safe
    # For paused and turn. Never held during a model call, unlike `lock`, so a delete can take it at once.
    state_lock: threading.Lock = field(default_factory=threading.Lock)

    def next_turn(self) -> tuple[PausedRun | None, int]:
        """A new message takes the waiting question, if any, and older runs may no longer store one. In one step: a delete
        between the two would let this run put the question back."""
        with self.state_lock:
            paused, self.paused = self.paused, None
            self.turn += 1
            return paused, self.turn

    def keep_question(self, paused: PausedRun, turn: int) -> None:
        """Wait for the answer to this question, unless a newer message or a delete came after the run started."""
        with self.state_lock:
            if self.turn == turn:
                self.paused = paused

    def forget(self) -> None:
        """Drop the memory and the waiting question. Confirm cards stay, without the question they came from, and so does
        the fact that a medical warning was shown."""
        # A new Memory, not a cleared one: a summary still being written ends up in the old object.
        old, self.memory = self.memory, Memory()
        self.memory.warned |= old.warned
        for proposal in list(self.proposals.values()):
            proposal.question = None
        self.next_turn()


class Conversations:
    def __init__(self, limit: int = MAX_CONVERSATIONS) -> None:
        self.limit = limit
        self.items: OrderedDict[tuple[str, str], Conversation] = OrderedDict()  # (user, conversation id)
        self.deleted: set[str] = set()  # accounts deleted since the start: a request still running keeps no chat
        self.lock = threading.Lock()

    def get(self, user_id: str, conversation_id: str) -> Conversation:
        """The conversation, made if new. The least recently used one is dropped past the limit."""
        key = (user_id, conversation_id)
        with self.lock:
            if user_id in self.deleted:
                return Conversation()
            conversation = self.items.pop(key, None) or Conversation()
            self.items[key] = conversation
            while len(self.items) > self.limit:
                self.items.popitem(last=False)
            return conversation

    def find(self, user_id: str, conversation_id: str) -> Conversation | None:
        with self.lock:
            return self.items.get((user_id, conversation_id))

    def drop_user(self, user_id: str) -> None:
        """A deleted account: its chats go, with their waiting saves."""
        with self.lock:
            self.deleted.add(user_id)
            for key in [key for key in self.items if key[0] == user_id]:
                del self.items[key]

    def forget_memories(self, user_id: str) -> None:
        """After a delete: every chat of this user forgets its earlier messages, its summary and a waiting question, so the agent
        can't repeat what was deleted. It takes no chat's `lock`: a delete must not wait for a summary's model call."""
        with self.lock:
            conversations = [chat for (owner, _), chat in self.items.items() if owner == user_id]
        for conversation in conversations:
            conversation.forget()
