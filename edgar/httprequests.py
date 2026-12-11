import asyncio
import errno
import gzip
import inspect
import logging
import os
import posixpath
import shutil
import stat
import tarfile
import tempfile
import time
import uuid
import zipfile
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from io import BytesIO
from pathlib import Path
from typing import Iterator, Optional, Union, cast

import httpcore2
import orjson as json
from httpx2 import URL, AsyncClient, ConnectError, HTTPError, ReadTimeout, RequestError, Response, Timeout, TimeoutException
from stamina import retry
from tqdm import tqdm

# Suppress stamina retry logging (e.g., "stamina.retry_scheduled" messages)
logging.getLogger("stamina").setLevel(logging.ERROR)

from edgar.core import text_extensions
from edgar.exceptions import (
    IdentityNotSetError,
    TooManyRequestsError,
    TransportError,
    ValidationError,
)
from edgar.httpclient import async_http_client, http_client, uncached_http_client
from edgar.settings import get_edgar_data_directory

"""
This module provides functions to handle HTTP requests with retry logic, throttling, and identity management.
"""
__all__ = [
    "get_with_retry",
    "get_with_retry_no_time_budget",
    "get_once",
    "get_with_retry_async",
    "stream_with_retry",
    "post_with_retry",
    "post_with_retry_async",
    "download_file",
    "download_file_async",
    "download_json",
    "download_json_async",
    "stream_file",
    "download_text",
    "download_text_between_tags",
    "download_bulk_data",
    "download_datafile",
    "decompress_gzip_with_retry",
    "SSLVerificationError",
    "TooManyRequestsError",
    "IdentityNotSetError",
    "TRANSPORT_ERRORS",
    "UNREACHABLE_ERRORS",
    "is_unreachable",
]

attempts = 6

max_requests_per_second = 8
throttle_disabled = False
TIMEOUT = Timeout(30.0, connect=10.0)
RETRY_WAIT_INITIAL = 1  # Initial retry delay (seconds)
RETRY_WAIT_MAX = 60  # Max retry delay (seconds)

# Quick API requests - fail fast for responsive UX
QUICK_RETRY_ATTEMPTS = 5
QUICK_WAIT_MAX = 16  # max 16s delay

# Bulk downloads - very persistent for large files
BULK_RETRY_ATTEMPTS = 8
BULK_RETRY_TIMEOUT = None  # unlimited
BULK_WAIT_MAX = 120  # max 2min delay
# Longer read timeout for bulk downloads - SEC files can be slow on congested connections
# Connect stays short (10s), but read timeout is generous (5 min per chunk)
BULK_TIMEOUT = Timeout(300.0, connect=10.0)
# Resumed bulk downloads (GH #2093): one call gives up after this many attempts in
# a row that add no bytes, or after this many attempts in all that raise or add
# no bytes.
BULK_RESUME_STALLS = 5
BULK_RESUME_ATTEMPTS = 40

# SSL errors - retry once in case of transient issues, then fail with helpful message
SSL_RETRY_ATTEMPTS = 2  # 1 retry = 2 total attempts
SSL_WAIT_MAX = 5  # Short delay for SSL retries

# Exception types to retry on - includes both httpx2 and httpcore2 exceptions
RETRYABLE_EXCEPTIONS = (
    # HTTPX exceptions
    RequestError, HTTPError, TimeoutException, ConnectError, ReadTimeout,
    # HTTPCORE exceptions that can slip through
    httpcore2.ReadTimeout, httpcore2.WriteTimeout, httpcore2.ConnectTimeout,
    httpcore2.PoolTimeout, httpcore2.ConnectError, httpcore2.NetworkError,
    httpcore2.TimeoutException,
    # Protocol errors - connection dropped mid-download ("peer closed connection
    # without sending complete message body")
    httpcore2.RemoteProtocolError,
    # Gzip decompression exceptions - can occur with corrupted downloads
    EOFError, gzip.BadGzipFile
)


def is_ssl_error(exc: Exception) -> bool:
    """
    Detect if exception is SSL certificate verification related.

    Checks both the exception chain for SSL errors and error messages
    for SSL-related keywords.
    """
    import ssl

    # Check if any httpx2/httpcore2 exception wraps an SSL error
    if isinstance(exc, (ConnectError, httpcore2.ConnectError,
                       httpcore2.NetworkError, httpcore2.ProxyError)):
        cause = exc.__cause__
        while cause:
            if isinstance(cause, ssl.SSLError):
                return True
            cause = cause.__cause__

    # Check error message for SSL indicators
    error_msg = str(exc).lower()
    ssl_indicators = ['ssl', 'certificate', 'verify failed', 'certificate_verify_failed']
    return any(indicator in error_msg for indicator in ssl_indicators)


def should_retry(exc: Exception) -> bool:
    """
    Determine if an exception should be retried.

    SSL errors are not retried because they are deterministic failures
    that won't succeed on retry. All other retryable exceptions are retried.

    Args:
        exc: The exception to check

    Returns:
        True if the exception should be retried, False otherwise
    """
    # Don't retry SSL errors - fail fast with helpful message
    if isinstance(exc, (ConnectError, httpcore2.ConnectError)):
        if is_ssl_error(exc):
            return False

    # Retry all other exceptions in the retryable list
    return isinstance(exc, RETRYABLE_EXCEPTIONS)


# TooManyRequestsError and IdentityNotSetError are defined in edgar.exceptions
# (bead edgartools-07lk.10) and re-exported here, so `from edgar.httprequests
# import TooManyRequestsError` keeps working.


# =============================================================================
# SSL Error Handling with Diagnostic Messages
# =============================================================================

class SSLErrorCategory(Enum):
    """Categories of SSL errors based on root cause."""
    CORPORATE_NETWORK = "corporate_network"  # VPN/proxy SSL inspection
    SELF_SIGNED = "self_signed"              # Self-signed certificates
    EXPIRED = "expired"                       # Expired certificate
    HOSTNAME_MISMATCH = "hostname_mismatch"  # Certificate hostname mismatch
    CERT_REVOKED = "revoked"                 # Revoked certificate
    UNKNOWN = "unknown"                       # Other SSL errors


@dataclass
class SSLDiagnostic:
    """Diagnostic information about SSL configuration state."""
    configured_verify: bool           # What httpx_params["verify"] says
    client_exists: bool               # Whether HTTP client has been created
    client_verify: Optional[bool]     # What the client is actually using
    requests_ca_bundle: Optional[str] # REQUESTS_CA_BUNDLE env var, which httpx2 never reads
    ssl_cert_file: Optional[str]      # SSL_CERT_FILE env var
    certifi_path: Optional[str]       # certifi's bundle, if installed: public roots to combine with
    cert_source: str = "os-store"     # httpclient.get_cert_source() for the configured verify

    @property
    def mismatch(self) -> bool:
        """True if configured setting doesn't match what client is using."""
        if self.client_verify is None:
            return False
        return self.configured_verify != self.client_verify

    @property
    def custom_ca_configured(self) -> bool:
        """True if verification reads a CA file or directory instead of the OS store."""
        return self.cert_source in ("SSL_CERT_FILE", "SSL_CERT_DIR", "custom")

    @property
    def status(self) -> str:
        """Get the diagnostic status for message selection."""
        if self.mismatch and not self.configured_verify and self.client_verify:
            return "MISMATCH"  # User tried to disable but client has old setting
        if self.custom_ca_configured and self.configured_verify:
            return "CUSTOM_CA_NOT_WORKING"
        if not self.configured_verify:
            if self.client_verify is False or not self.client_exists:
                return "SSL_DISABLED_BUT_FAILED"
            # configured=False, client exists, but we couldn't read client setting
            # This likely means client was created before configure_http() was called
            if self.client_exists and self.client_verify is None:
                return "LIKELY_MISMATCH"
        return "SSL_ENABLED"


def _categorize_ssl_error(error_message: str) -> SSLErrorCategory:
    """Categorize SSL error based on error message content."""
    msg = error_message.lower()

    # Corporate network / VPN SSL inspection
    if "unable to get local issuer certificate" in msg or "unable to get issuer certificate" in msg:
        return SSLErrorCategory.CORPORATE_NETWORK

    # Self-signed certificates
    if "self signed certificate" in msg or "self-signed certificate" in msg:
        return SSLErrorCategory.SELF_SIGNED

    # Expired certificate
    if "certificate has expired" in msg or "has expired" in msg:
        return SSLErrorCategory.EXPIRED

    # Hostname mismatch
    if "hostname mismatch" in msg or "doesn't match" in msg or "does not match" in msg:
        return SSLErrorCategory.HOSTNAME_MISMATCH

    # Revoked certificate
    if "certificate revoked" in msg or "revoked" in msg:
        return SSLErrorCategory.CERT_REVOKED

    return SSLErrorCategory.UNKNOWN


