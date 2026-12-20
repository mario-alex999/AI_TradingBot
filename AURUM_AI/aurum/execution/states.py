"""Module 09 execution state machine.

Only the states a request can actually rest in are stored; the steps inside one pass (authenticate, validate, risk check,
lock) are recorded in ``checks``. The order of the table guarantees the key property: once a request reaches SUBMITTING
it can never go back to a state from which it could be sent again.

    RECEIVED --> WAITING <--> DRY_RUN_READY            (checked; not sent: price away, daily cap, dry run, broker down)
        |          |              |
        +----------+--------------+--> REJECTED | EXPIRED           (failed a check / waited too long; nothing sent)
        |          |              |
        +----------+--------------+--> SUBMITTING                   (committed before the broker call; single winner)
                                         |--> FILLED | PARTIALLY_FILLED | ACCEPTED | MODIFIED | CLOSED   (broker confirmed)
                                         |--> REJECTED                                                  (broker refused)
                                         '--> UNKNOWN --> (reconciliation) the same outcomes, or MANUAL_REVIEW
    MANUAL_REVIEW --> settled by a person (execution:resolve) after checking the account: FILLED / PARTIALLY_FILLED /
                      MODIFIED / CLOSED / FAILED
"""
from __future__ import annotations

RECEIVED, WAITING, DRY_RUN_READY = "RECEIVED", "WAITING", "DRY_RUN_READY"
SUBMITTING, UNKNOWN, MANUAL_REVIEW = "SUBMITTING", "UNKNOWN", "MANUAL_REVIEW"
FILLED, PARTIALLY_FILLED, ACCEPTED = "FILLED", "PARTIALLY_FILLED", "ACCEPTED"
MODIFIED, CLOSED = "MODIFIED", "CLOSED"
REJECTED, EXPIRED, FAILED = "REJECTED", "EXPIRED", "FAILED"

OUTCOMES = (FILLED, PARTIALLY_FILLED, ACCEPTED, MODIFIED, CLOSED)
FINAL = (*OUTCOMES, REJECTED, EXPIRED, FAILED)
OPEN = (RECEIVED, WAITING, DRY_RUN_READY)                 # may still be checked and sent
IN_FLIGHT = (SUBMITTING, UNKNOWN, MANUAL_REVIEW)          # sent (or maybe sent): reconcile, never send again
ALL = (*OPEN, *IN_FLIGHT, *FINAL)

_BEFORE_SEND = (WAITING, DRY_RUN_READY, SUBMITTING, REJECTED, EXPIRED)
TRANSITIONS: dict[str, tuple[str, ...]] = {
    RECEIVED: _BEFORE_SEND,
    WAITING: _BEFORE_SEND,
    DRY_RUN_READY: _BEFORE_SEND,
    SUBMITTING: (*OUTCOMES, REJECTED, UNKNOWN),
    UNKNOWN: (*OUTCOMES, REJECTED, MANUAL_REVIEW),
    MANUAL_REVIEW: (*OUTCOMES, FAILED),
    **{s: () for s in FINAL},
}

# What Module 07 is told (its /execution/results statuses). None = nothing to report yet.
MODULE07_STATUS = {SUBMITTING: "submitted", FILLED: "filled", PARTIALLY_FILLED: "partial", ACCEPTED: "submitted",
                   MODIFIED: "filled", CLOSED: "filled", REJECTED: "rejected", EXPIRED: "rejected", FAILED: "failed"}


class IllegalTransition(ValueError):
    pass


def check(current: str, target: str) -> None:
    if target == current and current in (WAITING, DRY_RUN_READY):
        return                                                # re-checked, still waiting
    if target not in TRANSITIONS.get(current, ()):
        raise IllegalTransition(f"Execution request cannot move from {current} to {target}.")
