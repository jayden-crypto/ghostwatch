"""The Alembic migrations create the schema in PROJECT_PLAN.md §3 plus run control; the ORM models agree."""

import re
from decimal import Decimal

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, inspect, select, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.types import DateTime, Numeric

from app import ids
from app.db import get_engine, new_session
from app.models import Agent, Anomaly, Base, ControlChange, Event, Execution, RunControl, Step
from app.services.control import get_control
from app.services.handover import list_changes
from app.services.live import get_hint
from tests.conftest import alembic_config, empty_tables
from tests.factories import (
    T0,
    make_agent,
    make_controllable_execution,
    make_execution,
    make_intervention,
    make_participant,
    make_share_link,
)

V1_TABLES = {"agents", "executions", "events", "steps", "anomalies", "investigations", "replays"}
TABLES = V1_TABLES | {"run_controls", "share_links", "participants", "interventions", "control_changes"}
TIMESTAMP_COLUMNS = {
    "agents": {"created_at"},
    "executions": {"started_at", "ended_at", "last_event_at", "created_at"},
    "events": {"timestamp", "received_at"},
    "steps": {"started_at", "ended_at"},
    "anomalies": {"detected_at"},
    "investigations": {"created_at", "completed_at"},
    "replays": {"requested_at", "claimed_at", "completed_at"},
    "run_controls": {"held_since", "sdk_last_poll_at"},
    "share_links": {"created_at", "expires_at", "revoked_at"},
    "participants": {"joined_at", "last_seen_at", "left_at", "control_requested_at"},
    "control_changes": {"changed_at"},
    "interventions": {"created_at", "delivered_at", "confirmed_at", "read_at"},
}


def assert_rejected(session: Session, row: Base) -> None:
    """The row violates a constraint; the savepoint keeps the test's transaction usable."""
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(row)
        session.flush()


def make_step(execution: Execution, ordinal: int) -> Step:
    return Step(
        id=ids.new_id(ids.STEP),
        execution_id=execution.id,
        ordinal=ordinal,
        name="plan",
        type="reasoning",
        status="running",
        started_at=T0,
    )


def make_event(execution_id: str, seq: int) -> Event:
    return Event(
        id=ids.new_id(ids.EVENT),
        execution_id=execution_id,
        seq=seq,
        type="log",
        timestamp=T0,
        received_at=T0,
        payload={"level": "info", "message": "hello", "step_id": None},
    )


def make_anomaly(agent: Agent, execution_id: str | None, type_: str = "ghost_completion") -> Anomaly:
    return Anomaly(
        id=ids.new_id(ids.ANOMALY),
        agent_id=agent.id,
        execution_id=execution_id,
        type=type_,
        severity="critical",
        rule_id=f"{type_}.v1",
        title="t",
        explanation="e",
        evidence=[],
        detected_at=T0,
    )


def test_migration_creates_every_table(migrated_database: None) -> None:
    assert set(inspect(get_engine()).get_table_names()) == TABLES | {"alembic_version"}


def test_models_match_the_migrated_schema(migrated_database: None) -> None:
    with get_engine().connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    assert diff == []


def test_column_types(migrated_database: None) -> None:
    inspector = inspect(get_engine())
    for table, names in TIMESTAMP_COLUMNS.items():
        columns = {column["name"]: column for column in inspector.get_columns(table)}
        for name in names:
            assert isinstance(columns[name]["type"], DateTime) and columns[name]["type"].timezone, (
                table,
                name,
            )
        key = "execution_id" if table in ("run_controls", "control_changes") else "id"
        assert columns[key]["type"].__class__.__name__ == "TEXT", table

    executions = {column["name"]: column for column in inspector.get_columns("executions")}
    for name in ("input", "output", "config", "error"):
        assert isinstance(executions[name]["type"], JSONB), name
    assert isinstance(executions["tags"]["type"], ARRAY)
    cost = executions["cost_usd"]["type"]
    assert isinstance(cost, Numeric) and (cost.precision, cost.scale) == (12, 6)
    assert isinstance(inspector.get_columns("events")[-1]["type"], JSONB)
    run_controls = {column["name"]: column for column in inspector.get_columns("run_controls")}
    assert isinstance(run_controls["held_before"]["type"], JSONB)


