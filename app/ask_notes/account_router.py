"""POST /account/delete: delete the account of the session, after its password."""

from fastapi import APIRouter, Request

from app.ask_notes.delete_account import WrongPassword, delete_account
from app.ask_notes.ingest_document import FileNotDeleted
from app.core.auth_router import CurrentUser, DeleteAccountRequest, NoEchoRoute, refusal

router = APIRouter(prefix="/account", route_class=NoEchoRoute, tags=["account"])


@router.post("/delete", status_code=204)
def delete_account_endpoint(body: DeleteAccountRequest, request: Request, user: CurrentUser) -> None:
    try:
        delete_account(user.id, body.password)
    except WrongPassword as error:
        raise refusal(403, "wrong_password", "The password is wrong. Nothing was deleted.") from error
    except FileNotDeleted as error:
        message = "Your account was not deleted, because a PDF file could not be removed. Try again."
        raise refusal(503, "file_not_deleted", message) from error
    request.app.state.drop_chats(user.id)  # the chats in memory, with their waiting saves (app/api.py)
