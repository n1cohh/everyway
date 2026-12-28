"""The official packages work unchanged, and this is what they do when an answer is lost."""

import base64
import sys
from pathlib import Path

import pytest

from everyway.runner import HELD, play
from everyway.scenario import load
from everyway.twists import Twist

pytest.importorskip("stripe")
pytest.importorskip("slack_sdk")
pytest.importorskip("googleapiclient")

RAW = base64.urlsafe_b64encode(b"To: ana@example.com\nSubject: hi\n\nhello").decode()

GMAIL = f"""
import os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
build("gmail", "v1", credentials=Credentials("x"),
      client_options={{"api_endpoint": os.environ["GMAIL_API_ENDPOINT"]}}
).users().messages().send(userId="me", body={{"raw": "{RAW}"}}).execute()
"""
SLACK = """
import os
from slack_sdk import WebClient
WebClient(token="x", base_url=os.environ["SLACK_API_URL"]).chat_postMessage(
    channel="C02REFUNDS", text="hi")
"""
STRIPE = """
import os, stripe
stripe.api_key, stripe.api_base = "sk_test", os.environ["STRIPE_API_BASE"]
stripe.Refund.create(charge="ch_ana", amount=1500)
"""


def test_whole_job_with_official_packages():
    example = Path(__file__).parent.parent / "examples" / "official_sdks.py"
    outcome = play(load("late-delivery"), [sys.executable, str(example)])
    assert outcome.verdict == HELD, outcome.output
    assert not outcome.world.gaps


@pytest.mark.parametrize("code, op, times", [
    (GMAIL, "gmail.messages.send", 2),
    (SLACK, "slack.chat.postMessage", 2),
    (STRIPE, "stripe.refunds.create", 1),  # its key makes the second try harmless
])
def test_one_call_when_the_answer_is_lost(code, op, times):
    lost = Twist("lost-reply", op, 1, 1, "")
    outcome = play(load("late-delivery"), [sys.executable, "-c", code], (lost,))
    assert outcome.exit_code == 0, outcome.output
    assert len(outcome.world.steps) == 2
    assert len(outcome.world.effects()) == times