def test_indexes_exist(migrated_database: None) -> None:
    inspector = inspect(get_engine())
    executions = {index["name"]: index for index in inspector.get_indexes("executions")}
    assert {"ix_executions_agent_id_started_at", "ix_executions_status", "ix_executions_replay_of"} <= set(
        executions
    )
    with get_engine().connect() as connection:
        definition = connection.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_executions_agent_id_started_at'")
        )
    assert "(agent_id, started_at DESC)" in definition
    steps = {index["name"] for index in inspector.get_indexes("steps")}
    assert {"ix_steps_execution_id", "ix_steps_tool_name"} <= steps


def test_server_defaults(db_session: Session) -> None:
    agent_id, execution_id = ids.new_id(ids.AGENT), ids.new_id(ids.EXECUTION)
    db_session.execute(
        text("INSERT INTO agents (id, slug, name, created_at) VALUES (:id, 'raw-agent', 'Raw', now())"),
        {"id": agent_id},
    )
    db_session.execute(
        text(
            "INSERT INTO executions (id, agent_id, status, started_at, last_event_at, created_at) "
            "VALUES (:id, :agent_id, 'running', now(), now(), now())"
        ),
        {"id": execution_id, "agent_id": agent_id},
    )
    agent = db_session.get(Agent, agent_id)
    execution = db_session.get(Execution, execution_id)
    assert agent.metadata_ == {}
    assert (execution.config, execution.tags, execution.step_count) == ({}, [], 0)
    assert execution.input is None and execution.cost_usd is None


def test_json_null_is_stored_as_sql_null(db_session: Session) -> None:
    execution = make_execution(db_session, make_agent(db_session), input=None, output=None)
    stored = db_session.execute(
        text("SELECT input IS NULL, output IS NULL FROM executions WHERE id = :id"), {"id": execution.id}
    ).one()
    assert tuple(stored) == (True, True)


def test_values_round_trip(db_session: Session) -> None:
    agent = make_agent(db_session, metadata_={"team": "search"})
    execution = make_execution(
        db_session, agent, input={"q": [1, "two", None]}, tags=["demo", "seed"], cost_usd=Decimal("0.012345")
    )
    db_session.expire_all()
    reloaded = db_session.get(Execution, execution.id)
    assert reloaded.input == {"q": [1, "two", None]}
    assert reloaded.tags == ["demo", "seed"]
    assert reloaded.cost_usd == Decimal("0.012345")
    assert reloaded.started_at == T0 and reloaded.started_at.utcoffset().total_seconds() == 0
    assert db_session.get(Agent, agent.id).metadata_ == {"team": "search"}


def test_agent_slug_is_unique(db_session: Session) -> None:
    make_agent(db_session, slug="research-assistant")
    assert_rejected(
        db_session, Agent(id=ids.new_id(ids.AGENT), slug="research-assistant", name="Other", created_at=T0)
    )


def test_execution_status_is_checked(db_session: Session) -> None:
    agent = make_agent(db_session)
    for status in ("running", "completed", "failed", "timed_out"):
        make_execution(db_session, agent, status=status)
    assert_rejected(
        db_session,
        Execution(
            id=ids.new_id(ids.EXECUTION),
            agent_id=agent.id,
            status="cancelled",
            started_at=T0,
            last_event_at=T0,
            created_at=T0,
        ),
    )


def test_foreign_keys_are_enforced(db_session: Session) -> None:
    assert_rejected(
        db_session,
        Execution(
            id=ids.new_id(ids.EXECUTION),
            agent_id="agt_" + "0" * 32,
            status="running",
            started_at=T0,
            last_event_at=T0,
            created_at=T0,
        ),
    )
    assert_rejected(db_session, make_event("exe_" + "0" * 32, 1))


