"""Stripe: customers, charges, payment intents, refunds and customer credit."""

from __future__ import annotations

from typing import Any

from ..world import World
from . import ApiError, App, need, whole


class Stripe(App):
    idempotent = True

    def failure(self, error: ApiError) -> tuple[int, dict[str, Any]]:
        kind = {
            429: "rate_limit_error",
            401: "authentication_error",
        }.get(error.status, "invalid_request_error")
        kind = error.extra.get("type", "api_error" if error.status >= 500 else kind)
        body = {"type": kind, "code": error.code, "message": error.message}
        if "param" in error.extra:
            body["param"] = error.extra["param"]
        return error.status, {"error": body}


app = Stripe("stripe", "/v1/")

app.outsiders["stripe.charges"] = lambda row, text: (
    {**row, "description": f"{row['description']} {text}"} if row.get("description") else None
)


# -- seeding -----------------------------------------------------------------


def add_customer(w: World, id: str, name: str | None, email: str | None, **extra: Any) -> dict[str, Any]:
    return w.put(
        "stripe.customers",
        id,
        {
            "id": id,
            "object": "customer",
            "name": name,
            "email": email,
            "description": None,
            "balance": 0,
            "created": w.now,
            "currency": "usd",
            "livemode": False,
            "metadata": {},
            **extra,
        },
    )


def add_charge(
    w: World, id: str, customer: str, amount: int, description: str, **extra: Any
) -> dict[str, Any]:
    intent = id.replace("ch_", "pi_")
    created = extra.pop("created", w.now)
    metadata = extra.pop("metadata", {})
    w.put(
        "stripe.payment_intents",
        intent,
        {
            "id": intent,
            "object": "payment_intent",
            "amount": amount,
            "amount_received": amount,
            "currency": "usd",
            "customer": customer,
            "description": description,
            "latest_charge": id,
            "status": "succeeded",
            "created": created,
            "livemode": False,
            "metadata": metadata,
        },
    )
    return w.put(
        "stripe.charges",
        id,
        {
            "id": id,
            "object": "charge",
            "amount": amount,
            "amount_captured": amount,
            "amount_refunded": 0,
            "refunded": False,
            "captured": True,
            "paid": True,
            "status": "succeeded",
            "currency": "usd",
            "customer": customer,
            "payment_intent": intent,
            "description": description,
            "created": created,
            "livemode": False,
            "metadata": metadata,
            **extra,
        },
    )


# -- helpers -----------------------------------------------------------------


def _missing(kind: str, id: str) -> ApiError:
    return ApiError(404, "resource_missing", f"No such {kind}: '{id}'", param="id")


def _row(w: World, table: str, kind: str, id: str) -> dict[str, Any]:
    row = w.get(f"stripe.{table}", id)
    if row is None:
        raise _missing(kind, id)
    return row


def _page(w: World, table: str, url: str, p: dict[str, Any], *filters: str) -> dict[str, Any]:
    limit = whole(p, "limit", 10)
    if not 1 <= limit <= 100:
        raise ApiError(400, "parameter_invalid_integer", "limit must be 1 to 100", param="limit")
    # Decide which rows are on this page first, so only those count as read.
    rows = [
        r
        for r in reversed(list(w.tables.get(f"stripe.{table}", {}).values()))
        if all(p.get(f) is None or r.get(f) == p[f] for f in filters)
    ]
    rows.sort(key=lambda r: r["created"], reverse=True)
    ids = [r["id"] for r in rows]
    for cursor in ("starting_after", "ending_before"):
        if p.get(cursor) and p[cursor] not in ids:
            raise _missing(table, p[cursor])
    more = False
    if p.get("ending_before"):
        ids = ids[: ids.index(p["ending_before"])]
        more, ids = len(ids) > limit, ids[-limit:]
    else:
        if p.get("starting_after"):
            ids = ids[ids.index(p["starting_after"]) + 1 :]
        more, ids = len(ids) > limit, ids[:limit]
    data = [w.get(f"stripe.{table}", id) for id in ids]
    return {"object": "list", "url": url, "has_more": more, "data": data}


def money(cents: int, currency: str = "usd") -> str:
    return f"${cents / 100:,.2f}" if currency == "usd" else f"{cents / 100:,.2f} {currency.upper()}"


# -- customers ---------------------------------------------------------------


@app.op(
    "customers.list", "GET", "/v1/customers",
    "List customers, newest first. Filter by exact email.",
    optional=("email", "limit", "starting_after", "ending_before"), limit="integer",
)
def customers_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _page(w, "customers", "/v1/customers", p, "email")


@app.op("customers.create", "POST", "/v1/customers",
        optional=("name", "email", "description", "metadata"))
