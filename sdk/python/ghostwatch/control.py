"""Human control of a running agent: pause, resume and instructions.

Only a run opened with `gw.execution(..., controllable=True)` takes part. A daemon thread polls
Ghostwatch for commands; the agent's own threads act on them at checkpoints, which are the moments
before a step, a tool call or an LLM call starts. A call that is already running is never interrupted.

Pause rule:
- A paused run is held at its next checkpoint until someone resumes it.
- The hold also ends when the pause has held the run for `max_pause_s` in total, or when Ghostwatch
  has been unreachable for `unreachable_s`. The pause itself is then still unresolved, so only work
  without side effects goes on. A tool with side effects fails with SideEffectBlocked, and so does a
  tool that does not declare `side_effects`.
- Only a resume lifts that block. Losing contact, a rejected poll or a recording that was given up
  on never does.
- An instruction that the agent hasn't read cancels the call that a pause holds, if it is one of a tool with side
  effects: the agent decided on it without knowing the instruction. It doesn't matter whether the instruction came
  before or during the pause. After the resume the call raises SideEffectBlocked. Only that call is cancelled. One that
  the agent makes after the resume, or after reading the instruction, runs.
- When Ghostwatch is back and nobody has resumed the run, it is held again at the next checkpoint.
  A pause that used up `max_pause_s` does not hold the run again, but a new pause does.

Whether a run is still paused is decided here, from the commands received, and never from the state
the server reports: that state follows this SDK's own events, which can arrive late after an outage.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

logger = logging.getLogger("ghostwatch")

POLL_INTERVAL = 1.0
MAX_POLL_INTERVAL = 5.0  # between polls that keep failing
ASYNC_INTERVAL = 0.05  # how often a held async call looks whether it may go on

MAX_PAUSE = "max_pause"
UNREACHABLE = "ghostwatch_unreachable"
EXECUTION_ENDED = "execution_ended"  # another thread ended the run while this one was held
NO_CONTACT = "no_contact"  # nobody paused the run as far as it knows, but it couldn't have heard of it
INSTRUCTION = "instruction"  # the run was resumed, but there is an instruction that the agent hadn't read


class SideEffectBlocked(Exception):
    """A tool with side effects was not run, because of a pause. So nothing happened in the outside world.

    `reason` is "instruction" if there was an instruction that the agent had not read when it made the call: read it
    with `run.instructions()` and decide again. It is "no_contact" if the run was started with `require_contact=True` and
    Ghostwatch can't be reached. Otherwise nobody has resumed the run, and `reason` says why it is no longer
    being held: "max_pause", "ghostwatch_unreachable" or "execution_ended".
    """

    def __init__(
        self,
        message: str,
        *,
        tool_name: str | None = None,
        reason: str | None = None,
        execution_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.tool_name = tool_name
        self.reason = reason
        self.execution_id = execution_id


class ControlSession:
    """The control state of one run, shared by the polling thread and the agent's threads."""

    def __init__(
        self, run: Any, *, max_pause_s: float, unreachable_s: float, require_contact: bool = False
    ) -> None:
        self.max_pause_s = max_pause_s
        self.unreachable_s = unreachable_s
        self.require_contact = require_contact
        self._run = run
        self._changed = threading.Condition()  # guards everything below
        self._stop = threading.Event()
        self._closed = False
        self._last_ordinal = 0
        self._last_contact = time.monotonic()  # when a poll last succeeded, or the start
        self._pause_id: str | None = None  # the pause nobody has resumed yet
        self._held_since: float | None = None  # set while the run is being held
        self._held_before: dict[str, str] = {}  # the step that opened the hold
        self._held_s = 0.0  # length of this pause's earlier holds
        self._expired: str | None = None  # why the unresolved pause no longer holds the run
        self._unread: list[tuple[str, str]] = []  # instructions the agent has not asked for yet
        self._instructed = 0  # how many instructions have arrived
        self._instructed_by_resume = 0  # how many of them before the last resume

    # -- called from the agent's threads -------------------------------------------------------

    def checkpoint(self, step_type: str, name: str) -> str | None:
        """Hold the calling thread while the run is paused.

        Returns None when anything may run, or the reason why side effects must stay blocked. All
        threads of a run share one hold: the first to arrive opens it, and whichever thread notices
        its end closes it, so each hold has exactly one start event and one end event.
        """
        with self._changed:
            held, known = False, self._known()
            while (remaining := self._hold(step_type, name)) is not None:
                held = True
                self._changed.wait(min(remaining, threading.TIMEOUT_MAX))
            return self._verdict(held, known)

    async def checkpoint_async(self, step_type: str, name: str) -> str | None:
        """The same for an async agent: only the caller waits, and the rest of its event loop goes on."""
        with self._changed:
            held, known = False, self._known()
        while True:
            with self._changed:
                remaining = self._hold(step_type, name)
                if remaining is None:
                    return self._verdict(held, known)
            held = True
            await asyncio.sleep(min(remaining, ASYNC_INTERVAL))

    def _known(self) -> int:
        """What the agent can have known when it decided on this call. What is unread, it doesn't know."""
        return self._instructed - len(self._unread)

    def _hold(self, step_type: str, name: str) -> float | None:
        """Caller holds the lock. How long the run may still be held, or None if it isn't paused (any more)."""
        while self._pause_id is not None and self._expired is None and not self._closed:
            now = time.monotonic()
            if self._held_since is None:
                self._held_since = now
                self._held_before = {"step_type": step_type, "name": name}
                self._confirm_pause()
            pause_limit = self._held_since + self.max_pause_s - self._held_s
            contact_limit = self._last_contact + self.unreachable_s
            if now >= pause_limit:
                self._expire(MAX_PAUSE)
            elif now >= contact_limit:
                self._expire(UNREACHABLE)
            else:
                return min(pause_limit, contact_limit) - now
        return None

    def _verdict(self, held: bool, known: int) -> str | None:
        """Caller holds the lock."""
        if self._pause_id is None:
            if self.require_contact and time.monotonic() >= self._last_contact + self.unreachable_s:
                return NO_CONTACT
            # One that came after the resume is too late: whoever resumed was told that the call goes ahead.
            return INSTRUCTION if held and self._instructed_by_resume > known else None
        return self._expired or EXECUTION_ENDED

    def blocked(self, tool_name: str, reason: str) -> SideEffectBlocked:
        message = f"{tool_name} was not run: "
        if reason == INSTRUCTION:
            message += (
                "a pause held this call, and there is an instruction that the agent had not read. Read it with "
                "run.instructions(), then decide again."
            )
        elif reason == NO_CONTACT:
            message += (
                f"Ghostwatch has been unreachable for {self.unreachable_s:g} s, so nobody could have paused this run, and "
                "it was started with require_contact=True."
            )
        else:
            message += self._unresolved(reason)
        return SideEffectBlocked(message, tool_name=tool_name, reason=reason, execution_id=self._run.id)

    def _unresolved(self, reason: str) -> str:
        because = {
            MAX_PAUSE: f"the pause reached its limit of {self.max_pause_s:g} s",
            UNREACHABLE: f"Ghostwatch has been unreachable for {self.unreachable_s:g} s",
            EXECUTION_ENDED: "the run ended while it was paused",
        }[reason]
        return (
            f"this run was paused, {because}, and nobody has resumed it. Tools with side effects stay blocked until "
            "someone does; tools declared side_effects=False still run."
        )

    def take_instructions(self) -> list[str]:
        """The instructions received since the last call, oldest first."""
        with self._changed:
            unread, self._unread = self._unread, []
            if unread:
                ids = [intervention_id for intervention_id, _ in unread]
                self._emit("control.instruction_read", {"intervention_ids": ids})
        return [text for _, text in unread]

    def start(self) -> None:
        threading.Thread(target=self._poll_forever, name="ghostwatch-control", daemon=True).start()

    def restart_in_child(self) -> None:
        """This process is a fork: the locks may be copies of held ones, and the polling thread is not here."""
        self._changed, self._stop = threading.Condition(), threading.Event()
        if not self._closed:
            self.start()

    def close(self) -> None:
        """The run is ending: record nothing more and release any thread that is still held."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()
        self._stop.set()

    # -- polling thread ------------------------------------------------------------------------

    def _poll_forever(self) -> None:
        failures = 0
        while not self._stop.wait(min(POLL_INTERVAL * 2 ** min(failures, 10), MAX_POLL_INTERVAL)):
            if self._run.id is None:
                continue  # Ghostwatch does not know this run yet, so nobody can have paused it
            try:
                self._poll()
                failures = 0
            except Exception as exc:  # unreachable, refused or unreadable: no resume can be seen either way
                failures += 1
                if failures == 1:
                    logger.warning(
                        "Ghostwatch: could not check for pause, resume or instructions (%s); retrying", exc
                    )

    def _poll(self) -> None:
        batch = self._run._sender.get(
            f"/executions/{self._run.id}/commands?after_ordinal={self._last_ordinal}"
        )
        commands = sorted(
            (command["ordinal"], command["action"], command["intervention_id"], command["text"])
            for command in batch["commands"]
        )
        with self._changed:
            self._last_contact = time.monotonic()
            for ordinal, action, intervention_id, text in commands:
                if ordinal > self._last_ordinal:
                    self._last_ordinal = ordinal
                    self._apply(action, intervention_id, text)
            if self._expired == UNREACHABLE:
                self._expired = None  # back in contact and still not resumed: hold again
            self._changed.notify_all()

    # -- the caller holds the lock -------------------------------------------------------------

    def _apply(self, action: str, intervention_id: str, text: str | None) -> None:
        if action == "pause":
            # Confirmed by control.paused, once the agent is really held at a checkpoint. After a pause that ran out,
            # this one holds the run again.
            self._pause_id, self._expired, self._held_s = intervention_id, None, 0.0
            if self._held_since is not None:
                self._confirm_pause()  # it is held already: Ghostwatch hadn't heard of that yet
        elif action == "resume":
            paused_ms = self._end_hold()
            self._pause_id, self._expired, self._held_s = None, None, 0.0
            self._instructed_by_resume = self._instructed
            self._emit("control.resumed", {"intervention_id": intervention_id, "paused_ms": paused_ms})
        elif action == "instruct":
            self._unread.append((intervention_id, text or ""))
            self._instructed += 1
            self._emit("control.instruction_received", {"intervention_id": intervention_id})

    def _confirm_pause(self) -> None:
        self._emit("control.paused", {"intervention_id": self._pause_id, "before": self._held_before})

    def _expire(self, reason: str) -> None:
        self._expired = reason
        self._emit(
            "control.pause_expired",
            {"intervention_id": self._pause_id, "reason": reason, "paused_ms": self._end_hold()},
        )
        logger.warning(
            "Ghostwatch: a paused run is continuing without a resume (%s); its tools with side effects are blocked",
            reason,
        )
        self._changed.notify_all()

    def _end_hold(self) -> int:
        """Close the current hold, if there is one, and return its length in milliseconds."""
        if self._held_since is None:
            return 0
        held = time.monotonic() - self._held_since
        self._held_since = None
        self._held_s += held
        return round(held * 1000)

    def _emit(self, type: str, payload: dict[str, Any]) -> None:
        if not self._closed:  # the terminal event is the last one of a run
            self._run._emit(type, payload)
