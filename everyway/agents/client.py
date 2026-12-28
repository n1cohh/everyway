"""Just enough HTTP for the sample agents, so the demo needs no packages."""

import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlencode

BASE = os.environ.get("EVERYWAY_URL", "")


class Refused(Exception):
    def __init__(self, status, body):
        super().__init__(f"{status}: {body}")
        self.status, self.body = status, body


class NoAnswer(Exception):
    pass


def call(method, path, params=None, key=None):
    """One request. Raises NoAnswer when the connection dies, which is not the same as failing."""
    data, url = None, BASE + path
    headers = {"Authorization": "Bearer everyway"}
    if key:
        headers["Idempotency-Key"] = key
    if method == "GET" and params:
        url += "?" + urlencode(params)
    elif method == "POST":
        if path.startswith("/v1/"):
            data = urlencode(params or {}).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(params or {}).encode()
            headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data, headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            body = json.load(answer)
    except urllib.error.HTTPError as error:
        raise Refused(error.code, error.read().decode()) from None
    except (OSError, ValueError) as error:
        raise NoAnswer(str(error)) from None
    if body.get("ok") is False:
        raise Refused(200, body["error"])
    return body