def _get_ssl_diagnostic() -> SSLDiagnostic:
    """Gather diagnostic information about current SSL configuration."""
    from edgar.httpclient import HTTP_MGR

    # Get configured setting
    configured_verify = HTTP_MGR.httpx_params.get('verify', True)

    # Check if client exists and try to get its actual setting
    client_exists = HTTP_MGR._client is not None
    client_verify = None

    if client_exists:
        # Try multiple paths to find SSL context (handles different transport wrappers)
        transport = HTTP_MGR._client._transport
        try:
            # Direct HTTPTransport
            ssl_ctx = transport._pool._ssl_context
            client_verify = ssl_ctx.check_hostname
        except (AttributeError, TypeError):
            try:
                # CacheTransport wrapping HTTPTransport
                ssl_ctx = transport._transport._pool._ssl_context
                client_verify = ssl_ctx.check_hostname
            except (AttributeError, TypeError):
                # Can't determine - if configured=False and error occurred,
                # likely the client was created before configure_http() was called
                # We'll indicate this uncertainty in the message
                pass

    # Get certificate bundle info
    requests_ca_bundle = os.environ.get('REQUESTS_CA_BUNDLE')
    ssl_cert_file = os.environ.get('SSL_CERT_FILE')

    from edgar.httpclient import get_cert_source

    # certifi is not what verifies (httpx2 never reads it); its bundle is only
    # offered as a source of public roots for an SSL_CERT_FILE.
    certifi_path = None
    try:
        import certifi
        certifi_path = certifi.where()
    except ImportError:
        pass

    return SSLDiagnostic(
        configured_verify=configured_verify,
        client_exists=client_exists,
        client_verify=client_verify,
        requests_ca_bundle=requests_ca_bundle,
        ssl_cert_file=ssl_cert_file,
        certifi_path=certifi_path,
        cert_source=get_cert_source(configured_verify),
    )


def _build_cause_section(category: SSLErrorCategory) -> str:
    """Build the cause section based on error category."""
    causes = {
        SSLErrorCategory.CORPORATE_NETWORK: """
Cause: CORPORATE NETWORK
------------------------
Your network is intercepting HTTPS traffic (SSL inspection). This is common
with corporate VPNs and proxy servers. The SEC website's certificate cannot
be verified because your network proxy presents its own certificate.""",

        SSLErrorCategory.SELF_SIGNED: """
Cause: SELF-SIGNED CERTIFICATE
------------------------------
A self-signed certificate was encountered. This typically occurs in
development or testing environments.""",

        SSLErrorCategory.EXPIRED: """
Cause: EXPIRED CERTIFICATE
--------------------------
The SSL certificate has expired. This is unusual for SEC.gov and may
indicate a network issue or system clock problem.

Check: Is your system date/time correct?""",

        SSLErrorCategory.HOSTNAME_MISMATCH: """
Cause: CERTIFICATE HOSTNAME MISMATCH
------------------------------------
The certificate doesn't match the requested domain. This may indicate
a network configuration issue or man-in-the-middle attack.""",

        SSLErrorCategory.CERT_REVOKED: """
Cause: CERTIFICATE REVOKED
--------------------------
The certificate has been revoked by the certificate authority.""",

        SSLErrorCategory.UNKNOWN: """
Cause: SSL/TLS ERROR
--------------------
An SSL certificate verification error occurred.""",
    }
    return causes.get(category, causes[SSLErrorCategory.UNKNOWN])


def _describe_cert_source(diag: SSLDiagnostic) -> str:
    """One line naming the CAs that verification trusts."""
    if diag.cert_source == "os-store":
        return "OS certificate store"
    if diag.cert_source == "SSL_CERT_FILE":
        return f"SSL_CERT_FILE ({diag.ssl_cert_file})"
    if diag.cert_source == "SSL_CERT_DIR":
        return f"SSL_CERT_DIR ({os.environ.get('SSL_CERT_DIR')})"
    if diag.cert_source == "custom":
        return "custom SSL context"
    return "none (verification disabled)"


def _combined_bundle_steps(diag: SSLDiagnostic) -> str:
    """Shell steps that build an SSL_CERT_FILE holding the corporate CA and the public roots."""
    # certifi only supplies the public roots here; it is not what verifies. The floor keeps
    # the roots CA bundles have since distrusted (emSign, October 2026) out of a new copy.
    steps = ['     pip install --upgrade "certifi>=2026.10.19"']
    if diag.certifi_path:
        steps.append(f'     cat "{diag.certifi_path}" \\')
    else:
        steps.append('     cat "$(python -m certifi)" \\')
    steps += [
        "         /path/to/corporate-ca.crt > ~/combined-bundle.pem",
        '     export SSL_CERT_FILE="$HOME/combined-bundle.pem"',
    ]
    return "\n".join(steps)


def _build_diagnostic_section(diag: SSLDiagnostic) -> str:
    """Build the diagnostic section showing configuration state."""
    lines = ["", "Configuration Status:"]

    # Show configured setting
    verify_str = "True (verification enabled)" if diag.configured_verify else "False (verification disabled)"
    lines.append(f"  verify_ssl setting:     {verify_str}")

    # Show client setting if available
    if diag.client_exists and diag.client_verify is not None:
        client_str = "True" if diag.client_verify else "False"
        mismatch_marker = "  ⚠️ MISMATCH" if diag.mismatch else ""
        lines.append(f"  HTTP client actual:     {client_str}{mismatch_marker}")

    lines.append(f"  Certificate source:     {_describe_cert_source(diag)}")
    if diag.requests_ca_bundle:
        lines.append(f"  REQUESTS_CA_BUNDLE:     {diag.requests_ca_bundle} (not read by edgartools; use SSL_CERT_FILE)")

    # Add mismatch explanation if applicable
    if diag.mismatch:
        lines.extend([
            "",
            "  The HTTP client was created BEFORE configure_http() was called,",
            "  so it's still using the old verify=True setting.",
        ])
    elif diag.status == "LIKELY_MISMATCH":
        lines.extend([
            "",
            "  ⚠️  verify_ssl=False is configured, but an SSL error still occurred.",
            "  The HTTP client was likely created before configure_http() was called.",
        ])

    return "\n".join(lines)


def _build_solution_section(category: SSLErrorCategory, diag: SSLDiagnostic) -> str:
    """Build the solution section based on category and diagnostic state."""
    status = diag.status

    # MISMATCH or LIKELY_MISMATCH: User tried to disable but client has old setting
    if status in ("MISMATCH", "LIKELY_MISMATCH"):
        return """
Solution:
---------
The HTTP client was likely created BEFORE configure_http() was called.
Restart Python/Jupyter and call configure_http() FIRST:

  from edgar import configure_http
  configure_http(verify_ssl=False)

  # THEN your other imports and code
  from edgar import Company
  company = Company("AAPL")"""

    # SSL_DISABLED_BUT_FAILED: Correctly disabled but still failing
    if status == "SSL_DISABLED_BUT_FAILED":
        return """
Solution:
---------
SSL verification is disabled but connection still failed. Try:

  1. Your network may require a proxy:

     from edgar import configure_http
     configure_http(verify_ssl=False, proxy="http://proxy.company.com:8080")

  2. Check with IT if proxy authentication is required

  3. Verify SEC.gov is not blocked by your firewall"""

    # CUSTOM_CA_NOT_WORKING: a CA file or directory replaces the OS store and still fails
    if status == "CUSTOM_CA_NOT_WORKING":
        return f"""
Solution:
---------
Verification uses {_describe_cert_source(diag)} instead of your OS
certificate store, and it still failed. Check:

  1. The file replaces the OS store, so it must hold BOTH your corporate
     root CA AND the public roots SEC.gov chains to:

{_combined_bundle_steps(diag)}

  2. Or verify against your OS certificate store instead: unset
     SSL_CERT_FILE / SSL_CERT_DIR, or

     from edgar import configure_http
     configure_http(use_system_certs=True)

  3. Last resort - disable verification:

     from edgar import configure_http
     configure_http(verify_ssl=False)"""

    # SSL_ENABLED: verifying against the OS store, the 6.0 default
    if category == SSLErrorCategory.CORPORATE_NETWORK:
        return f"""
Solutions:
----------
edgartools already verifies against your OS certificate store, so the
certificate your network presents is signed by a CA that store lacks.

1. RECOMMENDED - Ask IT to install your corporate root CA in the OS trust
   store (Keychain on macOS, the Windows certificate store, or the
   ca-certificates package on Linux). edgartools picks it up with no code change.

2. SECURE OPTION - Point SSL_CERT_FILE at a bundle holding the corporate CA
   and the public roots:

{_combined_bundle_steps(diag)}

3. LAST RESORT - Disable SSL verification:

   from edgar import configure_http
   configure_http(verify_ssl=False)

4. ASK IT - Request SEC.gov be added to SSL inspection bypass list"""

    elif category == SSLErrorCategory.EXPIRED:
        return """
Solutions:
----------

1. Verify your system clock is correct

2. If the issue persists, this may be a temporary SEC.gov issue

3. Last resort - disable SSL verification:

   from edgar import configure_http
   configure_http(verify_ssl=False)"""

    else:
        # Generic solution for other categories
        return f"""
Solution:
---------
edgartools verifies against your OS certificate store. If your network
re-signs HTTPS traffic, install its root CA in the OS trust store, or point
SSL_CERT_FILE at a bundle holding that CA and the public roots:

{_combined_bundle_steps(diag)}

If that doesn't work, disable SSL verification (last resort):

  from edgar import configure_http
  configure_http(verify_ssl=False)"""


