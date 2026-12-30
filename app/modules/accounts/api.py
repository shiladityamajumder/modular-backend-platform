import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, Security
from fastapi.security import APIKeyCookie
from pydantic import BaseModel, Field, SecretStr

from app.config import get_settings
from app.db import Database
from app.errors import Problem
from app.modules.accounts import service
from app.modules.accounts.models import Seller
from app.ratelimit import limit
from app.schemas import Email, Line, Output

router = APIRouter(tags=["accounts"])

# The page cannot read an HttpOnly cookie, so a script that sneaks in cannot steal it.
# SameSite=Strict keeps other websites from using it.
_cookie = APIKeyCookie(name="session", auto_error=False)
Token = Annotated[str | None, Security(_cookie)]


async def current_seller(db: Database, token: Token) -> Seller:
    seller = await service.find_seller(db, token) if token else None
    if seller is None:
        raise Problem(401, "not_logged_in", "Log in first.")
    return seller


CurrentSeller = Annotated[Seller, Depends(current_seller, scope="function")]


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


class Login(BaseModel):
    email: Email
    password: SecretStr = Field(max_length=200)


class SignUp(BaseModel):
    email: Email
    name: Line
    password: SecretStr = Field(min_length=12, max_length=200)


class SellerOut(Output):
    id: uuid.UUID
    email: str
    name: str


async def _log_in(db: Database, response: Response, seller: Seller) -> Seller:
    response.set_cookie(
        "session",
        await service.start_session(db, seller),
        max_age=service.SESSION_DAYS * 86400,
        path="/api",
        httponly=True,
        samesite="strict",
        secure=get_settings().public_url.startswith("https:"),
    )
    return seller


@router.post("/accounts", status_code=201, response_model=SellerOut)
async def sign_up(body: SignUp, db: Database, request: Request, response: Response) -> Seller:
    """Create an account for a seller, and log in."""
    await limit("sign-up", client_address(request), 10, 3600)
    seller = await service.sign_up(db, body.email, body.name, body.password.get_secret_value())
    return await _log_in(db, response, seller)


@router.post("/sessions", status_code=201, response_model=SellerOut)
async def log_in(body: Login, db: Database, request: Request, response: Response) -> Seller:
    """Log in. The answer sets a cookie that lasts two weeks."""
    await limit("login-address", client_address(request), 30, 900)
    await limit("login-email", body.email, 10, 900)
    seller = await service.check_password(db, body.email, body.password.get_secret_value())
    return await _log_in(db, response, seller)


@router.delete("/sessions/current", status_code=204)
async def log_out(db: Database, token: Token, response: Response) -> None:
    if token:
        await service.end_session(db, token)
    response.delete_cookie("session", path="/api")


@router.get("/my/account", response_model=SellerOut)
async def show_account(seller: CurrentSeller) -> Seller:
    return seller
