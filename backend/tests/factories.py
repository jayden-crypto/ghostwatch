"""Minimal valid rows for tests that need existing data."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app import ids
from app.models import (
    Agent,
    Anomaly,
    Execution,
    Intervention,
    Investigation,
    Participant,
    Replay,
    RunControl,
    ShareLink,
    Step,
)

T0 = datetime(2026, 11, 14, 10, 0, 0, tzinfo=UTC)


def make_agent(session: Session, **overrides: Any) -> Agent:
    agent_id = ids.new_id(ids.AGENT)
    values: dict[str, Any] = {
        "id": agent_id,
        "slug": f"agent-{agent_id[-8:]}",
        "name": "Test Agent",
        "created_at": T0,
    }
    values.update(overrides)
    agent = Agent(**values)
    session.add(agent)
    session.flush()
    return agent


def make_execution(session: Session, agent: Agent, **overrides: Any) -> Execution:
    values: dict[str, Any] = {
        "id": ids.new_id(ids.EXECUTION),
        "agent_id": agent.id,
        "status": "running",
        "started_at": T0,
        "last_event_at": T0,
        "created_at": T0,
    }
    values.update(overrides)
    execution = Execution(**values)
    session.add(execution)
    session.flush()
    return execution


def make_anomaly(session: Session, execution: Execution, **overrides: Any) -> Anomaly:
    values: dict[str, Any] = {
        "id": ids.new_id(ids.ANOMALY),
        "agent_id": execution.agent_id,
        "execution_id": execution.id,
        "type": "excessive_retries",
        "severity": "medium",
        "status": "open",
        "rule_id": "excessive_retries.v1",
        "title": "Test anomaly",
        "explanation": "Created by a test.",
        "evidence": [
            {
                "kind": "execution",
                "label": "Execution under test",
                "ref_id": execution.id,
                "field": "status",
                "observed": execution.status,
                "expected": None,
                "excerpt": None,
            }
        ],
        "detected_at": T0,
    }
    values.update(overrides)
    anomaly = Anomaly(**values)
    session.add(anomaly)
    session.flush()
    return anomaly


def make_investigation(session: Session, execution: Execution, **overrides: Any) -> Investigation:
    values: dict[str, Any] = {
        "id": ids.new_id(ids.INVESTIGATION),
        "execution_id": execution.id,
        "status": "queued",
        "trigger": "manual",
        "provider": "rule_based",
        "created_at": T0,
    }
    values.update(overrides)
    investigation = Investigation(**values)
    session.add(investigation)
    session.flush()
    return investigation


def make_replay(session: Session, original: Execution, **overrides: Any) -> Replay:
    values: dict[str, Any] = {
        "id": ids.new_id(ids.REPLAY),
        "original_execution_id": original.id,
        "mode": "sandbox",
        "status": "pending",
        "requested_at": T0,
    }
    values.update(overrides)
    replay = Replay(**values)
    session.add(replay)
    session.flush()
    return replay


def make_step(session: Session, execution: Execution, ordinal: int, **overrides: Any) -> Step:
    values: dict[str, Any] = {
        "id": ids.new_id(ids.STEP),
        "execution_id": execution.id,
        "ordinal": ordinal,
        "name": "work",
        "type": "custom",
        "status": "completed",
        "started_at": execution.started_at,
    }
    values.update(overrides)
    step = Step(**values)
    session.add(step)
    session.flush()
    return step


def make_controllable_execution(session: Session, agent: Agent | None = None, **overrides: Any) -> Execution:
    execution = make_execution(session, agent or make_agent(session), **overrides)
    session.add(RunControl(execution_id=execution.id))
    session.flush()
    return execution


def make_share_link(session: Session, execution: Execution, **overrides: Any) -> ShareLink:
    link_id = ids.new_id(ids.SHARE_LINK)
    values: dict[str, Any] = {
        "id": link_id,
        "execution_id": execution.id,
        "role": "viewer",
        "token_hash": f"token-{link_id}",
        "created_at": T0,
        "expires_at": datetime.now(UTC) + timedelta(hours=24),
    }
    values.update(overrides)
    link = ShareLink(**values)
    session.add(link)
    session.flush()
    return link


def make_participant(session: Session, link: ShareLink, **overrides: Any) -> Participant:
    participant_id = ids.new_id(ids.PARTICIPANT)
    values: dict[str, Any] = {
        "id": participant_id,
        "share_link_id": link.id,
        "role": link.role,
        "display_name": "Dana",
        "secret_hash": f"secret-{participant_id}",
        "joined_at": T0,
        "last_seen_at": T0,
    }
    values.update(overrides)
    participant = Participant(**values)
    session.add(participant)
    session.flush()
    control = session.get(RunControl, link.execution_id)
    if link.role == "controller" and control is not None and control.controller_id is None:
        control.controller_id = participant.id  # as when they join
        session.flush()
    return participant


def make_intervention(
    session: Session, execution: Execution, participant: Participant, **overrides: Any
) -> Intervention:
    intervention_id = ids.new_id(ids.INTERVENTION)
    values: dict[str, Any] = {
        "id": intervention_id,
        "execution_id": execution.id,
        "ordinal": 1,
        "participant_id": participant.id,
        "client_request_id": intervention_id,
        "action": "pause",
        "created_at": T0,
        "control_state_before": "running",
        "control_state_after": "pause_requested",
    }
    values.update(overrides)
    intervention = Intervention(**values)
    session.add(intervention)
    session.flush()
    return intervention