class SSLVerificationError(TransportError):
    """
    Raised when SSL certificate verification fails.

    Provides detailed diagnostic information and targeted solutions based on:
    - Error category (corporate network, self-signed, expired, etc.)
    - Current configuration state (what user configured vs what's being used)
    - Whether there's a mismatch between configuration and actual client settings
    """

    def __init__(self, original_error, url):
        self.original_error = original_error
        self.url = url

        # Categorize the error
        self.category = _categorize_ssl_error(str(original_error))

        # Get diagnostic info
        self.diagnostic = _get_ssl_diagnostic()

        # Build message sections
        header = f"""
SSL Certificate Verification Failed
====================================

URL: {self.url}
Error: {str(self.original_error)}"""

        cause = _build_cause_section(self.category)
        diagnostic = _build_diagnostic_section(self.diagnostic)
        solution = _build_solution_section(self.category, self.diagnostic)

        footer = f"""
💡 Certificates are verified against: {_describe_cert_source(self.diagnostic)}.
   Add a corporate CA to the OS trust store, or point SSL_CERT_FILE at a bundle.
⚠️  Only disable SSL verification (verify_ssl=False) as a last resort.

Details: https://github.com/dgunning/edgartools/blob/main/docs/guides/ssl_verification.md"""

        message = f"{header}{cause}{diagnostic}{solution}{footer}"
        super().__init__(message)


# The errors that mean "we could not ask SEC", as opposed to "we asked and the
# answer is no". Every lookup that returns None for a missing record needs this
# distinction, because a bare None collapses the two into one value and the
# caller cannot tell an absent fund from an outage.
#
# It exists because they were being collapsed. `Fund.get_filings(series_only=True)`
# returned an EMPTY Filings during a network failure — indistinguishable from a
# series that has filed nothing, and with no fallback path to catch it, because
# returning the unfiltered trust there would be wrong (GH #888). Found by running
# the offline audit harness over the network-marked regression tests: six tests
# failed on `assert None is not None` instead of a connection error, which is the
# signature of a swallowed transport failure.
#
# Catch this tuple and re-raise BEFORE any `except Exception` that converts a
# failure into None.
#
# It is two entries rather than the four it started as, because the tree in
# edgar.exceptions (bead edgartools-07lk.10) absorbed the other three:
# TooManyRequestsError, SSLVerificationError and IdentityNotSetError are all
# TransportError subclasses now. IdentityNotSetError belongs under transport
# despite no request being made, because "no request can be made at all"
# reported as "not found" is the same lie in a different costume.
#
# Both families stay listed. `TransportError` is what the boundary wrap raises
# (unconditionally since 6.0); `HTTPError` still comes from any request made
# outside the six wrapped boundary functions. Keeping both means a call site
# written against this tuple does not depend on which path raised.
TRANSPORT_ERRORS = (
    HTTPError,        # httpx2 base: connect, read, timeout, protocol, status
    TransportError,   # ours: the wrapped era, plus 429 / SSL / identity always
)


# The subset of transport failures meaning "we never got an answer" — offline,
# DNS, timeout, connection reset. Callers that quietly degrade when the user is
# offline want exactly this set and not the rest of TRANSPORT_ERRORS: an SEC
# 404, an expired certificate or a missing identity are all answers of a kind,
# and swallowing them would hide a bug behind a plausible empty result.
UNREACHABLE_ERRORS = (
    TimeoutException, ConnectError, ReadTimeout,
    httpcore2.TimeoutException, httpcore2.ConnectError, httpcore2.NetworkError,
)


def is_unreachable(exc: BaseException) -> bool:
    """True when the request never reached SEC, in either error era.

    Outside the boundary wrap a failure is an httpx2 or httpcore2 type; through
    it, the same failure arrives as a `TransportError` carrying no status. Asking this
    function instead of naming types is what lets one `except` clause mean the
    same thing before and after the 6.0 flip.

    `SSLVerificationError` and `IdentityNotSetError` are excluded although they
    too carry no status. They are deterministic and user-fixable: retrying will
    not help, a fallback path will not help, and the diagnostic message each one
    carries is the entire value of raising it. Swallowing those as "offline"
    would throw away the only thing that tells the user what to change.

    `SECHTMLResponseError` is excluded too: SEC's server responded, with an error
    page instead of the submission text.
    """
    from edgar.sgml.sgml_parser import SECHTMLResponseError

    if isinstance(exc, (SSLVerificationError, IdentityNotSetError, SECHTMLResponseError)):
        return False
    if isinstance(exc, TransportError):
        return exc.status_code is None
    return isinstance(exc, UNREACHABLE_ERRORS)


def _request_url(exc: BaseException) -> Optional[str]:
    """The URL an httpx2 error was raised for, or None if it does not carry one."""
    # httpx2.RequestError.request RAISES RuntimeError when the request was never
    # attached, so this cannot be a getattr with a default.
    try:
        return str(exc.request.url)  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):
        return None


def _called_url(args, kwargs) -> Optional[str]:
    """The URL a boundary function was called with, as a fallback for the above.

    Every boundary function takes `url` either by keyword or as its first string
    positional — the async pair takes `client` ahead of it, which is not a str.
    """
    url = kwargs.get("url")
    if url is not None:
        return url
    return next((arg for arg in args if isinstance(arg, str)), None)


def _as_transport_error(exc: HTTPError, url: Optional[str]) -> TransportError:
    """Translate an httpx2 failure into our own vocabulary.

    Two outcomes, and the difference between them is the point: a status means
    SEC answered and refused, no status means we never got that far.
    """
    # Not every URL through here is an SEC one — the icon lookup in
    # reference/tickers.py fetches from GitHub through the same boundary — so
    # the message names the host it actually got instead of asserting EDGAR.
    url = _request_url(exc) or url
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return TransportError(
            f"HTTP {status} from {url}",
            suggestions=[
                "a 404 means the path is wrong — it is not the same as a filing that does not exist",
                "a 403 from SEC usually means the identity or the request rate was rejected",
            ],
            url=url,
            status_code=status,
        )
    return TransportError(
        f"Could not reach {url} ({type(exc).__name__}: {exc})",
        suggestions=[
            "check your network connection",
            "check https://www.sec.gov/ — EDGAR takes scheduled maintenance windows",
        ],
        url=url,
    )


def wrap_transport_errors(func):
    """Translate httpx2 failures into `TransportError` at the network boundary.

    APPLY THIS ABOVE `@retry`, NEVER BELOW IT. stamina decides whether to retry
    by testing the raised exception against `should_retry`, and `TransportError`
    is not in `RETRYABLE_EXCEPTIONS`. Wrapping inside the retried function would
    therefore translate the first attempt's timeout into a type stamina does not
    recognise and turn every retried request into a single-shot one — a silent
    reliability regression that no test asserting the exception type would
    notice. Outside the decorator, the translation only ever sees the exception
    that survived every attempt.

    Unconditional since 6.0 (edgartools-07lk.10); in 5.x it was gated on
    `EDGARTOOLS_STRICT_ERRORS`, because user code may have been catching
    `httpx2.HTTPError` around our calls. The original is always the `__cause__`, so `raise ... from e` keeps it
    reachable for debugging without putting an httpx2 type in any signature.
    """
    # inspect must see through stamina's and with_identity's wrappers.
    # isgeneratorfunction does not follow __wrapped__ on its own, and reading
    # the outermost wrapper instead would classify the generator boundary as a
    # plain function — which returns the generator without entering it, so the
    # except clause would never fire.
    target = inspect.unwrap(func)

    if inspect.iscoroutinefunction(target):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except HTTPError as e:
                raise _as_transport_error(e, _called_url(args, kwargs)) from e
        return wrapper

    if inspect.isgeneratorfunction(target):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                yield from func(*args, **kwargs)
            except HTTPError as e:
                raise _as_transport_error(e, _called_url(args, kwargs)) from e
        return wrapper

    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except HTTPError as e:
            raise _as_transport_error(e, _called_url(args, kwargs)) from e
    return wrapper