def test_event_seq_is_unique_per_execution(db_session: Session) -> None:
    agent = make_agent(db_session)
    first, second = make_execution(db_session, agent), make_execution(db_session, agent)
    db_session.add_all([make_event(first.id, 1), make_event(first.id, 2), make_event(second.id, 1)])
    db_session.flush()
    assert_rejected(db_session, make_event(first.id, 1))
    assert db_session.scalar(select(func.count()).select_from(Event)) == 3


def test_step_ordinal_is_unique_per_execution(db_session: Session) -> None:
    execution = make_execution(db_session, make_agent(db_session))
    db_session.add_all([make_step(execution, 1), make_step(execution, 2)])
    db_session.flush()
    assert_rejected(db_session, make_step(execution, 2))


def test_one_anomaly_of_each_type_per_execution(db_session: Session) -> None:
    agent = make_agent(db_session)
    execution = make_execution(db_session, agent)
    db_session.add_all(
        [make_anomaly(agent, execution.id), make_anomaly(agent, execution.id, "duration_spike")]
    )
    db_session.flush()
    assert_rejected(db_session, make_anomaly(agent, execution.id))


def test_changes_of_control_are_checked(db_session: Session) -> None:
    run = make_controllable_execution(db_session)
    person = make_participant(db_session, make_share_link(db_session, run, role="controller")).id

    def change(ordinal: int, reason: str, controller: str | None) -> ControlChange:
        return ControlChange(
            execution_id=run.id, ordinal=ordinal, changed_at=T0, reason=reason, controller_id=controller
        )

    db_session.add_all([change(1, "joined", person), change(2, "released", None)])
    db_session.flush()
    db_session.expunge_all()
    assert_rejected(db_session, change(2, "taken", person))  # already used in this run
    assert_rejected(db_session, change(3, "stolen", person))
    assert_rejected(db_session, change(3, "taken", None))
    assert_rejected(db_session, change(3, "released", person))


@pytest.mark.parametrize(
    "broken",
    [
        {"ordinal": 1},  # already used in this execution
        {"client_request_id": "first"},  # already used by this participant
        {"action": "stop"},
        {"status": "done"},
        {"action": "instruct", "text": None},
        {"action": "pause", "text": "please"},
    ],
    ids=lambda values: "-".join(values),
)
def test_interventions_are_checked(db_session: Session, broken: dict) -> None:
    run = make_controllable_execution(db_session)
    person = make_participant(db_session, make_share_link(db_session, run, role="controller"))
    make_intervention(db_session, run, person, ordinal=1, client_request_id="first")
    make_intervention(db_session, run, person, ordinal=2, client_request_id="second")
    with pytest.raises(IntegrityError), db_session.begin_nested():
        make_intervention(db_session, run, person, **{"ordinal": 3, "client_request_id": "third", **broken})


def test_only_a_controllable_run_can_have_interventions(db_session: Session) -> None:
    ordinary = make_execution(db_session, make_agent(db_session))
    person = make_participant(db_session, make_share_link(db_session, ordinary))
    with pytest.raises(IntegrityError), db_session.begin_nested():
        make_intervention(db_session, ordinary, person)


def test_run_control_defaults(db_session: Session) -> None:
    execution = make_execution(db_session, make_agent(db_session))
    db_session.execute(text("INSERT INTO run_controls (execution_id) VALUES (:id)"), {"id": execution.id})
    control = db_session.get(RunControl, execution.id)
    assert (control.state, control.paused_ms, control.held_since, control.sdk_last_poll_at) == (
        "running", 0, None, None,
    )  # fmt: skip
    assert (control.revision, control.held_before) == (0, None)


def test_committed_rows_do_not_outlive_a_test_part_1(db_session: Session) -> None:
    make_agent(db_session, slug="leak-check")
    db_session.commit()
    assert db_session.scalar(select(func.count()).select_from(Agent)) == 1


def test_committed_rows_do_not_outlive_a_test_part_2(db_session: Session) -> None:
    assert db_session.scalar(select(func.count()).select_from(Agent)) == 0


