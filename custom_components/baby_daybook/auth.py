"""Baby Daybook Firebase authentication."""

from asyncio import Lock
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout

# Public Firebase client configuration published at /__/firebase/init.json.
API_KEY = "AIzaSyCk3AqWYjkUemIwun_y8Vlhm1YoecyEunE"
IDENTITY_URL = "https://identitytoolkit.googleapis.com/v1"
TOKEN_URL = "https://securetoken.googleapis.com/v1/token"
GOOGLE_CALLBACK = "https://baby-daybook-app.firebaseapp.com/__/auth/handler"
TIMEOUT = ClientTimeout(total=20)

AUTH_ERRORS = {
    "EMAIL_NOT_FOUND",
    "INVALID_EMAIL",
    "INVALID_PASSWORD",
    "INVALID_LOGIN_CREDENTIALS",
    "INVALID_REFRESH_TOKEN",
    "MISSING_REFRESH_TOKEN",
    "PROJECT_NUMBER_MISMATCH",
    "INVALID_GRANT",
    "TOKEN_EXPIRED",
    "USER_DISABLED",
    "USER_NOT_FOUND",
    "INVALID_IDP_RESPONSE",
    "FEDERATED_USER_ID_ALREADY_LINKED",
    "INVALID_SESSION_ID",
    "SESSION_EXPIRED",
    "MISSING_OR_INVALID_NONCE",
}


class ApiError(Exception):
    """A Baby Daybook request failed with a sanitized error."""

    def __init__(self, status: int = 0, code: str = "") -> None:
        self.status = status
        self.code = code
        super().__init__(
            f"Baby Daybook request failed (HTTP {status})"
            if status
            else "Baby Daybook returned no usable response"
        )


class AuthError(ApiError):
    """The credentials are no longer valid or sign-in was denied."""


class CallbackError(Exception):
    """The pasted URL does not belong to this Google login attempt."""


async def request_json(
    http: ClientSession, method: str, url: str, **kwargs: Any
) -> Any:
    """Return JSON without exposing request URLs, bodies, or upstream messages."""
    try:
        async with http.request(
            method, url, timeout=TIMEOUT, allow_redirects=False, **kwargs
        ) as response:
            if response.status >= 300:
                try:
                    error = (await response.json(content_type=None)).get("error", {})
                    code = error.get("message", "").split(" : ", 1)[0]
                except (AttributeError, ValueError):
                    code = ""
                raise ApiError(response.status, code)
            return await response.json(content_type=None)
    except (ClientError, TimeoutError, ValueError):
        raise ApiError from None


@dataclass(frozen=True, repr=False)
class GoogleLogin:
    """One short-lived OAuth attempt, kept in the config flow only."""

    url: str
    session_id: str
    state: str
    expires_at: float


@dataclass(frozen=True, repr=False)
class FirebaseSession:
    """Access token and the renewable Firebase credential for one account."""

    id_token: str
    expires_at: float


class FirebaseAuth:
    """Sign in and serialize refreshes across all requests for one account."""

    def __init__(
        self,
        http: ClientSession,
        refresh_token: str = "",
        user_id: str = "",
        persist: Callable[[str], None] | None = None,
    ) -> None:
        self.http = http
        self.user_id = user_id
        self.refresh_token = refresh_token
        self._persist = persist
        self._session: FirebaseSession | None = None
        self._lock = Lock()

    async def _identity(self, operation: str, payload: dict[str, Any]) -> dict:
        try:
            return await request_json(
                self.http,
                "POST",
                f"{IDENTITY_URL}/accounts:{operation}",
                params={"key": API_KEY},
                json=payload,
            )
        except ApiError as err:
            if err.code in AUTH_ERRORS:
                raise AuthError(err.status) from None
            raise

    async def start_google(self) -> GoogleLogin:
        """Ask Identity Toolkit for the Google URL registered to Baby Daybook."""
        result = await self._identity(
            "createAuthUri",
            {
                "providerId": "google.com",
                "continueUri": GOOGLE_CALLBACK,
                "authFlowType": "CODE_FLOW",
                "customParameter": {"prompt": "select_account"},
            },
        )
        try:
            url = result["authUri"]
            session_id = result["sessionId"]
            parts = urlsplit(url)
            params = parse_qs(parts.query)
            if (
                parts.scheme != "https"
                or parts.netloc != "accounts.google.com"
                or params["redirect_uri"] != [GOOGLE_CALLBACK]
                or params["response_type"] != ["code"]
                or not isinstance(session_id, str)
                or not session_id
            ):
                raise ValueError
            return GoogleLogin(url, session_id, params["state"][0], monotonic() + 600)
        except (KeyError, TypeError, ValueError):
            raise ApiError from None

    async def finish_google(self, login: GoogleLogin, callback: str) -> None:
        """Exchange the matching Google authorization response for a Firebase session."""
        try:
            url = urlsplit(callback.strip())
            params = parse_qs(url.query, max_num_fields=24)
        except ValueError:
            raise CallbackError from None
        if (
            monotonic() >= login.expires_at
            or f"{url.scheme}://{url.netloc}{url.path}" != GOOGLE_CALLBACK
            or bool(url.fragment)
            or params.get("state") != [login.state]
            or len(params.get("code", [])) != 1
            or "error" in params
        ):
            raise CallbackError
        result = await self._identity(
            "signInWithIdp",
            {
                "requestUri": url.geturl(),
                "sessionId": login.session_id,
                "returnSecureToken": True,
                "autoCreate": False,
            },
        )
        self._accept(result)

    async def sign_in(self, email: str, password: str) -> None:
        """Sign into an existing email/password account."""
        self._accept(
            await self._identity(
                "signInWithPassword",
                {"email": email, "password": password, "returnSecureToken": True},
            )
        )

    def _accept(self, data: dict, *, refresh: bool = False) -> FirebaseSession:
        if data.get("needConfirmation") or data.get("mfaPendingCredential"):
            raise AuthError
        keys = (
            ("user_id", "id_token", "refresh_token", "expires_in")
            if refresh
            else ("localId", "idToken", "refreshToken", "expiresIn")
        )
        try:
            user_id, id_token, refresh_token, expires = (data[key] for key in keys)
            if (
                not all(
                    isinstance(value, str) and value
                    for value in (user_id, id_token, refresh_token)
                )
                or int(expires) <= 0
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ApiError from None
        if self.user_id and self.user_id != user_id:
            raise AuthError
        if self._persist and refresh_token != self.refresh_token:
            self._persist(refresh_token)
        session = FirebaseSession(id_token, monotonic() + int(expires))
        self.user_id = user_id
        self.refresh_token = refresh_token
        self._session = session
        return session

    async def access_token(self, rejected: str | None = None) -> str:
        """Refresh expiring tokens or replace a token rejected by Firestore."""
        async with self._lock:
            if (
                self._session
                and self._session.id_token != rejected
                and self._session.expires_at > monotonic() + 60
            ):
                return self._session.id_token
            if not self.refresh_token:
                raise AuthError
            try:
                data = await request_json(
                    self.http,
                    "POST",
                    TOKEN_URL,
                    params={"key": API_KEY},
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": self.refresh_token,
                    },
                )
            except ApiError as err:
                if err.code in AUTH_ERRORS or err.status == 401:
                    raise AuthError(err.status) from None
                raise
            return self._accept(data, refresh=True).id_token
