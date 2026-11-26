from dataclasses import dataclass
from functools import lru_cache

import httpx
import jwt
from fastapi import Header, HTTPException, Request

from .config import settings


@dataclass(frozen=True)
class Actor:
    id: str
    expires_at: float


@lru_cache
def jwks(url: str):
    return jwt.PyJWKClient(url, lifespan=300, timeout=5)


def authenticate(
    request: Request,
    authorization: str | None = Header(None),
    x_dev_user: str | None = Header(None),
):
    cfg = settings()
    if not authorization and cfg.dev_auth and cfg.env != "production" and request.client and request.client.host in {
        "127.0.0.1", "::1", "testclient",
    }:
        if request.headers.get("origin") and request.headers["origin"] not in cfg.origins:
            raise HTTPException(403, "Origin is not allowed")
        name = x_dev_user or "local-analyst"
        if name.isascii() and name.replace("-", "").isalnum() and len(name) <= 64:
            return Actor(name, float("inf"))
    if not authorization or not authorization.startswith("Bearer ") or not cfg.clerk_issuer:
        raise HTTPException(401, "Sign in to continue")
    try:
        token = authorization.removeprefix("Bearer ")
        if len(token) > 8192 or jwt.get_unverified_header(token).get("alg") != "RS256":
            raise jwt.InvalidTokenError()
        issuer = cfg.clerk_issuer.rstrip("/")
        key = jwks(cfg.clerk_jwks_url or f"{issuer}/.well-known/jwks.json").get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], issuer=issuer,
            audience=cfg.clerk_audience or None, leeway=5,
            options={"require": ["exp", "sub", "iss", "sid", "azp"], "verify_aud": bool(cfg.clerk_audience)},
        )
        if claims["azp"] not in cfg.origins or claims.get("sts", "active") != "active":
            raise jwt.InvalidTokenError()
        return Actor(claims["sub"], claims["exp"])
    except (jwt.PyJWTError, ValueError, KeyError) as error:
        raise HTTPException(401, "Your session is invalid or expired") from error


def verified_emails(actor: Actor):
    cfg = settings()
    if cfg.dev_auth and cfg.env != "production" and actor.expires_at == float("inf"):
        return {f"{actor.id}@example.test"}
    try:
        response = httpx.get(
            f"https://api.clerk.com/v1/users/{actor.id}",
            headers={"Authorization": f"Bearer {cfg.clerk_secret_key}"},
            timeout=5,
        )
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise HTTPException(503, "Identity verification is unavailable") from error
    return {
        item["email_address"].casefold() for item in response.json().get("email_addresses", [])
        if (item.get("verification") or {}).get("status") == "verified"
    }
