"""Account registry and isolated PostgreSQL instructor workspaces."""

import hashlib
import os
import secrets
from pathlib import Path
from typing import Literal
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import models  # noqa: F401
from app.assistant import limit_chat
from app.db import Base, engine, principal, schema_for

router = APIRouter()
web = Path(__file__).resolve().parents[2] / "frontend"
hashes = PasswordHasher()
dummy = hashes.hash(secrets.token_hex(20))


def meeting_tables(conn, schema):
    conn.exec_driver_sql(f"""CREATE TABLE IF NOT EXISTS {schema}.teams_links(
        group_id varchar(36) PRIMARY KEY REFERENCES {schema}.instructor_groups(id) ON DELETE CASCADE,
        meeting text UNIQUE NOT NULL, zone text NOT NULL, linked timestamptz DEFAULT now())""")
    conn.exec_driver_sql(f"""CREATE TABLE IF NOT EXISTS {schema}.teams_events(
        id text PRIMARY KEY, group_id varchar(36) REFERENCES {schema}.teams_links(group_id) ON DELETE CASCADE,
        transcript text NOT NULL, started timestamptz NOT NULL, status text DEFAULT 'pending', review_id text)""")


def provision(conn, uid):
    schema = schema_for(uid)
    conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    conn.exec_driver_sql(f"SET LOCAL search_path TO {schema}, public")
    Base.metadata.create_all(conn, checkfirst=False)
    meeting_tables(conn,schema)
    conn.exec_driver_sql("""CREATE TABLE passage_vectors(
        chunk_id varchar(36) PRIMARY KEY REFERENCES material_chunks(id) ON DELETE CASCADE,
        model text NOT NULL, embedding vector NOT NULL)""")
    conn.exec_driver_sql("""CREATE INDEX passages_fts ON material_chunks
        USING gin(to_tsvector('simple', body_normalized(text)))""")


def bootstrap():
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
        conn.exec_driver_sql("""CREATE OR REPLACE FUNCTION public.body_normalized(body text)
          RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$
          SELECT translate(lower(body), 'أإآىـًٌٍَُِّْٰ', 'اااي') $$""")
        conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS public.accounts(
            id uuid PRIMARY KEY, email text UNIQUE NOT NULL, password_hash text NOT NULL,
            profile jsonb NOT NULL DEFAULT '{}')""")
        conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS public.logins(
            digest text PRIMARY KEY, owner uuid REFERENCES public.accounts(id) ON DELETE CASCADE,
            expires timestamptz NOT NULL)""")
        conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS public.handoffs(
            id uuid PRIMARY KEY, sender uuid NOT NULL REFERENCES public.accounts(id),
            recipient uuid NOT NULL REFERENCES public.accounts(id), payload jsonb,
            created timestamptz DEFAULT now(), decision text DEFAULT 'pending')""")

        conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS public.teams_connections(
            owner uuid PRIMARY KEY REFERENCES public.accounts(id) ON DELETE CASCADE,
            secret text, state text, verifier text, expires timestamptz, checked timestamptz, message text)""")
        # The local platform runs a single API worker. A restart interrupts its jobs.
        for uid in conn.scalars(text("SELECT id FROM public.accounts")).all():
            schema = schema_for(uid)
            meeting_tables(conn,schema)
            conn.exec_driver_sql(f"""UPDATE {schema}.planning_jobs
                SET status='interrupted',message='Restarted. Resume from saved checkpoints.'
                WHERE status IN ('queued','running')""")


