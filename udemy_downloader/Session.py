import logging
import time
from http.cookiejar import CookieJar

from curl_cffi import requests

from udemy_downloader.constants import HEADERS, LOGGER_NAME, VISIT_URL

logger = logging.getLogger(LOGGER_NAME)

# status codes worth retrying: rate limits and transient server errors
RETRY_STATUSES = (429, 500, 502, 503, 504)
# keep the worst case bounded: at most 5 attempts, a capped per-wait backoff,
# and a deadline measured from before the first request that covers both the
# request timeouts and the waits, so one dead request cannot stall the run
MAX_ATTEMPTS = 5
MAX_BACKOFF = 30.0
RETRY_DEADLINE = 120.0


class Session(object):
    def __init__(self, headers=None):
        # impersonate a real browser's TLS fingerprint to get past Cloudflare
        self._session = requests.Session(impersonate="chrome120")
        headers = dict(HEADERS if headers is None else headers)
        # the impersonated browser supplies its own User-Agent
        headers.pop("User-Agent", None)
        self._session.headers.update(headers)
        # alias the live session headers so updates are sent with requests
        self._headers = self._session.headers

    def visit(self, portal_name: str) -> bool:
        """Make a visit request to pick up the Cloudflare cookies before using the API"""
        url = VISIT_URL.format(portal_name=portal_name)
        logger.info(f"Visiting {url} to clear Cloudflare...")
        try:
            r = self._session.get(url, timeout=120)
        except requests.exceptions.RequestException as e:
            logger.error(f"Request Exception: {e}")
            return False

        if "challenge-platform" in r.text or "<title>Just a moment...</title>" in r.text:
            logger.error("Cloudflare Challenge triggered. Fingerprint failed.")
            return False
        if not r.ok:
            logger.error(f"Visit request failed: {r.status_code}")
            return False
        logger.debug("Visit request successful")
        return True

    def _set_auth_headers(self, bearer_token=""):
        self._headers["Authorization"] = "Bearer {}".format(bearer_token)
        self._headers["X-Udemy-Authorization"] = "Bearer {}".format(bearer_token)

    def _retry_delay(self, response, attempt):
        # honor Retry-After for rate limits and busy servers when present
        if response is not None and response.status_code in (429, 503):
            retry_after = (response.headers or {}).get("Retry-After")
            if retry_after:
                try:
                    return max(1.0, float(retry_after))
                except ValueError:
                    pass
        return 1.5 * attempt

    def _get(self, url, params=None):
        deadline = time.monotonic() + RETRY_DEADLINE
        response = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(f"Giving up on {url}: retry deadline exceeded")
                break
            try:
                # each request gets whatever time is left in the deadline, so
                # a slow request cannot push the total past it
                response = self._session.get(
                    url, params=params, timeout=min(120, remaining)
                )
            except requests.exceptions.RequestException as error:
                logger.warning(
                    f"Connection error: {error}, retrying "
                    f"(attempt {attempt}/{MAX_ATTEMPTS})..."
                )
            else:
                if response.status_code not in RETRY_STATUSES:
                    if not response.ok:
                        logger.error(
                            f"Failed request {url}: {response.status_code} {response.reason}"
                        )
                    return response

            if attempt >= MAX_ATTEMPTS:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(f"Giving up on {url}: retry deadline exceeded")
                break
            delay = min(self._retry_delay(response, attempt), remaining, MAX_BACKOFF)
            time.sleep(delay)

        # all retries failed; return the last response if one arrived
        if response is not None:
            return response
        raise requests.exceptions.RequestException(
            f"Failed to fetch {url} after {MAX_ATTEMPTS} attempts"
        )

    def _post(self, url, data, redirect=True):
        r = self._session.post(url, data=data, allow_redirects=redirect, timeout=120)
        if not r.ok:
            logger.debug(f"Response body: {r.text}")
            raise Exception(f"{r.status_code} {r.reason}")
        return r

    def set_cookiejar(self, cookiejar: CookieJar):
        self._session.cookies.update(cookiejar)

    def terminate(self):
        self._session.close()