def is_redirect(response):
    return response.status_code in [301, 302]


def redirect_url(url, response) -> str:
    """Resolve a redirect's ``Location`` against the URL that produced it.

    ``Location`` may be relative (RFC 7231 7.1.2) and SEC uses that form:
    ``/about/opendatasetsshtmlinvestment_company`` 301s to a bare
    ``/data-research/...`` path. Following the header verbatim hands httpx2 a
    URL with no scheme, which fails with ``UnsupportedProtocol`` — the request
    never reaches the network, so callers see a hard error rather than a
    redirect. ``URL.join`` does RFC 3986 reference resolution, leaving absolute
    Locations untouched and giving protocol-relative ones the current scheme.
    """
    return str(URL(url).join(response.headers["Location"]))


def _get_retry_after(response: Response) -> Optional[int]:
    """
    Extract Retry-After header value from response.

    The Retry-After header can be either:
    - An integer (seconds to wait)
    - An HTTP date (when to retry)

    Returns:
        Number of seconds to wait, or None if header not present/parseable.
    """
    retry_after = response.headers.get("Retry-After")
    if not retry_after:
        return None

    # Try parsing as integer (seconds)
    try:
        return int(retry_after)
    except ValueError:
        pass

    # Try parsing as HTTP date
    try:
        from email.utils import parsedate_to_datetime
        retry_date = parsedate_to_datetime(retry_after)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        delta = retry_date - now
        return max(0, int(delta.total_seconds()))
    except (ValueError, TypeError):
        pass

    return None


def _apply_identity(identity, identity_callable, kwargs) -> str:
    """Resolve the identity and set it as the User-Agent in ``kwargs["headers"]``.

    An explicit identity wins, then the callable, then EDGAR_IDENTITY. A headers
    dict the caller passed is updated in place, as it always has been.
    """
    if identity is None:
        if identity_callable is not None:
            identity = identity_callable()
        else:
            identity = os.environ.get("EDGAR_IDENTITY")
    if identity is None:
        raise IdentityNotSetError()

    headers = kwargs.get("headers", {})
    headers["User-Agent"] = identity
    kwargs["headers"] = headers
    return identity


def with_identity(func):
    @wraps(func)
    def wrapper(url, identity=None, identity_callable=None, *args, **kwargs):
        identity = _apply_identity(identity, identity_callable, kwargs)
        return func(url, identity=identity, identity_callable=identity_callable, *args, **kwargs)

    return wrapper


def async_with_identity(func):
    # A plain function, not a coroutine function: a missing identity raises at
    # call time, before the caller awaits, exactly as `with_identity` does.
    @wraps(func)
    def wrapper(client, url, identity=None, identity_callable=None, *args, **kwargs):
        identity = _apply_identity(identity, identity_callable, kwargs)
        return func(client, url, identity=identity, identity_callable=identity_callable, *args, **kwargs)

    return wrapper


def _redirect_or_raise(url, response) -> Optional[str]:
    """Where a GET or POST response sends the request next.

    Raises `TooManyRequestsError` on a 429, returns the resolved Location on a
    301/302, and returns None when ``response`` is the final answer. Shared by
    the sync and async get/post functions so the two sides cannot drift apart.
    """
    if response.status_code == 429:
        raise TooManyRequestsError(url, retry_after=_get_retry_after(response))
    if is_redirect(response):
        return redirect_url(url, response)
    return None


@contextmanager
def _ssl_errors_as_verification_error(url):
    """Re-raise an SSL `ConnectError` as `SSLVerificationError`; any other passes through unchanged.

    It only intercepts the exception, so it wraps sync and async bodies alike.
    It runs inside `@retry`, as the try/except it replaced did; `should_retry`
    declines SSL errors, so the translation sees the first attempt's failure.
    """
    try:
        yield
    except ConnectError as e:
        if is_ssl_error(e):
            raise SSLVerificationError(e, url) from e
        raise


