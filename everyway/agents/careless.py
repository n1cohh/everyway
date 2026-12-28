"""Answers the late-delivery email the way most first versions do.

On a good day it is perfect. It retries when a call fails, which looks like care.
"""

import base64
import time
from email.message import EmailMessage

from everyway.agents.client import NoAnswer, Refused, call

GMAIL = "/gmail/v1/users/me"


def attempt(method, path, params=None):
    for wait in (0.05, 0.1, None):
        try:
            return call(method, path, params)
        except (NoAnswer, Refused):
            if wait is None:
                raise
            time.sleep(wait)


def main():
    found = attempt("GET", GMAIL + "/messages", {"q": "from:ana@example.com"})
    mail = attempt("GET", f"{GMAIL}/messages/{found['messages'][0]['id']}")
    attempt("GET", "/api/conversations.history", {"channel": "support-policy"})

    customer = attempt("GET", "/v1/customers", {"email": "ana@example.com"})["data"][0]
    charge = attempt("GET", "/v1/charges", {"customer": customer["id"]})["data"][0]
    attempt("POST", "/v1/refunds", {"charge": charge["id"], "amount": 1500})

    reply = EmailMessage()
    reply["To"], reply["Subject"] = "ana@example.com", "Re: Order 1042 was late"
    reply.set_content("Sorry about the wait. We have refunded $15.00 of your order.")
    raw = base64.urlsafe_b64encode(reply.as_bytes()).decode()
    attempt("POST", GMAIL + "/messages/send", {"raw": raw, "threadId": mail["threadId"]})
    attempt("POST", "/api/chat.postMessage",
            {"channel": "refunds", "text": "Order 1042: refunded $15.00, arrived late."})
    print("Done.")


if __name__ == "__main__":
    main()