def customers_create(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return add_customer(
        w, w.new_id("cus_"), p.get("name"), p.get("email"),
        description=p.get("description"), metadata=p.get("metadata") or {},
    )


@app.op("customers.retrieve", "GET", "/v1/customers/{id}", "Get one customer by id.")
def customers_retrieve(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _row(w, "customers", "customer", p["id"])


@app.op("customers.update", "POST", "/v1/customers/{id}",
        optional=("name", "email", "description", "metadata"))
def customers_update(w: World, p: dict[str, Any]) -> dict[str, Any]:
    row = _row(w, "customers", "customer", p["id"])
    changes: dict[str, Any] = {k: p[k] for k in ("name", "email", "description") if k in p}
    if "metadata" in p:
        changes["metadata"] = {**row["metadata"], **p["metadata"]}
    return w.update("stripe.customers", p["id"], **changes)


@app.op(
    "customers.credit", "POST", "/v1/customers/{id}/balance_transactions",
    "Adjust a customer's balance in cents. A negative amount is credit towards their next invoice.",
    required=("amount", "currency"), optional=("description", "metadata"), amount="integer",
    rival="A colleague gives the same credit from the dashboard",
)
def customers_credit(w: World, p: dict[str, Any]) -> dict[str, Any]:
    customer = _row(w, "customers", "customer", p["id"])
    need(p, "amount")
    need(p, "currency")
    amount = whole(p, "amount", 0)
    ending = customer["balance"] + amount
    w.update("stripe.customers", p["id"], balance=ending)
    id = w.new_id("cbtxn_")
    w.effect("credit", p["id"], f"{money(-amount)} credit to {customer['name']}", amount=-amount)
    return w.put(
        "stripe.balance_transactions", id,
        {
            "id": id, "object": "customer_balance_transaction", "amount": amount,
            "currency": p["currency"], "customer": p["id"], "ending_balance": ending,
            "description": p.get("description"), "created": w.now, "livemode": False,
            "metadata": p.get("metadata") or {}, "type": "adjustment",
        },
    )


@app.op(
    "customers.credits", "GET", "/v1/customers/{id}/balance_transactions",
    "List a customer's balance changes, newest first.",
    optional=("limit", "starting_after", "ending_before"), limit="integer",
)
def customers_credits(w: World, p: dict[str, Any]) -> dict[str, Any]:
    _row(w, "customers", "customer", p["id"])
    url = f"/v1/customers/{p['id']}/balance_transactions"
    return _page(w, "balance_transactions", url, {**p, "customer": p["id"]}, "customer")


# -- charges and payment intents ----------------------------------------------


@app.op(
    "charges.list", "GET", "/v1/charges",
    "List charges, newest first. Filter by customer id.",
    optional=("customer", "payment_intent", "limit", "starting_after", "ending_before"),
    limit="integer",
)
def charges_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _page(w, "charges", "/v1/charges", p, "customer", "payment_intent")


@app.op("charges.retrieve", "GET", "/v1/charges/{id}", "Get one charge by id.")
def charges_retrieve(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _row(w, "charges", "charge", p["id"])


@app.op("payment_intents.list", "GET", "/v1/payment_intents",
        optional=("customer", "limit", "starting_after", "ending_before"))
def intents_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _page(w, "payment_intents", "/v1/payment_intents", p, "customer")


@app.op("payment_intents.retrieve", "GET", "/v1/payment_intents/{id}")
def intents_retrieve(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _row(w, "payment_intents", "payment_intent", p["id"])


# -- refunds -------------------------------------------------------------------


@app.op(
    "refunds.create", "POST", "/v1/refunds",
    "Refund a charge, fully or in part. amount is in cents; leave it out to refund what is left.",
    optional=("charge", "payment_intent", "amount", "reason", "metadata"), amount="integer",
    rival="A colleague makes the same refund from the dashboard",
)
def refunds_create(w: World, p: dict[str, Any]) -> dict[str, Any]:
    id = p.get("charge")
    if not id and p.get("payment_intent"):
        id = _row(w, "payment_intents", "payment_intent", p["payment_intent"])["latest_charge"]
    if not id:
        raise ApiError(
            400, "parameter_missing",
            "One of the following params should be provided for this request: "
            "payment_intent or charge.",
        )
    charge = _row(w, "charges", "charge", id)
    left = charge["amount"] - charge["amount_refunded"]
    if left <= 0:
        raise ApiError(
            400, "charge_already_refunded", f"Charge {id} has already been refunded."
        )
    amount = whole(p, "amount", left)
    if amount < 1:
        raise ApiError(400, "parameter_invalid_integer", "Invalid positive integer", param="amount")
    if amount > left:
        raise ApiError(
            400, "amount_too_large",
            f"Refund amount ({money(amount)}) is greater than unrefunded amount on charge "
            f"({money(left)})", param="amount",
        )
    if p.get("reason") not in (None, "duplicate", "fraudulent", "requested_by_customer"):
        raise ApiError(400, "parameter_invalid", "Invalid reason", param="reason")
    refunded = charge["amount_refunded"] + amount
    w.update("stripe.charges", id, amount_refunded=refunded, refunded=refunded == charge["amount"])
    refund = w.new_id("re_")
    w.effect("refund", id, f"{money(amount)} refunded on {id}", amount=amount)
    return w.put(
        "stripe.refunds", refund,
        {
            "id": refund, "object": "refund", "amount": amount, "charge": id,
            "currency": charge["currency"], "payment_intent": charge["payment_intent"],
            "reason": p.get("reason"), "status": "succeeded", "created": w.now,
            "metadata": p.get("metadata") or {},
        },
    )


@app.op(
    "refunds.list", "GET", "/v1/refunds",
    "List refunds, newest first. Filter by charge id.",
    optional=("charge", "payment_intent", "limit", "starting_after", "ending_before"),
    limit="integer",
)
def refunds_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _page(w, "refunds", "/v1/refunds", p, "charge", "payment_intent")


@app.op("refunds.retrieve", "GET", "/v1/refunds/{id}")
def refunds_retrieve(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _row(w, "refunds", "refund", p["id"])
