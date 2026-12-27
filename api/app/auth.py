from dataclasses import dataclass
from uuid import UUID

import jwt
from jwt.exceptions import PyJWKClientConnectionError

from app.domain.contracts import Problem


@dataclass(frozen=True)
class User:
    id: UUID
    session: UUID


class Auth:
    def __init__(self, settings):
        self.issuer = settings.url + "/auth/v1"
        self.keys = (
            jwt.PyJWKClient(self.issuer + "/.well-known/jwks.json", timeout=6)
            if settings.url
            else None
        )

    def verify(self, token):
        if self.keys is None:
            raise Problem(503, "Authentication is not configured.")
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ("ES256", "RS256") or not header.get("kid"):
                raise Problem(401, "Invalid session.")
            key = self.keys.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["ES256", "RS256"],
                audience="authenticated",
                issuer=self.issuer,
                options={"require": ["exp", "sub", "session_id", "iat"]},
            )
            if (
                claims.get("is_anonymous") is not False
                or claims.get("role") != "authenticated"
                or (claims.get("app_metadata") or {}).get("provider") != "google"
            ):
                raise Problem(403, "Sign in with Google.")
            return User(UUID(claims["sub"]), UUID(claims["session_id"]))
        except PyJWKClientConnectionError:
            raise Problem(
                503, "Sign-in verification is temporarily unavailable."
            ) from None
        except (jwt.PyJWTError, TypeError, ValueError, AttributeError):
            raise Problem(401, "Please sign in again.") from None
