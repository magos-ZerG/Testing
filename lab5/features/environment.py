"""behave hooks: stand checks, technical user lifecycle, secret redaction.

Every scenario gets its own freshly created technical user (unique e-mail, random password)
and the user is ALWAYS deleted afterwards — including failed scenarios — through the
service API; the deletion itself is verified (GET -> 404).
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.api import AdminApi, StudyMateApi  # noqa: E402
from support.mailbox import Mailbox  # noqa: E402
from support.model import Redactor, TechnicalUser  # noqa: E402
from support.secrets_provider import get_secret  # noqa: E402
from support.traces import export_all, new_traceparent, send_scenario_span  # noqa: E402


def before_all(context):
    context.run_id = os.environ.get("CI_JOB_ID") or uuid.uuid4().hex[:8]
    api_url = os.environ.get("LAB5_API_URL", "http://api:8000")
    mail_url = os.environ.get("LAB5_MAIL_API_URL", "http://mailpit:8025")
    context.redact = Redactor()
    admin_token = get_secret("admin_api_token")
    context.redact.add(admin_token)

    context.api = StudyMateApi(api_url, context.run_id)
    context.admin = AdminApi(api_url, admin_token)
    context.mail = Mailbox(mail_url)
    context.created_users = []
    context.trace_records = []
    context.jaeger_url = os.environ.get("LAB5_JAEGER_URL", "")
    context.otlp_url = os.environ.get("LAB5_OTLP_URL", "")


def apply_traceparent(context) -> None:
    """All requests of the scenario (public and admin API) join the scenario's trace."""
    for client in (context.api, context.admin):
        client.http.headers["traceparent"] = context.traceparent


def before_scenario(context, scenario):
    context.trace_id, context.traceparent = new_traceparent()
    context.scenario_started_ns = time.time_ns()
    apply_traceparent(context)
    context.tech = None
    context.response = None
    context.responses = []
    context.login_step = None
    context.last_code = None
    context.mail_marks = {}
    context.codes = {}
    context.pending_password = None
    context.device = None  # device cookie of the current request; None = unknown device
    context.devices = {}  # name from the feature -> device cookie issued to it
    context.issued_device = None
    context.extra_users = []  # additional technical users of the scenario (cleaned up like the main one)


def after_scenario(context, scenario):
    context.trace_records.append(
        {
            "feature": scenario.feature.name,
            "scenario": scenario.name,
            "status": scenario.status.name,
            "trace_id": context.trace_id,
        }
    )
    try:
        users = [getattr(context, "tech", None), *getattr(context, "extra_users", [])]
        for tech in users:
            if tech is not None and tech.id is not None:
                utilise(context, tech)
    finally:
        # Root span of the trace (the scenario), sent after cleanup so it covers every request.
        if context.otlp_url:
            try:
                send_scenario_span(
                    context.otlp_url, context.traceparent, scenario, context.scenario_started_ns, time.time_ns()
                )
            except Exception as error:  # tracing must never fail a test
                print(f"WARNING: scenario span not sent: {error}", file=sys.stderr)


def utilise(context, tech: TechnicalUser) -> None:
    # Utilisation of the technical user + its mailbox, then proof that it is gone.
    response = context.admin.delete(tech.id)
    assert response.status_code == 204, f"Technical user cleanup failed: {response.status_code}"
    gone = context.admin.get(tech.id)
    assert gone.status_code == 404, f"Technical user still exists after cleanup: {gone.status_code}"
    context.mail.delete_for(tech.email)
    context.created_users.remove(tech.id)


def after_all(context):
    if context.jaeger_url and context.trace_records:
        export_all(
            context.jaeger_url,
            context.trace_records,
            Path("/reports/traces"),
            os.environ.get("LAB5_JAEGER_UI_URL", "http://127.0.0.1:16686"),
        )
    leftovers = getattr(context, "created_users", [])
    for user_id in list(leftovers):
        context.admin.delete(user_id)
    assert not leftovers or all(context.admin.get(u).status_code == 404 for u in leftovers), (
        "Technical users left after the run"
    )