class Credentials(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: SecretStr = Field(min_length=12, max_length=256)
    invite: SecretStr = SecretStr("")


class Profile(BaseModel):
    model_config = {"str_strip_whitespace": True}
    name: str = Field(min_length=1, max_length=80)
    subject: str = Field(min_length=1, max_length=150)
    level: Literal["beginner", "intermediate", "advanced", "mixed"]
    language: Literal["English", "Arabic", "Bilingual"]
    style: str = Field(min_length=1, max_length=300)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def lookup(token):
    with engine.connect() as conn:
        row = (
            conn.execute(
                text("""SELECT a.id,a.email,a.profile FROM public.accounts a
          JOIN public.logins l ON a.id=l.owner WHERE digest=:d AND expires>now()"""),
                {"d": digest(token)},
            )
            .mappings()
            .first()
        )
        return dict(row, id=str(row.id)) if row else None


async def gate(request, call_next):
    path = request.url.path
    if path.startswith(("/js/", "/assets/")) or path in ("/health", "/health/ready"):
        return await call_next(request)
    if request.method not in ("GET", "HEAD") and (
        request.headers.get("origin", str(request.base_url).rstrip("/"))
        != str(request.base_url).rstrip("/")
        or request.headers.get("x-teachflow") is None
    ):
        return JSONResponse({"detail": "Same-origin request required"}, 403)
    user = await run_in_threadpool(lookup, request.cookies.get("tf_session", ""))
    if path not in ("/account", "/auth/login", "/auth/register"):
        if not user:
            if path == "/":
                return RedirectResponse("/account")
            return JSONResponse({"detail": "Sign in again"}, 401)
        if (
            path.startswith("/api/") or path in ("/auth/profile", "/auth/logout")
        ) and request.headers.get("x-teachflow") != user["id"]:
            return JSONResponse({"detail": "Reload this workspace"}, 403)
        if not user["profile"] and path == "/":
            return RedirectResponse("/account")
    token = principal.set(user)
    try:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response
    finally:
        principal.reset(token)


@router.get("/account")
def account():
    return FileResponse(web / "account.html")


@router.get("/auth/me")
def me():
    return principal.get()


@router.post("/auth/profile")
def save_profile(profile: Profile):
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE public.accounts SET profile=CAST(:p AS jsonb) WHERE id=:id"),
            {"p": profile.model_dump_json(), "id": principal.get()["id"]},
        )
    return profile


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM public.logins WHERE digest=:d"),
            {"d": digest(request.cookies["tf_session"])},
        )
    response.delete_cookie("tf_session")
    response.headers["Clear-Site-Data"] = '"storage"'


@router.post("/auth/login")
@router.post("/auth/register")
def authenticate(request: Request, response: Response, payload: Credentials):
    limit_chat(request)
    email = payload.email.casefold()
    password = payload.password.get_secret_value()
    token = secrets.token_urlsafe(32)
    with engine.begin() as conn:
        if request.url.path == "/auth/register":
            invite = os.getenv("TEACHFLOW_INVITE", "")
            if not invite or not secrets.compare_digest(
                invite.encode(), payload.invite.get_secret_value().encode()
            ):
                raise HTTPException(403, "A valid instructor invite is required.")
            uid = uuid4()
            try:
                conn.execute(
                    text(
                        "INSERT INTO public.accounts(id,email,password_hash) VALUES(:id,:email,:pw)"
                    ),
                    {"id": uid, "email": email, "pw": hashes.hash(password)},
                )
            except IntegrityError:
                raise HTTPException(409, "Registration unavailable for this address.")
            provision(conn, uid)
        else:
            user = conn.execute(
                text("SELECT id,password_hash FROM public.accounts WHERE email=:email"),
                {"email": email},
            ).first()
            try:
                hashes.verify(user.password_hash if user else dummy, password)
            except VerificationError:
                raise HTTPException(401, "Invalid email or password.")
            if not user:
                raise HTTPException(401, "Invalid email or password.")
            uid = user.id
        conn.execute(
            text("DELETE FROM public.logins WHERE expires<=now() OR digest=:d"),
            {"d": digest(request.cookies.get("tf_session", ""))},
        )
        conn.execute(
            text("INSERT INTO public.logins VALUES(:d,:uid,now()+interval '12 hours')"),
            {"d": digest(token), "uid": uid},
        )
    response.set_cookie(
        "tf_session",
        token,
        httponly=True,
        samesite="lax",
        secure=os.getenv("TF_LOCAL_HTTP") != "1",
        max_age=43200,
    )
    return {"id": str(uid)}

@router.get("/",include_in_schema=False)
def workspace():
    owner=(principal.get() or {}).get("id","")
    page=(web/"index.html").read_text("utf-8")
    return HTMLResponse(page.replace("<body>", '<body data-owner="'+owner+'">'))
