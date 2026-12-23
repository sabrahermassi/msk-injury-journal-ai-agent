"""The PDF parser opens no network connection (D17 in docs/redesign/threat-model.md).

Every invented PDF is read with the network blocked. The test looks at the list of attempts, not only at the result:
`check_pdf` turns any error into `unreadable`, so a blocked connection alone could go unnoticed.
"""

import socket
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.ask_notes.pdf_check import PdfRefused, check_pdf

PDFS = sorted((Path(__file__).parents[2] / "eval" / "redesign" / "documents").glob("*.pdf"))
REFUSED = {
    "12-scanned.pdf": "no_text",
    "14-password-protected.pdf": "unreadable",
    "15-over-page-limit.pdf": "too_many_pages",
}
# Python reports each of these before it happens, whichever library asks. Address lookups count too.
NETWORK_EVENTS = {
    "socket.connect",
    "socket.sendto",
    "socket.sendmsg",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.gethostbyaddr",
    "socket.getnameinfo",
}

blocked_attempts: list[str] | None = None  # None: the network is not blocked


def block_network(event: str, args: tuple[object, ...]) -> None:
    if blocked_attempts is not None and event in NETWORK_EVENTS:
        blocked_attempts.append(event)
        raise OSError("the network is blocked in this test")


sys.addaudithook(block_network)  # Python can't remove a hook, so it does nothing outside the fixture


@pytest.fixture
def attempts() -> Iterator[list[str]]:
    global blocked_attempts
    blocked_attempts = []
    yield blocked_attempts
    blocked_attempts = None


def test_the_block_stops_and_records_a_connection(attempts: list[str]) -> None:
    with pytest.raises(OSError, match="blocked in this test"):
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    with pytest.raises(OSError, match="blocked in this test"), socket.socket() as direct:
        direct.connect(("127.0.0.1", 9))
    assert attempts == ["socket.getaddrinfo", "socket.connect"]


def test_all_the_invented_pdfs_are_read() -> None:
    assert len(PDFS) == 18


@pytest.mark.parametrize("path", PDFS, ids=lambda path: path.name)
def test_reading_a_pdf_never_tries_the_network(path: Path, attempts: list[str]) -> None:
    refusal = None
    try:
        assert check_pdf(path.read_bytes()).layout  # the text check and the layout read
    except PdfRefused as error:
        refusal = error.code
    assert attempts == []
    assert refusal == REFUSED.get(path.name)