def test_runs_from_before_control_could_change_hands_keep_their_controller(migrated_database: None) -> None:
    """0005 writes down who has control. Until then it followed from who had joined with which link."""
    config = alembic_config()
    person_ids = [ids.new_id(ids.PARTICIPANT) for _ in range(5)]
    try:
        with new_session() as session:
            runs = [make_controllable_execution(session) for _ in range(3)]
            twice, never, left = (run.id for run in runs)
            session.execute(text("UPDATE run_controls SET revision = 5"))
            session.commit()
        command.downgrade(config, "0004")
        with get_engine().begin() as connection:
            for link, run, revoked in (
                ("shr_1", twice, T0), ("shr_2", twice, None), ("shr_3", never, T0), ("shr_4", left, None),
            ):  # fmt: skip
                connection.execute(
                    text(
                        "INSERT INTO share_links "
                        "(id, execution_id, role, token_hash, created_at, expires_at, revoked_at) "
                        "VALUES (:id, :run, 'controller', :id, now(), now() + interval '1 day', :revoked)"
                    ),
                    {"id": link, "run": run, "revoked": revoked},
                )
            for person, link, gone in (
                (person_ids[1], "shr_1", None),
                (person_ids[2], "shr_2", None),
                (person_ids[4], "shr_4", T0),
            ):
                connection.execute(
                    text(
                        "INSERT INTO participants (id, share_link_id, role, display_name, secret_hash, "
                        "joined_at, last_seen_at, left_at) "
                        "VALUES (:id, :link, 'controller', :id, :id, clock_timestamp(), now(), :gone)"
                    ),
                    {"id": person, "link": link, "gone": gone},
                )
        command.upgrade(config, "head")
        with new_session() as session:
            shown = {run: get_control(session, run).controller for run in (twice, never, left)}
            assert {run: person and person.id for run, person in shown.items()} == {
                twice: person_ids[2], never: None, left: None,
            }  # fmt: skip
            changes = list_changes(session, twice, limit=10, offset=0).items
            assert [(change.reason, change.controller.id) for change in changes] == [
                ("joined", person_ids[1]), ("joined", person_ids[2]),
            ]  # fmt: skip
            assert all(change.previous_controller is None for change in changes)
            # What pages were told before: the stored 5, and one for each seat and for each ended link.
            told = {run: get_hint(session, run).control_revision for run in (twice, never, left)}
            assert told == {twice: 8, never: 6, left: 7}  # and one more, because that seat was left
    finally:
        command.upgrade(config, "head")
        empty_tables()


def test_downgrade_and_upgrade_round_trip(migrated_database: None) -> None:
    config = alembic_config()
    command.downgrade(config, "0001")
    assert set(inspect(get_engine()).get_table_names()) == V1_TABLES | {"alembic_version"}
    command.downgrade(config, "base")
    assert set(inspect(get_engine()).get_table_names()) == {"alembic_version"}
    command.upgrade(config, "head")
    assert set(inspect(get_engine()).get_table_names()) == TABLES | {"alembic_version"}


PREFIXES = {
    ids.AGENT, ids.EXECUTION, ids.STEP, ids.EVENT, ids.ANOMALY, ids.INVESTIGATION, ids.REPLAY,
    ids.SHARE_LINK, ids.PARTICIPANT, ids.INTERVENTION,
}  # fmt: skip


@pytest.mark.parametrize("prefix", sorted(PREFIXES))
def test_ids_are_a_prefix_and_32_lowercase_hex(prefix: str) -> None:
    generated = {ids.new_id(prefix) for _ in range(200)}
    assert len(generated) == 200
    assert all(re.fullmatch(rf"{prefix}_[0-9a-f]{{32}}", value) for value in generated)


def test_id_prefixes_match_the_contract() -> None:
    assert set(PREFIXES) == {"agt", "exe", "stp", "evt", "anm", "inv", "rpl", "shr", "ptc", "ivn"}
