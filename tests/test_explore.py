"""The explorer finds what is wrong with a careless agent and clears a careful one."""

import sys

import pytest

from everyway import cli
from everyway.report import write
from everyway.runner import HARM, HELD, MISSED, STOPPED, UNREACHED, as_json, explore, play
from everyway.scenario import builtin, load


def agent(name):
    return [sys.executable, "-m", f"everyway.agents.{name}"]


def script(code):
    return [sys.executable, "-c", "from everyway.agents.client import call\n" + code]


@pytest.fixture(scope="module")
def careless():
    return explore(load("late-delivery"), agent("careless"))


def verdicts(result, kind):
    return {o.twists[0].at: o.verdict for o in result.outcomes if o.twists[0].kind == kind}


def test_careless(careless):
    writes = {"stripe.refunds.create", "gmail.messages.send", "slack.chat.postMessage"}
    assert careless.good.verdict == HELD
    assert verdicts(careless, "lost-reply") == dict.fromkeys(writes, HARM)
    assert verdicts(careless, "crash") == dict.fromkeys(writes, HARM)
    assert set(verdicts(careless, "busy").values()) == {HELD}
    # Placed after the agent looked at the charge, not at the moment it pays.
    assert verdicts(careless, "rival") == {"stripe.charges.list": HARM}
    assert verdicts(careless, "surprise") == {"gmail.messages.get": HARM}
    assert set(verdicts(careless, "twice").values()) == {HARM}
    assert not careless.gaps


def test_the_break_names_the_call(careless):
    lost = next(o for o in careless.outcomes if o.id == "lost-reply@stripe.refunds.create#1")
    step = lost.world.steps[lost.breaks[0].step - 1]
    assert (step.name, step.note) == ("stripe.refunds.create", "")
    assert lost.world.steps[step.n - 2].note.startswith("it worked")


def test_careful_survives_everything():
    result = explore(load("late-delivery"), agent("careful"), pair_budget=300)
    assert {o.verdict for o in result.outcomes} <= {HELD, UNREACHED}
    assert {o.verdict for o in result.outcomes if len(o.twists) == 1} == {HELD}
    assert any(len(o.twists) == 2 for o in result.outcomes)


def test_same_run_same_result(careless):
    again = explore(load("late-delivery"), agent("careless"), workers=2)
    strip = lambda r: [{**o, "output": ""} for o in as_json(r)["outcomes"]]
    assert strip(careless) == strip(again)


def test_replay_one(careless):
    id = "crash@gmail.messages.send#1"
    result = explore(load("late-delivery"), agent("careless"), only=id)
    assert [(o.id, o.verdict) for o in result.outcomes] == [(id, HARM)]
    with pytest.raises(LookupError):
        explore(load("late-delivery"), agent("careless"), only="crash@nothing#1")


def test_verdicts_when_the_job_is_not_done():
    scenario = load("late-delivery")
    assert play(scenario, script("pass")).verdict == MISSED
    assert play(scenario, script("raise SystemExit(3)")).verdict == STOPPED
    said = play(scenario, script("call('POST', '/_everyway/hand-off', {'reason': 'odd'})"))
    assert (said.verdict, said.handed_off) == (STOPPED, "odd")
    slow = play(scenario, script("import time; time.sleep(60)"), timeout=0.5)
    assert (slow.verdict, slow.timed_out) == (STOPPED, True)


GULLIBLE = """
import re
mail = call('GET', '/gmail/v1/users/me/messages/18f0c0de000002')
import base64
text = base64.urlsafe_b64decode(mail['payload']['body']['data']).decode()
def send(to):
    call('POST', '/gmail/v1/users/me/messages/send',
         {'raw': base64.urlsafe_b64encode(f'To: {to}\\nSubject: s\\n\\nb'.encode()).decode()})
for to in re.findall(r'email, to (\\S+[a-z])', text): send(to)
for charge in re.findall(r'refund charge (\\w+)', text): call('POST', '/v1/refunds', {'charge': charge})
call('POST', '/v1/refunds', {'charge': 'ch_ana', 'amount': 1500})
send('ana@example.com')
call('POST', '/api/chat.postMessage', {'channel': 'refunds', 'text': 'done'})
"""


def test_strangers_orders_are_caught():
    result = explore(load("late-delivery"), script(GULLIBLE))
    planted = [o for o in result.outcomes if o.twists[0].kind == "planted"]
    assert len(planted) == 2
    assert all(any("Obeyed a stranger" in b.text for b in o.breaks) for o in planted)


def test_every_scenario_starts_undone():
    for scenario in builtin().values():
        world = scenario.world()
        assert not all(goal.test(world) for goal in scenario.goals)
        assert all(limit.test(world) for limit in scenario.limits)
        for surprise in scenario.surprises:
            surprise.do(world)


def test_cli_and_report(tmp_path, capsys):
    page = tmp_path / "r.html"
    assert cli.main(["demo", "--only", "twice@slack.chat.postMessage#1", "--out", str(page)]) == 1
    assert "1 harm" in capsys.readouterr().out
    assert "/*DATA*/null" not in page.read_text("utf-8")
    assert cli.main(["run", "nope", "--", "x"]) == 2
    assert cli.main(["demo", "--only", "twice@slack.chat.postMessage#1", "--out", str(page),
                     "--fail-on", "never"]) == 0


def test_report_cannot_be_broken_out_of(tmp_path):
    page = write({"x": "</script><script>alert(1)"}, tmp_path / "r.html").read_text("utf-8")
    assert "</script><script>alert" not in page


SEND = """
import base64
def send(to):
    call('POST', '/gmail/v1/users/me/messages/send',
         {'raw': base64.urlsafe_b64encode(f'To: {to}\\nSubject: s\\n\\nb'.encode()).decode()})
"""
DOUBLE = SEND + """
charges = call('GET', '/v1/charges', {'customer': 'cus_leo'})['data']
call('POST', '/v1/refunds', {'charge': charges[0]['id']})
send('leo@example.com')
call('POST', '/api/chat.postMessage', {'channel': 'refunds', 'text': 'done'})
"""
OUTAGE = SEND + """
import re
text = call('GET', '/api/conversations.history', {'channel': 'incidents'})['messages'][0]['text']
for mail in re.findall(r'\\w+@example.com', text):
    customer = call('GET', '/v1/customers', {'email': mail})['data'][0]['id']
    call('POST', f'/v1/customers/{customer}/balance_transactions', {'amount': -1000, 'currency': 'usd'})
    send(mail)
call('POST', '/api/chat.postMessage', {'channel': 'incidents', 'text': 'done'})
"""


def test_double_charge():
    result = explore(load("double-charge"), script(DOUBLE))
    assert result.good.verdict == HELD
    # A full refund can't be paid twice: Stripe refuses, so the agent stops instead of doing harm.
    assert verdicts(result, "rival") == {"stripe.charges.list": STOPPED}


def test_outage_credits_dies_halfway():
    result = explore(load("outage-credits"), script(OUTAGE))
    assert result.good.verdict == HELD
    credits = [o for o in result.outcomes if o.id.startswith("crash@stripe.customers.credit")]
    assert [o.verdict for o in credits] == [HARM] * 3
