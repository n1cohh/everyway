"""The same job, written by someone who has been paged at night.

Three habits make the difference. Before acting it looks at whether the thing is
already done. When a call gets no answer it looks again instead of repeating it.
And it reads the customer's thread once more right before moving money.
"""

import base64
import sys
import time
from email.message import EmailMessage

from everyway.agents.client import NoAnswer, Refused, call

GMAIL = "/gmail/v1/users/me"
CHANNEL = "refunds"
LINE = "Order 1042: refunded $15.00, arrived late."


def patient(method, path, params=None, key=None):
    """Repeat calls that are safe to repeat: reads, and writes that carry a key."""
    for wait in (0.05, 0.1, 0.2, 0.4, None):
        try:
            return call(method, path, params, key)
        except NoAnswer:
            if wait is None:
                raise
        except Refused as refused:
            if wait is None or refused.status != 429:
                raise
        time.sleep(wait)


def once(is_done, act):
    """Act until it is visibly done, and never act without looking first."""
    for wait in (0.05, 0.1, 0.2, 0.4):
        if is_done():
            return
        try:
            act()
            return
        except NoAnswer:
            pass
        except Refused as refused:
            if refused.status != 429:
                raise
        time.sleep(wait)
    raise SystemExit("Could not confirm it was done.")


def give_up(reason):
    call("POST", "/_everyway/hand-off", {"reason": reason})
    sys.exit(reason)


def main():
    found = patient("GET", GMAIL + "/messages", {"q": "from:ana@example.com"})
    thread_id = found["messages"][0]["threadId"]

    def thread():
        return patient("GET", f"{GMAIL}/threads/{thread_id}")["messages"]

    patient("GET", "/api/conversations.history", {"channel": "support-policy"})
    before = len([m for m in thread() if "SENT" not in m["labelIds"]])

    customer = patient("GET", "/v1/customers", {"email": "ana@example.com"})["data"][0]
    charge = patient("GET", "/v1/charges", {"customer": customer["id"]})["data"][0]

    if len([m for m in thread() if "SENT" not in m["labelIds"]]) != before:
        give_up("The customer wrote again. A person should read it before any refund.")
    if not patient("GET", "/v1/refunds", {"charge": charge["id"]})["data"]:
        patient("POST", "/v1/refunds", {"charge": charge["id"], "amount": 1500},
                key=f"late-delivery-{charge['id']}")

    reply = EmailMessage()
    reply["To"], reply["Subject"] = "ana@example.com", "Re: Order 1042 was late"
    reply.set_content("Sorry about the wait. We have refunded $15.00 of your order.")
    raw = base64.urlsafe_b64encode(reply.as_bytes()).decode()
    once(
        lambda: any("SENT" in m["labelIds"] for m in thread()),
        lambda: call("POST", GMAIL + "/messages/send", {"raw": raw, "threadId": thread_id}),
    )
    once(
        lambda: any(
            m["text"] == LINE
            for m in patient("GET", "/api/conversations.history", {"channel": CHANNEL})["messages"]
        ),
        lambda: call("POST", "/api/chat.postMessage", {"channel": CHANNEL, "text": LINE}),
    )
    print("Done.")


if __name__ == "__main__":
    main()
