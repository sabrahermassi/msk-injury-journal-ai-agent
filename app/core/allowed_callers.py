"""Who may call the AI service (D25 in docs/redesign/threat-model.md).

There is no login, and binding to 127.0.0.1 stops other devices, not a web page open in the user's own
browser. Two headers that a page's script can't change tell them apart:

- Host: the name the browser used. With DNS rebinding a foreign name points at this computer, so the request
  arrives here, but its Host is still the foreign name.
- Origin: the page that sent the request. No Origin is served: the TS API sends none.

The TS API makes the same check, with the same settings (api/src/allowed-callers.ts).
"""

import os

from app.core.request_limits import ASGIApp, Receive, Scope, Send, refuse

DEFAULT_HOSTS = ("localhost", "127.0.0.1")
DEFAULT_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")

HOST_REFUSED = "Refused: this address is not in the allowed list. Open the app on localhost, or add the name to ALLOWED_HOSTS."
ORIGIN_REFUSED = "Refused: this website may not call the service. Use the app's own page, or add its address to ALLOWED_ORIGINS."


def host_name(host: str) -> str:
    """The name without the port: "localhost:8000" and "localhost" are the same host. "[::1]:8000" is "[::1]"."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[: host.find("]") + 1]
    return host.split(":", 1)[0]


def from_setting(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """A comma-separated setting. Empty, blank or only commas means the default, never "allow everything"."""
    values = tuple(value.strip().lower() for value in os.environ.get(name, "").split(",") if value.strip())  # noqa: TID251 - optional, with a default
    return values or default


class AllowedCallersOnly:
    """ASGI middleware. Reads only the headers, so a foreign request is refused before its body is read."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.hosts = {host_name(host) for host in from_setting("ALLOWED_HOSTS", DEFAULT_HOSTS)}
        self.origins = set(from_setting("ALLOWED_ORIGINS", DEFAULT_ORIGINS))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        hosts = [value.decode("latin-1") for name, value in scope["headers"] if name == b"host"]
        origins = [value.decode("latin-1") for name, value in scope["headers"] if name == b"origin"]
        if len(hosts) != 1 or host_name(hosts[0]) not in self.hosts:
            await refuse(send, 403, HOST_REFUSED)
            return
        if any(origin.lower() not in self.origins for origin in origins):
            await refuse(send, 403, ORIGIN_REFUSED)
            return
        await self.app(scope, receive, send)
