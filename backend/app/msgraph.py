"""Microsoft identity and Graph adapters. Never follow provider-controlled URLs off Graph."""

import base64
import hashlib
import json
import os
import secrets
from urllib.parse import quote, urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

AUTH = "https://login.microsoftonline.com/organizations/oauth2/v2.0/"
GRAPH = "https://graph.microsoft.com/v1.0/"
SCOPE = "offline_access OnlineMeetings.Read OnlineMeetingTranscript.Read.All"


def configured():
    return all(
        os.getenv("TEAMS_" + s)
        for s in ("CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI", "TOKEN_KEY")
    )


def vault():
    try:
        if configured():
            return Fernet(os.environ["TEAMS_TOKEN_KEY"])
    except ValueError:
        pass
    raise HTTPException(503, "Set up Microsoft Teams on this server first.")


def authorization():
    vault()
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(32)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    url = (
        AUTH
        + "authorize?"
        + urlencode(
            {
                "client_id": os.environ["TEAMS_CLIENT_ID"],
                "redirect_uri": os.environ["TEAMS_REDIRECT_URI"],
                "scope": SCOPE,
                "response_type": "code",
                "response_mode": "fragment",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )
    return url, state, verifier


def exchange(**grant):
    cipher = vault()
    try:
        response = httpx.post(
            AUTH + "token",
            data=dict(
                client_id=os.environ["TEAMS_CLIENT_ID"],
                client_secret=os.environ["TEAMS_CLIENT_SECRET"],
                scope=SCOPE,
                **grant,
            ),
            timeout=20,
        )
        if response.status_code != 200:
            raise HTTPException(
                409,
                "Microsoft authorization failed. Check tenant consent and reconnect.",
            )
        body = response.json()
        refresh = body.get("refresh_token") or grant["refresh_token"]
        return body["access_token"], cipher.encrypt(refresh.encode()).decode()
    except (httpx.HTTPError, ValueError, KeyError):
        raise HTTPException(
            502, "Microsoft sign-in unavailable. Retry later."
        ) from None


def refresh(secret):
    try:
        token = vault().decrypt(secret.encode()).decode()
    except InvalidToken:
        raise HTTPException(
            409, "Reconnect Teams after changing the encryption key."
        ) from None
    return exchange(grant_type="refresh_token", refresh_token=token)


class Graph:
    def __init__(self, token):
        self.token = token

    def get(self, url, params=None, vtt=False):
        if not url.startswith(GRAPH):
            raise HTTPException(502, "Invalid Graph pagination link.")
        try:
            with httpx.stream(
                "GET",
                url,
                params=params,
                headers={
                    "Authorization": "Bearer " + self.token,
                    "Accept": "text/vtt" if vtt else "application/json",
                },
                timeout=25,
            ) as r:
                if r.status_code != 200:
                    raise HTTPException(
                        502,
                        f"Teams returned {r.status_code}. Check access, transcription policy and the meeting link.",
                    )
                data = bytearray()
                for chunk in r.iter_bytes():
                    data.extend(chunk)
                    if len(data) > (224000 if vtt else 5000000):
                        raise HTTPException(
                            413,
                            "Transcript or meeting list too large. Import a shorter excerpt manually.",
                        )
                return bytes(data) if vtt else json.loads(data)
        except (httpx.HTTPError, ValueError):
            raise HTTPException(
                502, "Could not read Microsoft Graph. Try again later."
            ) from None

    def resolve(self, link):
        parsed = urlsplit(link)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in ("teams.microsoft.com", "teams.cloud.microsoft")
            or not parsed.path.startswith(("/l/meetup-join/", "/meet/"))
        ):
            raise HTTPException(422, "Paste the full Microsoft Teams meeting join URL.")
        rows = self.get(
            GRAPH + "me/onlineMeetings",
            {"$filter": "JoinWebUrl eq '" + link.replace("'", "''") + "'"},
        )["value"]
        if len(rows) != 1:
            raise HTTPException(
                422,
                "No unique scheduled meeting found. Use the organizer’s full join link.",
            )
        return rows[0]["id"]

    def transcripts(self, meeting):
        url = GRAPH + "me/onlineMeetings/" + quote(meeting, safe="") + "/transcripts"
        for _ in range(20):
            page = self.get(url)
            yield from page["value"]
            url = page.get("@odata.nextLink")
            if not url:
                return
        raise HTTPException(502, "Too many transcript pages. Check this meeting.")

    def content(self, meeting, transcript):
        return self.get(
            GRAPH
            + "me/onlineMeetings/"
            + quote(meeting, safe="")
            + "/transcripts/"
            + quote(transcript, safe="")
            + "/content",
            vtt=True,
        )
