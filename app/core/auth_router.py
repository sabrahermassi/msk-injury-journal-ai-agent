"""The account routes. The TS API puts the session id in a cookie and sends it back as X-Session-Id."""

from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, field_validator

from app.core import accounts
from app.core.request_limits import StrictRequest


class NoEchoRoute(APIRoute):
    """FastAPI's 422 repeats what was sent, which here can be a password or a link code. This leaves it out."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def without_input(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as error:
                problems = [{key: value for key, value in problem.items() if key != "input"} for problem in error.errors()]
                raise RequestValidationError(problems) from None

        return without_input


router = APIRouter(prefix="/auth", route_class=NoEchoRoute)

# A code or a password longer than this is refused before anything hashes it.
MAX_FIELD = 2000


class LogInRequest(StrictRequest):
    email: str = Field(max_length=MAX_FIELD)
    password: str = Field(max_length=MAX_FIELD)


class InviteRequest(StrictRequest):
    code: str = Field(max_length=MAX_FIELD)
    email: str = Field(max_length=MAX_FIELD)
    password: str = Field(max_length=MAX_FIELD)

    @field_validator("email")
    @classmethod
    def an_email(cls, value: str) -> str:
        email = accounts.clean_email(value)
        if email is None:
            raise ValueError("Enter an email address, like name@example.com.")
        return email


class ResetRequest(StrictRequest):
    code: str = Field(max_length=MAX_FIELD)
    password: str = Field(max_length=MAX_FIELD)


class DeleteAccountRequest(StrictRequest):
    password: str = Field(max_length=MAX_FIELD)


class SessionStarted(BaseModel):
    session_id: str


class Me(BaseModel):
    email: str | None


def refusal(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def no_session() -> HTTPException:
    return refusal(401, "no_session", "You are not logged in. Log in and try again.")


def session_id(x_session_id: str | None = Header(default=None)) -> str:
    if not x_session_id:
        raise no_session()
    return x_session_id


def current_user(sid: str = Depends(session_id)) -> accounts.User:
    user = accounts.signed_in(sid)
    if user is None:
        raise no_session()
    return user


# Every route but log in, the invite and the reset takes this (tests/core/test_every_route_needs_a_session.py).
CurrentUser = Annotated[accounts.User, Depends(current_user)]

BAD_LINK = (400, "bad_link", "This link does not work: it was used or it ended. Ask for a new one.")
WEAK_PASSWORD = (422, "weak_password",
                 f"Choose a password of {accounts.MIN_PASSWORD} to {accounts.MAX_PASSWORD} characters.")


@router.post("/login")
def log_in_endpoint(request: LogInRequest) -> SessionStarted:
    sid = accounts.log_in(request.email, request.password)
    if sid is None:
        raise refusal(401, "bad_login", "The email or the password is wrong. Try again, or ask for a reset link.")
    return SessionStarted(session_id=sid)


@router.post("/logout", status_code=204, dependencies=[Depends(current_user)])
def log_out_endpoint(sid: str = Depends(session_id)) -> None:
    accounts.log_out(sid)


@router.post("/logout-all", status_code=204)
def log_out_everywhere_endpoint(user: CurrentUser) -> None:
    accounts.end_sessions(user.id)


@router.get("/me")
def me_endpoint(user: CurrentUser) -> Me:
    return Me(email=user.email)


@router.post("/invite")
def accept_invite_endpoint(request: InviteRequest) -> SessionStarted:
    try:
        return SessionStarted(session_id=accounts.accept_invite(request.code, request.email, request.password))
    except accounts.BadLink as error:
        raise refusal(*BAD_LINK) from error
    except accounts.WeakPassword as error:
        raise refusal(*WEAK_PASSWORD) from error
    except accounts.EmailInUse as error:
        message = "This email already has an account. Log in, or ask for a reset link."
        raise refusal(409, "email_in_use", message) from error


@router.post("/reset", status_code=204)
def reset_endpoint(request: ResetRequest) -> None:
    try:
        accounts.reset_password(request.code, request.password)
    except accounts.BadLink as error:
        raise refusal(*BAD_LINK) from error
    except accounts.WeakPassword as error:
        raise refusal(*WEAK_PASSWORD) from error
