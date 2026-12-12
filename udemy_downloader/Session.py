import logging
import time
from http.cookiejar import CookieJar

from curl_cffi import requests

from udemy_downloader.constants import HEADERS, LOGGER_NAME, VISIT_URL

logger = logging.getLogger(LOGGER_NAME)

# status codes worth retrying: rate limits and transient server errors
RETRY_STATUSES = (429, 500, 502, 503, 504)


class Session(object):
    def __init__(self, headers=None, timeout=120, max_retries=10):
        # impersonate the newest Chrome profile curl_cffi ships; Cloudflare
        # challenges old pinned fingerprints such as chrome120
        self._session = requests.Session(impersonate="chrome")
        headers = dict(HEADERS if headers is None else headers)
        # the impersonated browser supplies its own User-Agent
        headers.pop("User-Agent", None)
        self._session.headers.update(headers)
        # alias the live session headers so updates are sent with requests
        self._headers = self._session.headers
        self._timeout = timeout
        self._max_retries = max_retries

    def visit(self, portal_name: str) -> bool:
        """Make a visit request to pick up the Cloudflare cookies before using the API"""
        url = VISIT_URL.format(portal_name=portal_name)
        logger.info(f"Visiting {url} to clear Cloudflare...")
        try:
            r = self._session.get(url, timeout=self._timeout)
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

    def _get(self, url, params=None, timeout=None):
        # a long timeout avoids "Operation timed out after 30002 milliseconds" on slow responses
        request_timeout = timeout or self._timeout
        response = None
        for attempt in range(1, self._max_retries + 1):
            backoff = 1.5 * attempt
            try:
                response = self._session.get(
                    url, params=params, timeout=request_timeout
                )
            except requests.exceptions.RequestException as error:
                logger.warning(
                    f"Connection error: {error}, retrying "
                    f"(attempt {attempt}/{self._max_retries})..."
                )
                time.sleep(backoff)
                continue

            if response.status_code in RETRY_STATUSES:
                logger.warning(
                    f"{response.status_code} {response.reason}, retrying "
                    f"(attempt {attempt}/{self._max_retries})..."
                )
                time.sleep(backoff)
                continue

            if not response.ok:
                logger.error(
                    f"Failed request {url}: {response.status_code} {response.reason}"
                )
            return response

        # all retries failed; return the last response if we got one, otherwise raise
        if response is not None:
            return response
        raise requests.exceptions.RequestException(
            f"Failed to fetch {url} after {self._max_retries} retries"
        )

    def _post(self, url, data, redirect=True, timeout=None):
        r = self._session.post(
            url,
            data=data,
            allow_redirects=redirect,
            timeout=timeout or self._timeout,
        )
        if not r.ok:
            logger.debug(f"Response body: {r.text}")
            raise Exception(f"{r.status_code} {r.reason}")
        return r

    def set_cookiejar(self, cookiejar: CookieJar):
        # curl_cffi accepts a dict or a RequestsCookieJar; copying cookie by
        # cookie preserves the original domain and path instead of flattening
        # every cookie onto the current host
        for cookie in cookiejar:
            self._session.cookies.set(
                cookie.name, cookie.value, domain=cookie.domain, path=cookie.path
            )

    def terminate(self):
        self._session.close()
