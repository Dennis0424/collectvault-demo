from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine

from app.errors import unauthenticated
from app.integrations.supabase_storage import SupabaseStorage
from app.modules.accounts.service import Account, resolve_account
from app.paging import CursorCodec


bearer = HTTPBearer(scheme_name="SupabaseBearer", bearerFormat="JWT", auto_error=False)


def database(request: Request) -> Engine:
    return request.app.state.database


def cursor_codec(request: Request) -> CursorCodec:
    return request.app.state.cursor_codec


def storage(request: Request) -> SupabaseStorage:
    return request.app.state.storage


def require_account(
    request: Request,
    credential: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Account:
    if credential is None:
        raise unauthenticated()
    return resolve_account(database(request), request.app.state.auth, credential.credentials)


Db = Annotated[Engine, Depends(database)]
Cursor = Annotated[CursorCodec, Depends(cursor_codec)]
Member = Annotated[Account, Depends(require_account)]
Storage = Annotated[SupabaseStorage, Depends(storage)]
