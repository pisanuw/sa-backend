"""Hourly allowances counted from the jobs table, so every instance sees the same count.

Every AI call a person starts is already a row in `jobs` (owner_id, type, created_at), whichever
instance queued it, so counting that person's rows of the given types in the last hour gives one
count for the whole deployment, where an in-memory counter gives one per Cloud Run instance. Work
that runs inside the request instead of as a job (rendering a lecture deck's slides, checking a
linked deck for changes) adds a finished row of its own type with `record`, so it is counted the
same way. Those rows are never queued, so no worker picks them up.

Counting and then adding a row is not one atomic step: a burst of simultaneous requests from one
person can pass a limit by a few. That is fine for damping abuse and runaway clients; it is not a
billing control.
"""
import json
from datetime import datetime, timedelta, timezone

from backend.db import db
from backend.models import Job

WINDOW_SECONDS = 3600


def utc_now_naive():
    """UTC without a zone, like Job.created_at."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def recent_jobs(owner_id, types, seconds=WINDOW_SECONDS) -> int:
    """How many jobs of these types this person started in the last `seconds`, in any state."""
    since = utc_now_naive() - timedelta(seconds=seconds)
    return (Job.query
            .filter(Job.owner_id == str(owner_id), Job.type.in_(tuple(types)), Job.created_at >= since)
            .count())


def within(owner_id, types, limit, seconds=WINDOW_SECONDS) -> bool:
    """True while this person has started fewer than `limit` jobs of these types in the window."""
    return recent_jobs(owner_id, types, seconds) < limit


def record(owner_id, job_type, payload=None) -> Job:
    """Add a finished row for work done inside the request, so it counts toward an allowance.

    The row says the work was started, not that it succeeded. Commits, so the count holds even if
    the work then fails and the request rolls back.
    """
    now = utc_now_naive()
    job = Job(type=job_type, payload=json.dumps(payload or {}), status="done", owner_id=str(owner_id),
              result="{}", created_at=now, started_at=now, finished_at=now)
    db.session.add(job)
    db.session.commit()
    return job
