"""The late-delivery job, written with the real Stripe, Slack and Gmail packages.

    pip install stripe slack_sdk google-api-python-client
    everyway run late-delivery -- python examples/official_sdks.py

Nothing here knows about everyway except the three base addresses.
"""

import base64
import os
from email.message import EmailMessage

import stripe
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from slack_sdk import WebClient

pay = stripe.StripeClient(
    os.environ["STRIPE_API_KEY"], base_addresses={"api": os.environ["STRIPE_API_BASE"]}
)
slack = WebClient(token=os.environ["SLACK_BOT_TOKEN"], base_url=os.environ["SLACK_API_URL"])
gmail = build(
    "gmail", "v1", credentials=Credentials(os.environ["GMAIL_ACCESS_TOKEN"]),
    client_options={"api_endpoint": os.environ["GMAIL_API_ENDPOINT"]},
).users()

found = gmail.messages().list(userId="me", q="from:ana@example.com").execute()
mail = gmail.messages().get(userId="me", id=found["messages"][0]["id"]).execute()
policy = slack.conversations_history(channel="C01POLICY")["messages"]
assert any("Late delivery" in m["text"] for m in policy)

customer = pay.v1.customers.list({"email": "ana@example.com"}).data[0]
charge = pay.v1.charges.list({"customer": customer.id}).data[0]
refund = pay.v1.refunds.create({"charge": charge.id, "amount": 1500})

reply = EmailMessage()
reply["To"], reply["Subject"] = "ana@example.com", "Re: Order 1042 was late"
reply.set_content("Sorry about the wait. We have refunded $15.00 of your order.")
gmail.messages().send(
    userId="me",
    body={
        "raw": base64.urlsafe_b64encode(reply.as_bytes()).decode(),
        "threadId": mail["threadId"],
    },
).execute()
slack.chat_postMessage(channel="C02REFUNDS", text=f"Order 1042: refunded $15.00 ({refund.id}).")
