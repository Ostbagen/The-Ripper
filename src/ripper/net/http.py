"""A small, polite HTTP client for provider APIs.

- identifies the application (a User-Agent with contact details is required by
  MusicBrainz) and refuses to run without one
- waits between requests to the same host and honours ``Retry-After``
- bounded time and size for every request, bounded retries with backoff and jitter
- HTTPS only (plain HTTP is allowed to the local machine, for tests), also across
  redirects
- an offline switch that stops all traffic
"""

from __future__ import annotations

import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

MAX_BODY = 25 * 1024 * 1024
RETRYABLE = {429, 500, 502, 503, 504}


class NetworkError(Exception):
    """Base class. ``retryable`` tells the caller whether trying again later may help."""

    retryable = True


class Offline(NetworkError):
    retryable = False


class NotFound(NetworkError):
    retryable = False


class Refused(NetworkError):
    """The server answered with a client error that will not change on retry."""

    retryable = False

    def __init__(self, message: str, status: int = 0, body: bytes = b"") -> None:
        super().__init__(message)
        self.status = status
        self.body = body  # the server's own explanation, if it sent one (capped)


class Unavailable(NetworkError):
    """Timeouts, rate limits, server errors, no connection."""


class Cancelled(NetworkError):
    retryable = False


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict[str, str]
    url: str


@dataclass
class Limits:
    min_interval: float = 1.0  # seconds between requests to one host
    timeout: float = 15.0
    retries: int = 2


def _is_local(host: str | None) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


class _SecureRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https" and not _is_local(parts.hostname):
            raise urllib.error.HTTPError(
                newurl, code, "redirect to a non-HTTPS address", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class HttpClient:
    def __init__(
        self,
        user_agent: str,
        limits: dict[str, Limits] | None = None,
        default: Limits | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if len(user_agent.strip()) < 8 or "(" not in user_agent:
            raise ValueError("a User-Agent like 'Name/1.0 ( contact )' is required")
        self.user_agent = user_agent
        self.offline = False
        self._limits = limits or {}
        self._default = default or Limits()
        self._sleep = sleep
        self._clock = clock
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener(_SecureRedirects)

    def limits_for(self, host: str) -> Limits:
        return self._limits.get(host, self._default)

    def _wait_turn(self, host: str, limits: Limits, cancel: Callable[[], bool]) -> None:
        with self._lock:  # one request per host at a time keeps the spacing honest
            while True:
                if cancel():
                    raise Cancelled("cancelled")
                wait = self._last.get(host, -1e9) + limits.min_interval - self._clock()
                if wait <= 0:
                    break
                self._sleep(min(wait, 0.25))
            self._last[host] = self._clock()

    def get(
        self,
        url: str,
        params: dict[str, str] | None = None,
        accept: str = "application/json",
        cancel: Callable[[], bool] = lambda: False,
        max_bytes: int = MAX_BODY,
        form: dict[str, str] | None = None,
        upload: tuple[bytes, str] | None = None,
        retries: int | None = None,
    ) -> Response:
        """GET; a form POST when ``form`` is given; or a POST of ``upload`` = (body, type)."""
        if self.offline:
            raise Offline("offline mode is on")
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" and not (parts.scheme == "http" and _is_local(parts.hostname)):
            raise Refused(f"only HTTPS addresses are used: {parts.scheme}://{parts.hostname}")
        host = parts.hostname or ""
        limits = self.limits_for(host)
        last_error: Exception | None = None
        tries = limits.retries if retries is None else retries
        for attempt in range(tries + 1):
            self._wait_turn(host, limits, cancel)
            delay = 0.0
            try:
                return self._once(url, accept, limits.timeout, max_bytes, form, upload)
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    raise NotFound(f"{exc.code} for {parts.path}") from None
                if exc.code not in RETRYABLE:
                    try:
                        detail = exc.read(16 * 1024)
                    except OSError:
                        detail = b""
                    raise Refused(
                        f"the server refused the request ({exc.code})", exc.code, detail
                    ) from None
                delay = _retry_after(exc.headers.get("Retry-After"))
                last_error = Unavailable(f"the server answered {exc.code}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = Unavailable(f"could not reach {host}: {getattr(exc, 'reason', exc)}")
            if attempt < tries:
                delay = max(delay, (2**attempt) * 1.0 * (0.75 + random.random() / 2))
                self._sleep_cancellable(min(delay, 30.0), cancel)
        assert last_error is not None
        raise last_error

    def _sleep_cancellable(self, seconds: float, cancel: Callable[[], bool]) -> None:
        end = self._clock() + seconds
        while (left := end - self._clock()) > 0:
            if cancel():
                raise Cancelled("cancelled")
            self._sleep(min(left, 0.25))

    def _once(
        self,
        url: str,
        accept: str,
        timeout: float,
        max_bytes: int,
        form: dict[str, str] | None,
        upload: tuple[bytes, str] | None = None,
    ) -> Response:
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        body = None
        if upload is not None:
            body, headers["Content-Type"] = upload
        elif form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=body, headers=headers)
        with self._opener.open(request, timeout=timeout) as reply:
            declared = int(reply.headers.get("Content-Length") or 0)
            if declared > max_bytes:
                raise Refused(f"the response is too large ({declared} bytes)")
            body = reply.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise Refused("the response is too large")
            return Response(
                reply.status, body, {k.lower(): v for k, v in reply.headers.items()}, reply.url
            )


def _retry_after(value: str | None) -> float:
    try:
        return max(0.0, float(value)) if value else 0.0
    except ValueError:
        return 0.0


@dataclass
class Provider:
    """Common state for adapters: a client plus an enabled flag."""

    name: str
    client: HttpClient
    enabled: bool = True
    notes: list[str] = field(default_factory=list)


def multipart(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    data: bytes,
    content_type: str = "application/octet-stream",
) -> tuple[bytes, str]:
    """Encode a multipart/form-data body. Returns (body, Content-Type header)."""
    import uuid

    boundary = f"ripper{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
        parts.append(f"{head}{value}\r\n".encode())
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
            f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n'
        ).encode()
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"