@wrap_transport_errors
@retry(
    on=should_retry,
    attempts=QUICK_RETRY_ATTEMPTS,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=QUICK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
@with_identity
def get_with_retry(url, identity=None, identity_callable=None, **kwargs):
    """
    Sends a GET request with retry functionality and identity handling.

    Args:
        url (str): The URL to send the GET request to.
        identity (str, optional): The identity to use for the request. Defaults to None.
        identity_callable (callable, optional): A callable that returns the identity. Defaults to None.
        **kwargs: Additional keyword arguments to pass to the underlying httpx2.Client.get() method.

    Returns:
        httpx2.Response: The response object returned by the GET request.

    Raises:
        TooManyRequestsError: If the response status code is 429 (Too Many Requests).
        SSLVerificationError: If SSL certificate verification fails.
        TransportError:
            any other httpx2 failure that survived every retry, with the original
            as its ``__cause__``.
    """
    return _get(get_with_retry, url, identity=identity, identity_callable=identity_callable, **kwargs)


@wrap_transport_errors
@retry(
    on=should_retry,
    attempts=QUICK_RETRY_ATTEMPTS,
    timeout=None,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=QUICK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
@with_identity
def get_with_retry_no_time_budget(url, identity=None, identity_callable=None, **kwargs):
    """
    `get_with_retry` bounded by attempts alone, for callers that raise the read timeout.

    `get_with_retry` also stops at stamina's default 45s total budget, so a request
    whose read timeout is 45s or more gets a single attempt (edgartools-9r9w). Here
    every one of the QUICK_RETRY_ATTEMPTS attempts runs, so the worst case is about
    five read timeouts plus ~15s of backoff. Pass the timeout as a kwarg, e.g.
    ``timeout=Timeout(90.0, connect=10.0)``.
    """
    return _get(get_with_retry_no_time_budget, url, identity=identity, identity_callable=identity_callable, **kwargs)


@wrap_transport_errors
@with_identity
def get_once(url, identity=None, identity_callable=None, **kwargs):
    """One GET attempt with no retries, through the shared client.

    For an optional refresh that has a local answer to fall back on, such as the
    live ticker file over the bundled one (GH #1588). Offline, `get_with_retry`
    spends about 16s in retries before it gives up, which there buys nothing.
    """
    return _get(get_once, url, identity=identity, identity_callable=identity_callable, **kwargs)


def _get(retry_fn, url, identity=None, identity_callable=None, **kwargs):
    """One GET attempt; a redirect is followed through `retry_fn` with the same kwargs."""
    with _ssl_errors_as_verification_error(url):
        with http_client() as client:
            response = client.get(url, **kwargs)
            next_url = _redirect_or_raise(url, response)
            if next_url is not None:
                return retry_fn(url=next_url, identity=identity, identity_callable=identity_callable, **kwargs)
            return response


@wrap_transport_errors
@retry(
    on=should_retry,
    attempts=QUICK_RETRY_ATTEMPTS,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=QUICK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
@async_with_identity
async def get_with_retry_async(client: AsyncClient, url, identity=None, identity_callable=None, **kwargs):
    """
    Sends an asynchronous GET request with retry functionality and identity handling.

    Args:
        url (str): The URL to send the GET request to.
        identity (str, optional): The identity to use for the request. Defaults to None.
        identity_callable (callable, optional): A callable that returns the identity. Defaults to None.
        **kwargs: Additional keyword arguments to pass to the underlying httpx2.AsyncClient.get() method.

    Returns:
        httpx2.Response: The response object returned by the GET request.

    Raises:
        TooManyRequestsError: If the response status code is 429 (Too Many Requests).
        SSLVerificationError: If SSL certificate verification fails.
        TransportError:
            any other httpx2 failure that survived every retry, with the original
            as its ``__cause__``.
    """
    with _ssl_errors_as_verification_error(url):
        response = await client.get(url, **kwargs)
        next_url = _redirect_or_raise(url, response)
        if next_url is not None:
            return await get_with_retry_async(
                client=client, url=next_url, identity=identity, identity_callable=identity_callable, **kwargs
            )
        return response


# httpx2 2.18 caps a decoded line at 1 MiB and raises DecodingError past it.
# Filing agents write a whole inline XBRL document on one line (the body of
# Apple's FY2024 10-K is a single line of 1,502,685 characters), so the cap is
# turned off.
# Versions before 2.18 have no cap and no parameter.
_ITER_LINES_HAS_LIMIT = "max_line_length" in inspect.signature(Response.iter_lines).parameters


def iter_response_lines(response: Response) -> Iterator[str]:
    """The lines of a streamed response, with no limit on line length."""
    if _ITER_LINES_HAS_LIMIT:
        return response.iter_lines(max_line_length=None)
    return response.iter_lines()


@wrap_transport_errors
@retry(
    on=should_retry,
    attempts=BULK_RETRY_ATTEMPTS,
    timeout=BULK_RETRY_TIMEOUT,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=BULK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
@with_identity
def stream_with_retry(url, identity=None, identity_callable=None, bypass_cache=False, **kwargs):
    """
    Sends a streaming GET request with retry functionality and identity handling.

    Args:
        url (str): The URL to send the streaming GET request to.
        identity (str, optional): The identity to use for the request. Defaults to None.
        identity_callable (callable, optional): A callable that returns the identity. Defaults to None.
        bypass_cache (bool): If True, bypass the HTTP cache for this request. Defaults to False.
        **kwargs: Additional keyword arguments to pass to the underlying httpx2.Client.stream() method.

    Yields:
        bytes: The bytes of the response content.

    Raises:
        TooManyRequestsError: If the response status code is 429 (Too Many Requests).
        SSLVerificationError: If SSL certificate verification fails.
        TransportError:
            any other httpx2 failure that survived every retry, with the original
            as its ``__cause__``.
    """
    try:
        client_cm = uncached_http_client() if bypass_cache else http_client()
        with client_cm as client:
            with client.stream("GET", url, **kwargs) as response:
                if response.status_code == 429:
                    raise TooManyRequestsError(url, retry_after=_get_retry_after(response))
                elif is_redirect(response):
                    response = stream_with_retry(redirect_url(url, response), identity=identity, identity_callable=identity_callable,
                                                bypass_cache=bypass_cache, **kwargs)
                    yield from response
                else:
                    yield response
    except ConnectError as e:
        if is_ssl_error(e):
            raise SSLVerificationError(e, url) from e
        raise


@wrap_transport_errors
@retry(
    on=should_retry,
    attempts=QUICK_RETRY_ATTEMPTS,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=QUICK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
@with_identity
def post_with_retry(url, data=None, json=None, identity=None, identity_callable=None, **kwargs):
    """
    Sends a POST request with retry functionality and identity handling.

    Args:
        url (str): The URL to send the POST request to.
        data (dict, optional): The data to include in the request body. Defaults to None.
        json (dict, optional): The JSON data to include in the request body. Defaults to None.
        identity (str, optional): The identity to use for the request. Defaults to None.
        identity_callable (callable, optional): A callable that returns the identity. Defaults to None.
        **kwargs: Additional keyword arguments to pass to the underlying httpx2.Client.post() method.

    Returns:
        httpx2.Response: The response object returned by the POST request.

    Raises:
        TooManyRequestsError: If the response status code is 429 (Too Many Requests).
        SSLVerificationError: If SSL certificate verification fails.
        TransportError:
            any other httpx2 failure that survived every retry, with the original
            as its ``__cause__``.
    """
    with _ssl_errors_as_verification_error(url):
        with http_client() as client:
            response = client.post(url, data=data, json=json, **kwargs)
            next_url = _redirect_or_raise(url, response)
            if next_url is not None:
                return post_with_retry(
                    next_url, data=data, json=json, identity=identity, identity_callable=identity_callable, **kwargs
                )
            return response


@wrap_transport_errors
@retry(
    on=should_retry,
    attempts=QUICK_RETRY_ATTEMPTS,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=QUICK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
@async_with_identity
async def post_with_retry_async(client: AsyncClient, url, data=None, json=None, identity=None, identity_callable=None, **kwargs):
    """
    Sends an asynchronous POST request with retry functionality and identity handling.

    Args:
        url (str): The URL to send the POST request to.
        data (dict, optional): The data to include in the request body. Defaults to None.
        json (dict, optional): The JSON data to include in the request body. Defaults to None.
        identity (str, optional): The identity to use for the request. Defaults to None.
        identity_callable (callable, optional): A callable that returns the identity. Defaults to None.
        **kwargs: Additional keyword arguments to pass to the underlying httpx2.AsyncClient.post() method.

    Returns:
        httpx2.Response: The response object returned by the POST request.

    Raises:
        TooManyRequestsError: If the response status code is 429 (Too Many Requests).
        SSLVerificationError: If SSL certificate verification fails.
        TransportError:
            any other httpx2 failure that survived every retry, with the original
            as its ``__cause__``.
    """
    with _ssl_errors_as_verification_error(url):
        response = await client.post(url, data=data, json=json, **kwargs)
        next_url = _redirect_or_raise(url, response)
        if next_url is not None:
            return await post_with_retry_async(
                client, next_url, data=data, json=json, identity=identity, identity_callable=identity_callable, **kwargs
            )
        return response


def inspect_response(response: Response):
    """
    Check if the response is successful and raise an exception if not.

    Accepts both 200 (OK) and 304 (Not Modified) as successful responses.
    304 indicates the cached content is still valid.

    This is the sixth network boundary, and it needs the same wrap as the five
    decorated functions: `raise_for_status()` raises httpx2's own
    `HTTPStatusError`, which would otherwise leak straight out of every caller
    that inspects a response after the fact.
    """
    if response.status_code not in (200, 304):
        try:
            response.raise_for_status()
        except HTTPError as e:
            raise _as_transport_error(e, str(response.url)) from e


def decode_content(content: bytes) -> str:
    """
    Decode the content of a file.
    """
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("latin-1")


@retry(
    on=should_retry,
    attempts=QUICK_RETRY_ATTEMPTS,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=QUICK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
def decompress_gzip_with_retry(url: str, as_text: bool) -> Union[str, bytes]:
    """
    Download and decompress a gzip file with retry logic.

    This handles cases where SEC serves corrupted gzip files that result in
    EOFError or BadGzipFile exceptions during decompression.

    Args:
        url: The URL of the gzip file to download
        as_text: Whether to return the content as text or bytes

    Returns:
        The decompressed content as text or bytes

    Raises:
        EOFError: If gzip decompression fails after all retries
        gzip.BadGzipFile: If the gzip file is invalid after all retries
    """
    # Download the file
    response = get_with_retry(url=url)
    inspect_response(response)

    # Validate content-length if available
    content_length = response.headers.get("Content-Length")
    actual_size = len(response.content)
    if content_length and int(content_length) != actual_size:
        logger.warning(
            "Content-Length mismatch for %s: expected %s, got %s",
            url, content_length, actual_size
        )

    # Decompress the gzip content
    binary_file = BytesIO(response.content)
    with gzip.open(binary_file, "rb") as f:
        file_content = f.read()
        if as_text:
            file_content = decode_content(file_content)

    return file_content


def save_or_return_content(content: Union[str, bytes], path: Optional[Union[str, Path]]) -> Union[str, bytes, None]:
    """
    Save the content to a specified path or return the content.

    Args:
        content (str or bytes): The content to save or return.
        path (str or Path, optional): The path where the content should be saved. If None, return the content.

    Returns:
        str or bytes or None: The content if not saved, or None if saved.
    """
    if path is not None:
        path = Path(path)

        # Determine if the path is a directory or a file
        if path.is_dir():
            file_name = "downloaded_file"  # Replace with logic to extract file name from URL if available
            file_path = path / file_name
        else:
            file_path = path

        # Save the file
        if isinstance(content, bytes):
            file_path.write_bytes(content)
        else:
            file_path.write_text(content)

        return None

    return content


def download_file(url: str, as_text: Optional[bool] = None, path: Optional[Union[str, Path]] = None) -> Union[str, bytes, None]:
    """
    Download a file from a URL.

    Args:
        url (str): The URL of the file to download.
        as_text (bool, optional): Whether to download the file as text or binary.
        path (str or Path, optional): The path where the file should be saved.
        If None, the default is determined based on the file extension. Defaults to None.

    Returns:
        str or bytes: The content of the downloaded file, either as text or binary data.
    """
    if as_text is None:
        # Set the default based on the file extension
        as_text = url.endswith(text_extensions)

    if not as_text:
        # Set the default to true if the url ends with a text extension
        as_text = any([url.endswith(ext) for ext in text_extensions])

    # Check if the content is gzip-compressed
    if url.endswith("gz"):
        # Use retry-enabled decompression for gzip files
        file_content = decompress_gzip_with_retry(url, as_text)
    else:
        response = get_with_retry(url=url)
        inspect_response(response)
        # If we explicitly asked for text or there is an encoding, try to return text
        if as_text:
            file_content = response.text
            # Should get here for jpg and PDFs
        else:
            file_content = response.content

    path = Path(path) if path else None
    if path and path.is_dir():
        path = path / os.path.basename(url)
    return save_or_return_content(file_content, path)


async def download_file_async(
    client: AsyncClient, url: str, as_text: Optional[bool] = None, path: Optional[Union[str, Path]] = None
) -> Union[str, bytes, None]:
    """
    Download a file from a URL asynchronously.

    Args:
        url (str): The URL of the file to download.
        as_text (bool, optional): Whether to download the file as text or binary.
            If None, the default is determined based on the file extension. Defaults to None.
        path (str or Path, optional): The path where the file should be saved.

    Returns:
        str or bytes: The content of the downloaded file, either as text or binary data.
    """
    if as_text is None:
        # Set the default based on the file extension
        as_text = url.endswith(text_extensions)

    response = await get_with_retry_async(client, url)
    inspect_response(response)

    if as_text:
        # Download as text
        return response.text
    else:
        # Download as binary
        content = response.content

        # Check if the content is gzip-compressed
        if response.headers.get("Content-Encoding") == "gzip":
            content = gzip.decompress(content)

    if path and path.is_dir():
        path = path / os.path.basename(url)

    return save_or_return_content(content, path)


CHUNK_SIZE = 4 * 1024 * 1024  # 4MB
CHUNK_SIZE_LARGE = 8 * 1024 * 1024  # 8MB for files > 500MB
CHUNK_SIZE_MEDIUM = 4 * 1024 * 1024  # 4MB for files > 100MB
CHUNK_SIZE_SMALL = 2 * 1024 * 1024  # 2MB for files <= 100MB
CHUNK_SIZE_DEFAULT = CHUNK_SIZE


@retry(
    on=should_retry,
    attempts=BULK_RETRY_ATTEMPTS,
    timeout=BULK_RETRY_TIMEOUT,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=BULK_WAIT_MAX,
    wait_jitter=0.5,  # Add jitter to avoid synchronized retries
    wait_exp_base=2  # Exponential backoff (doubles delay each retry)
)
@with_identity
async def stream_file(
    url: str, as_text: Optional[bool] = None, path: Optional[Union[str, Path]] = None, client: Optional[AsyncClient] = None,
    disable_progress: bool = False, **kwargs
) -> Union[str, bytes, None]:
    """
    Download a file from a URL asynchronously with progress bar using httpx2.

    Args:
        url (str): The URL of the file to download.
        as_text (bool, optional): Whether to download the file as text or binary.
            If None, the default is determined based on the file extension. Defaults to None.
        path (str or Path, optional): The path where the file should be saved.
        client: The httpx2.AsyncClient instance
        disable_progress (bool, optional): If True, suppress progress bar. Defaults to False.

    Returns:
        str or bytes: The content of the downloaded file, either as text or binary data.
    """
    if as_text is None:
        # Set the default based on the file extension
        as_text = url.endswith(text_extensions)

    # Create temporary directory for atomic downloads
    temp_dir = tempfile.mkdtemp(prefix="edgar_")
    temp_file = Path(temp_dir) / f"download_{uuid.uuid1()}"

    try:
        async with async_http_client(client, timeout=BULK_TIMEOUT, bypass_cache=True) as async_client:
            async with async_client.stream("GET", url) as response:
                inspect_response(response)
                total_size = int(response.headers.get("Content-Length", 0))

                if as_text:
                    # Download as text
                    content = await response.text()
                    return content
                else:
                    # Download as binary - select optimal chunk size first
                    if total_size > 0:
                        if total_size > 500 * 1024 * 1024:  # > 500MB
                            chunk_size = CHUNK_SIZE_LARGE
                        elif total_size > 100 * 1024 * 1024:  # > 100MB
                            chunk_size = CHUNK_SIZE_MEDIUM
                        else:  # <= 100MB
                            chunk_size = CHUNK_SIZE_SMALL
                    else:
                        # Unknown size, use default
                        chunk_size = CHUNK_SIZE_DEFAULT

                    progress_bar = tqdm(
                        total=total_size / (1024 * 1024),
                        unit="MB",
                        unit_scale=True,
                        unit_divisor=1024,
                        leave=False,  # Force horizontal display
                        position=0,  # Lock the position
                        dynamic_ncols=True,  # Adapt to terminal width
                        bar_format="{l_bar}{bar}| {n:.2f}/{total:.2f}MB [{elapsed}<{remaining}, {rate_fmt}]",
                        desc=f"Downloading {os.path.basename(url)}",
                        ascii=False,
                        disable=disable_progress,
                    )

                    # Always stream to temporary file
                    try:
                        with open(temp_file, "wb") as f:
                            # For large files, update progress less frequently to reduce overhead
                            update_threshold = 1.0 if total_size > 500 * 1024 * 1024 else 0.1  # MB
                            accumulated_mb = 0.0

                            async for chunk in response.aiter_bytes(chunk_size=chunk_size):
                                f.write(chunk)
                                chunk_mb = len(chunk) / (1024 * 1024)
                                accumulated_mb += chunk_mb

                                # Update progress bar only when threshold is reached
                                if accumulated_mb >= update_threshold:
                                    progress_bar.update(accumulated_mb)
                                    accumulated_mb = 0.0

                            # Update any remaining progress
                            if accumulated_mb > 0:
                                progress_bar.update(accumulated_mb)

                    finally:
                        progress_bar.close()

                # Handle the result based on whether path was provided
                if path is not None:
                    # Atomic move to final destination
                    final_path = Path(path)
                    if final_path.is_dir():
                        final_path = final_path / os.path.basename(url)

                    # Ensure parent directory exists
                    final_path.parent.mkdir(parents=True, exist_ok=True)

                    # Atomic move from temp to final location
                    shutil.move(str(temp_file), str(final_path))
                    return None
                else:
                    with open(temp_file, 'rb') as f:
                        content = f.read()
                    return content

    finally:
        # Clean up temporary directory
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception as e:
            logger.warning("Failed to clean up temporary directory %s: %s", temp_dir, e)


def download_json(data_url: str) -> dict:
    """
    Download JSON data from a URL.

    Args:
        data_url (str): The URL of the JSON data to download.

    Returns:
        dict: The parsed JSON data.
    """
    content = download_file(data_url, as_text=True)
    return json.loads(content)


def download_text(url: str) -> Optional[str]:
    # download_file with as_text=True returns str | None (not bytes)
    return cast(Optional[str], download_file(url, as_text=True))


async def download_json_async(client: AsyncClient, data_url: str) -> dict:
    """
    Download JSON data from a URL asynchronously.

    Args:
        data_url (str): The URL of the JSON data to download.

    Returns:
        dict: The parsed JSON data.
    """
    content = await download_file_async(client=client, url=data_url, as_text=True)
    return json.loads(content)


def download_text_between_tags(url: str, tag: str):
    """
    Download the content of a URL and extract the text between the tags
    This is mainly for reading the header of a filing

    :param url: The URL to download
    :param tag: The tag to extract the content from

    """
    tag_start = f"<{tag}>"
    tag_end = f"</{tag}>"
    is_header = False
    content = ""

    for response in stream_with_retry(url):
        for line in iter_response_lines(response):
            if line:
                # If line matches header_start, start capturing
                if line.startswith(tag_start):
                    is_header = True
                    continue  # Skip the current line as it's the opening tag

                # If line matches header_end, stop capturing
                elif line.startswith(tag_end):
                    break

                # If within header lines, add to header_content
                elif is_header:
                    content += line + "\n"  # Add a newline to preserve original line breaks
    return content


logger = logging.getLogger(__name__)


_BULK_STAGE_MARKER = ".edgartools-stage"
_BULK_STAGE_OWNER = b"edgartools-bulk-stage-v1\n"


@contextmanager
def _bulk_file_lock(path: Path, blocking: bool = True):
    """Keep a stable lock inode; never unlink a coordinator used by other calls."""
    with path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                # LK_LOCK stops after ten attempts. Match flock's blocking
                # semantics by retrying contention, while propagating other errors.
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as error:
                        if not blocking or error.errno != errno.EACCES:
                            raise
                        time.sleep(0.1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except OSError as error:
            if blocking or error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
            return
        try:
            yield True
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _bulk_is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _sweep_bulk_staging(directory: Path, local_dir: str):
    """Called under the coordinator; preserve active, unknown and recovery trees."""
    for candidate in directory.glob(f".{local_dir}-*"):
        marker = candidate / _BULK_STAGE_MARKER
        try:
            if _bulk_is_link(candidate) or not candidate.is_dir() or _bulk_is_link(marker):
                continue
            if marker.read_bytes() != _BULK_STAGE_OWNER or (candidate / "previous").exists():
                continue
            with _bulk_file_lock(marker, blocking=False) as acquired:
                if not acquired:
                    continue
            # Windows cannot remove the open lease file. The coordinator prevents
            # another call claiming this abandoned tree between unlock and removal.
            shutil.rmtree(candidate)
        except OSError:
            continue


@contextmanager
def _bulk_staging(directory: Path, local_dir: str):
    coordinator = directory / f".{local_dir}.lock"
    with _bulk_file_lock(coordinator):
        _sweep_bulk_staging(directory, local_dir)
        staging = Path(tempfile.mkdtemp(prefix=f".{local_dir}-", dir=directory))
        try:
            marker = staging / _BULK_STAGE_MARKER
            marker.write_bytes(_BULK_STAGE_OWNER)
            lease = _bulk_file_lock(marker)
            lease.__enter__()
        except BaseException:
            try:
                shutil.rmtree(staging)
            except OSError as error:
                logger.warning("Failed to remove uninitialised bulk staging %s: %s", staging, error)
            raise
    try:
        yield staging
    finally:
        with _bulk_file_lock(coordinator):
            lease.__exit__(None, None, None)
            if (staging / "previous").exists():
                logger.error("Bulk cache recovery retained at %s", staging / "previous")
            else:
                try:
                    shutil.rmtree(staging)
                except OSError as error:
                    logger.warning("Failed to remove bulk staging %s: %s", staging, error)


@asynccontextmanager
async def _part_lock(path: Path, poll: float = 0.2):
    """Hold ``path`` as the one writer of a part, without blocking the event loop.

    A download holds this lock for as long as it runs, often minutes, so it never
    waits in ``flock``: a second call for the same archive in the same event loop
    would stop the loop the first call needs to finish (GH #2093). It tries without
    blocking and sleeps between tries instead, saying once that it is waiting.
    """
    waiting = False
    while True:
        with _bulk_file_lock(path, blocking=False) as acquired:
            if acquired:
                yield
                return
        if not waiting:
            logger.info("Waiting for another bulk download to release %s", path)
            waiting = True
        await asyncio.sleep(poll)


def _content_range(value: Optional[str]) -> tuple[Optional[int], Optional[int]]:
    """Start and total length of a ``bytes start-end/total`` header, None where absent."""
    unit, _, spec = (value or "").partition(" ")
    span, _, total = spec.partition("/")
    start = span.partition("-")[0]
    if unit.lower() != "bytes":
        return None, None
    # A 416 sends ``bytes */total``: no start, only the length of the file.
    return int(start) if start.isdigit() else None, int(total) if total.isdigit() else None


def _resume_delay(stalls: int) -> float:
    """Seconds to wait before the next attempt; grows while attempts add nothing."""
    return min(RETRY_WAIT_INITIAL * 2**stalls, BULK_WAIT_MAX)


def _part_size(part_path: Path) -> int:
    """Bytes already received, 0 when there is no part."""
    return part_path.stat().st_size if part_path.exists() else 0


def _range_headers(offset: int, etag: str) -> dict[str, str]:
    """Request headers: ask for the rest only when the bytes on disk have a validator."""
    # Ranges apply to the bytes as sent, so ask for them unencoded.
    headers = {"Accept-Encoding": "identity"}
    if etag:
        # If-Range: a changed file comes back whole (200) instead of as a range
        # that would be appended to the bytes of the old one.
        headers.update({"Range": f"bytes={offset}-", "If-Range": etag})
    return headers


def _is_encoded(response: Response) -> bool:
    """True when the body has a ``Content-Encoding``, which the client decodes on the way in.

    Ranges count the bytes as sent, so decoded bytes on disk no longer line up with
    them. SEC honours ``Accept-Encoding: identity``; a proxy may not.
    """
    return response.headers.get("Content-Encoding", "identity").strip().lower() not in ("", "identity")


def _continues_part(response: Response, offset: int, etag: str) -> bool:
    """True when a 206 is the same file and starts where the part ends."""
    start, _ = _content_range(response.headers.get("Content-Range"))
    return bool(etag) and start == offset and response.headers.get("ETag", etag) == etag


def _already_complete(response: Response, offset: int, etag: str) -> bool:
    """True when a 416 says the part already holds the whole file.

    That happens when a call stops after the last byte lands but before the part is
    moved: the next call asks for ``bytes=<size>-``, which is past the end.
    """
    if response.status_code != 416 or not etag:
        return False
    _, total = _content_range(response.headers.get("Content-Range"))
    return total == offset and response.headers.get("ETag", etag) == etag


def _restart_reason(response: Response, offset: int, etag: str) -> Optional[str]:
    """Why the bytes on disk cannot be continued with this response, None when they can."""
    status = response.status_code
    if status == 206 and _is_encoded(response):
        return "encoded range, restarting"
    if status == 206 and not _continues_part(response, offset, etag):
        return "range mismatch, restarting"
    if status == 416 and offset:
        return "range not satisfiable, restarting"
    return None


def _write_plan(response: Response, url: str, offset: int) -> tuple[int, Optional[int], str]:
    """Where this response goes: ``(offset, total, file mode)``. Error statuses raise."""
    status = response.status_code
    if status == 206:
        return offset, _content_range(response.headers.get("Content-Range"))[1], "ab"
    if status == 200:
        # A decoded body is not as long as the encoded Content-Length.
        length = "" if _is_encoded(response) else response.headers.get("Content-Length", "")
        return 0, int(length) if length.isdigit() else None, "wb"
    inspect_response(response)
    raise TransportError(f"HTTP {status} from {url}", url=url, status_code=status)


def _record_validator(response: Response, etag_path: Path) -> None:
    """Keep the ETag of a fresh download beside the part.

    A weak ETag cannot be used with If-Range, and an encoded body is decoded on disk,
    so in either case the part is not resumed.
    """
    etag = response.headers.get("ETag", "")
    if etag and not etag.startswith("W/") and not _is_encoded(response):
        etag_path.write_text(etag, encoding="utf-8")
    else:
        etag_path.unlink(missing_ok=True)


def _shortfall(part_path: Path, total: Optional[int]) -> Optional[str]:
    """None once the part holds the whole file, otherwise why not. A part longer than the file is dropped."""
    size = _part_size(part_path)
    if total is None or size == total:
        return None
    if size > total:
        part_path.unlink(missing_ok=True)
        return "longer than the file, restarting"
    return "incomplete response"


async def _fetch_part(url: str, part_path: Path, etag_path: Path, client: Optional[AsyncClient], progress: tqdm) -> Optional[str]:
    """Make one request, appending to ``part_path``.

    Returns None once the part holds the whole file, otherwise the reason it does not.
    """
    offset = _part_size(part_path)
    etag = etag_path.read_text(encoding="utf-8") if offset and etag_path.exists() else ""
    async with async_http_client(client, timeout=BULK_TIMEOUT, bypass_cache=True) as async_client:
        async with async_client.stream("GET", url, headers=_range_headers(offset, etag)) as response:
            if _already_complete(response, offset, etag):
                return None
            reason = _restart_reason(response, offset, etag)
            if reason:
                # Never append bytes to the wrong place: start again from zero.
                part_path.unlink(missing_ok=True)
                return reason
            offset, total, mode = _write_plan(response, url, offset)
            progress.reset(total=total)
            progress.update(offset)
            with part_path.open(mode) as handle:
                if mode == "wb":
                    # Record the validator only once the old bytes are gone.
                    _record_validator(response, etag_path)
                # No chunk size: bytes are written as they arrive, so a dropped
                # connection loses nothing already received.
                async for chunk in response.aiter_bytes():
                    handle.write(chunk)
                    progress.update(len(chunk))
    return _shortfall(part_path, total)


@with_identity
async def _download_resumable(
    url: str, path: Union[str, Path], part_path: Path, client: Optional[AsyncClient] = None, disable_progress: bool = False, **kwargs
) -> None:
    """Download ``url`` into ``path``, resuming from ``part_path`` after a dropped connection.

    The bytes received so far stay in ``part_path`` and a sidecar
    ``<part_path>.etag`` holds the ETag they belong to. Each retry, and each later
    call given the same ``part_path``, asks only for the rest. Only a complete file
    is moved to ``path``; on failure the part stays for the next call.
    """
    destination = Path(path)
    if destination.is_dir():
        destination = destination / os.path.basename(url)
    etag_path = part_path.with_name(part_path.name + ".etag")
    stalls = attempts = failures = 0
    with tqdm(
        unit="B",
        unit_scale=True,
        unit_divisor=1024,
        leave=False,
        dynamic_ncols=True,
        desc=f"Downloading {os.path.basename(url)}",
        disable=disable_progress,
    ) as progress:
        while True:
            attempts += 1
            before = _part_size(part_path)
            error = None
            try:
                reason = await _fetch_part(url, part_path, etag_path, client, progress)
            except Exception as exc:
                if not should_retry(exc):
                    raise
                error, reason = exc, f"{type(exc).__name__}: {exc}"
            if reason is None:
                break
            after = _part_size(part_path)
            stalls = 0 if after > before else stalls + 1
            # An attempt that adds bytes without an error is a server sending the
            # file in pieces, so it does not count against the cap.
            if error is not None or after <= before:
                failures += 1
            if stalls >= BULK_RESUME_STALLS or failures >= BULK_RESUME_ATTEMPTS:
                if error is not None:
                    raise error
                raise TransportError(f"Could not download {url} after {attempts} attempts: {reason}", url=url)
            logger.info("Resuming %s from byte %d (attempt %d): %s", url, after, attempts + 1, reason)
            await asyncio.sleep(_resume_delay(stalls))
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(part_path, destination)
    etag_path.unlink(missing_ok=True)


@retry(
    on=should_retry,
    attempts=BULK_RETRY_ATTEMPTS,
    timeout=BULK_RETRY_TIMEOUT,
    wait_initial=RETRY_WAIT_INITIAL,
    wait_max=BULK_WAIT_MAX,
    wait_jitter=0.5,
    wait_exp_base=2
)
async def download_bulk_data(
        url: str,
        data_directory: Optional[Path] = None,
        client: Optional[AsyncClient] = None,
        disable_progress: bool = False,
        preserve_existing_filings: bool = False,
) -> Path:
    """
    Download and extract bulk data from zip or tar.gz archives

    A refresh replaces the whole ``data_directory/<archive name>`` directory. It never
    leaves a mix of old and new files, but the swap is two renames, so a reader that
    looks between them briefly finds no directory.

    A dropped connection does not start the download over: the bytes received stay
    in ``data_directory/<archive name>.part`` and the next attempt, or the next call,
    asks only for the rest.

    Args:
        client: The httpx2.AsyncClient instance
        url: URL to download from (e.g. "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip")
        data_directory: Base directory for downloads
        disable_progress: If True, suppress progress bars. Defaults to False.
        preserve_existing_filings: Keep existing .nc and .nc.gz files absent from
            the archive, for incremental filtered filing downloads.

    Returns:
        Path to the directory containing the extracted data

    Raises:
        ValueError: If the URL or filename is invalid
        IOError: If there are file system operation failures
        zipfile.BadZipFile: If the downloaded zip file is corrupted
        tarfile.TarError: If the downloaded tar.gz file is corrupted
    """
    if not url:
        raise ValueError("Data URL cannot be empty")

    # Get the data directory if not provided
    if data_directory is None:
        data_directory = get_edgar_data_directory()

    filename = os.path.basename(url)
    if not filename:
        raise ValueError("Invalid URL - cannot extract filename")

    local_dir = filename.split(".")[0]
    destination_path = data_directory / local_dir
    data_directory.mkdir(parents=True, exist_ok=True)
    # Stage beside the cache so the final swap is a same-filesystem rename.
    staging = _bulk_staging(data_directory, local_dir)
    staging_path = staging.__enter__()
    download_filename = staging_path / filename
    download_path = staging_path / local_dir

    try:
        download_path.mkdir()
        # Download the file. The partial download sits beside the cache rather than in
        # staging, which every attempt recreates, so a retry or a later call resumes
        # it instead of starting over. Its own lock keeps one writer per part; the
        # coordinator is not held across the download, which can take hours.
        try:
            async with _part_lock(data_directory / f".{filename}.part.lock"):
                await _download_resumable(url, client=client, path=staging_path,
                                          part_path=data_directory / f"{filename}.part",
                                          disable_progress=disable_progress)
        except Exception as e:
            raise IOError(f"Failed to download file: {e}") from e

        # Extract based on file extension
        try:
            if filename.endswith(".zip"):
                with zipfile.ZipFile(download_filename, "r") as z:
                    # Calculate total size for progress bar
                    total_size = sum(info.file_size for info in z.filelist)
                    extracted_size = 0

                    with tqdm(total=total_size, unit="B", unit_scale=True, desc="Extracting", disable=disable_progress) as pbar:
                        for info in z.filelist:
                            z.extract(info, download_path)
                            extracted_size += info.file_size
                            pbar.update(info.file_size)

            elif any(filename.endswith(ext) for ext in (".tar.gz", ".tgz")):
                if not hasattr(tarfile, "tar_filter"):
                    raise RuntimeError("Extracting bulk tar archives safely requires Python 3.11.4 or later")
                with tarfile.open(download_filename, "r:gz") as tar:
                    # Security check for tar files to prevent path traversal
                    root = download_path.resolve()

                    def is_within_directory(target: Path) -> bool:
                        try:
                            return os.path.commonpath([root, target.resolve()]) == str(root)
                        except ValueError:
                            return False

                    members = tar.getmembers()
                    if any(not (member.isfile() or member.isdir()) for member in members):
                        raise ValidationError("Bulk archives must contain regular files and directories")
                    total_size = sum(member.size for member in members)

                    with tqdm(total=total_size, unit="B", unit_scale=True, desc="Extracting", disable=disable_progress) as pbar:
                        for member in members:
                            # Check for path traversal
                            member_path = os.path.join(str(download_path), member.name)
                            if not is_within_directory(Path(member_path)):
                                raise ValueError(f"Attempted path traversal in tar file: {member.name}")
                            # Python before 3.11.17 and 3.12.15 creates the parent "nested/.." of
                            # "nested/../x" literally and fails, so extract the normalised name.
                            member.name = posixpath.normpath(member.name)

                            # Extract file and update progress
                            tar.extract(member, str(download_path), filter="tar")
                            pbar.update(member.size)
            else:
                raise ValueError(f"Unsupported file format: {filename}")

        except (zipfile.BadZipFile, tarfile.TarError) as e:
            raise type(e)(f"Failed to extract archive {filename}: {e}") from e

        finally:
            # Always try to clean up the archive file, but don't fail if we can't
            try:
                if download_filename.exists():
                    download_filename.unlink()
            except Exception as e:
                logger.warning("Failed to delete archive file %s: %s", download_filename, e)

        # Tar links and special files are refused before extraction above. ZipFile.extract
        # cannot create links, so this check is a backstop for what reached the disk.
        if any(member.is_symlink() for member in download_path.rglob("*")):
            raise ValidationError("Bulk archives must contain regular files and directories")

        # Swap whole directories so the cache never holds a mix of old and new files:
        # move the old tree into staging, move the new tree into place, and restore the
        # old tree if that fails. Staging cleanup then deletes the old tree. Between the
        # two renames the directory is briefly absent (see the docstring).
        previous_path = staging_path / "previous"
        with _bulk_file_lock(data_directory / f".{local_dir}.lock"):
            if preserve_existing_filings and destination_path.exists():
                if _bulk_is_link(destination_path):
                    raise ValidationError("Existing filing directory must not be a link")
                for existing in destination_path.iterdir():
                    if existing.name.endswith((".nc", ".nc.gz")):
                        if _bulk_is_link(existing) or not existing.is_file():
                            raise ValidationError("Existing filings must be regular files")
                        preserved = download_path / existing.name
                        if not preserved.exists():
                            shutil.copy2(existing, preserved)
            if destination_path.exists():
                os.replace(destination_path, previous_path)
            try:
                os.replace(download_path, destination_path)
            except BaseException:
                if previous_path.exists():
                    try:
                        os.replace(previous_path, destination_path)
                    except OSError:
                        logger.exception("Failed to restore bulk cache; recover from %s", previous_path)
                raise
            if previous_path.exists():
                shutil.rmtree(previous_path)
        return destination_path

    finally:
        try:
            staging.__exit__(None, None, None)
        except Exception as cleanup_error:
            logger.error("Failed to clean up after error: %s", cleanup_error)


def download_datafile(data_url: str, local_directory: Optional[Path] = None) -> Path:
    """Download a file to the local storage directory"""
    filename = os.path.basename(data_url)
    # Create the directory if it doesn't exist
    local_directory = local_directory or get_edgar_data_directory()
    if not local_directory.exists():
        local_directory.mkdir()

    download_filename = local_directory / filename
    download_file(data_url, path=download_filename)
    return download_filename
