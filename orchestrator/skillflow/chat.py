"""SkillChat: the skill flow's messages to Telegram, every part a reply anchor of its run."""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from integrations.base.notifier import Button
from orchestrator.reviewer.messages import MESSAGE_LIMIT, split_message
from orchestrator.reviewer.service import utcnow
from orchestrator.skillflow.messages import run_buttons
from orchestrator.skillflow.models import DROPPABLE_STATES, SkillRun
from orchestrator.skillflow.store import SkillStore
from orchestrator.tg_live import LiveMessages, pr_subject, ticket_subject
from orchestrator.tg_translate import Translator, localize

logger = logging.getLogger(__name__)

_ANCHOR_TRIES = 3
_ANCHOR_WAIT = 0.2  # seconds between two tries of an anchor write
_NOTE_MAX = 200  # characters of an answer a run's live message takes as a line of its log
_PR_NUMBER = re.compile(r"/(?:pull|merge_requests)/(\d+)/?$")


def run_subject(run: SkillRun) -> str:
    """The subject of the run's live message: its PR once `pr_url` names one, else its ticket."""
    found = _PR_NUMBER.search(run.pr_url)
    if found is None:
        return ticket_subject(run.scope, run.ticket_id)
    return pr_subject(run.scope, int(found[1]))


class SendError(Exception):
    """A message did not go out, or went out without its anchor. The text names the exception's class only: a
    Telegram error text can hold the bot token. `ids`: the parts the failed send got out, anchored, before it
    stopped."""

    def __init__(self, message: str, ids: list[int] | None = None) -> None:
        super().__init__(message)
        self.ids = list(ids or [])


class SkillChat:
    def __init__(self, notifier: Any, store: SkillStore, now: Callable[[], datetime] = utcnow,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, translator: Translator | None = None,
                 live: LiveMessages | None = None):
        self._notifier = notifier  # send_message(chat_id, text, buttons=, reply_to_message_id=) -> the message id
        self._store = store
        self._now = now
        self._sleep = sleep
        self._translator = translator  # the skill's text's (None: it goes out as the skill wrote it)
        self._live = live  # the live messages' layer (None: no message is live)

    async def localize(self, text: str) -> str:
        """`text` with its model-written texts in the current Telegram language (as they are without a translator
        or when the translation fails), unmarked."""
        return await localize(text, self._translator)

    async def send(self, run: SkillRun, text: str, buttons: list[Button] | None = None, skip: int = 0) -> list[int]:
        """Send `text` to the run's chat in parts, its model-written texts in the current Telegram language, the
        buttons on the last, each part anchored to the run before the next goes out; return the message ids of the parts it sent, in order. The first `skip` parts are left
        out: an earlier send got them out. A failed send or anchor write raises SendError with the parts sent
        before it: a reply to an unanchored message would reach the intent parser, so a part that could not be
        anchored is deleted first (once; parts already anchored stay)."""
        # Whole, before the split: a mark is never cut in two.
        text = await self.localize(text)
        parts = _parts(text)
        ids: list[int] = []
        for n, part in enumerate(parts, 1):
            if n <= skip:
                continue
            try:
                message_id = await self._notifier.send_message(
                    run.chat_id, part, buttons=buttons if n == len(parts) else None)
            except Exception as e:
                raise SendError(f"not sent: {type(e).__name__}", ids) from None
            try:
                await self._anchor(run.chat_id, message_id, run.id)
            except SendError as e:
                await self._delete(run.chat_id, message_id, run.id)
                raise SendError(str(e), ids) from None
            ids.append(message_id)
        return ids

    async def answer(self, run: SkillRun | None, chat_id: str, reply_to: int, text: str) -> None:
        """Send `text` as one reply to `reply_to`, anchored to the run; an answer that could not be anchored is
        deleted, as in send. An answer about no run is a dead end: its anchor names no run, so a reply to it is the
        skill flow's, never the intent parser's. That anchor is best effort: the answer stays when it cannot be
        written, for the operator to read. Failures are logged, never raised: what the answer reports is already
        done."""
        try:
            message_id = await self._notifier.send_message(chat_id, text, reply_to_message_id=reply_to)
        except Exception as e:
            logger.warning("Skill-run answer to message %d in chat %s not sent: %s",
                           reply_to, chat_id, type(e).__name__)
            return
        try:
            await self._anchor(chat_id, message_id, "" if run is None else run.id)
        except SendError as e:
            if run is None:
                logger.warning("Skill-run answer in chat %s kept without its dead-end anchor: %s", chat_id, e)
                return
            # A warning: the answer is deleted next, and only a failed delete leaves a reply to reach the parser.
            logger.warning("Skill-run answer in chat %s (run %s): %s", chat_id, run.id, e)
            await self._delete(chat_id, message_id, run.id)

    async def adopt(self, run: SkillRun, ids: list[int], text: str,
                    buttons: list[Button] | None) -> None:
        """The run's message, every part out (`ids`; `text` as it was sent, in the run's language),
        becomes the live message of the run's subject. A PR's message also takes over the ticket's:
        the run's last message before its PR. Never raises: the message is out."""
        if self._live is None or not ids:
            return
        subject = run_subject(run)
        ticket = ticket_subject(run.scope, run.ticket_id)
        await self._live.adopt(run.chat_id, subject, ids, _parts(text), buttons, owner=_owner(run),
                               replaces=[ticket] if subject != ticket else [])

    async def note(self, run: SkillRun, text: str) -> bool:
        """`text` as a line of the log of the run's live message; whether the message shows it.
        False for a text of more than one line or over _NOTE_MAX characters, and when the run's
        subject has no live message of the run's own: the caller then sends it as a reply."""
        if self._live is None or "\n" in text or len(text) > _NOTE_MAX:
            return False
        return await self._live.note(run.chat_id, run_subject(run), text, owner=_owner(run))

    async def settle(self, run: SkillRun) -> None:
        """The run was taken (approved, dropped or replied to; `run` as taken): the message that
        asked keeps Drop alone while the run can still be dropped, else loses its buttons. Only
        while that message is the run's live message: a newer one of the run keeps its own, and a
        message that did not ask gets no Drop, which would be refused there."""
        if self._live is None:
            return
        buttons = _drop(run) if run.state in DROPPABLE_STATES else None
        await self._live.set_buttons(run.chat_id, run_subject(run), _owner(run), buttons,
                                     ids=run.ask_message_ids)

    def moved(self, chat_id: str, owner: str, old_ids: list[int], new_ids: list[int]) -> None:
        """The run family's move handler (LiveMessages.on_move): the run's message was sent again as
        `new_ids`. Each new part becomes a reply anchor to the run, and when the message moved is
        the one that asked, the run's ask_message_ids become the new ids, so Approve and Drop count
        on them. Raises when the run is gone or the store fails: the layer then undoes the move."""
        run_id = owner.removeprefix("run:")
        run = self._store.run(run_id)
        if run is None:
            raise LookupError(f"run {run_id} is gone")
        stamp = self._now().isoformat()
        for message_id in new_ids:
            self._store.add_anchor(chat_id, message_id, run_id, stamp)
        if set(run.ask_message_ids) == set(old_ids):
            self._store.set_ask_message_ids(run_id, new_ids, stamp)

    async def _delete(self, chat_id: str, message_id: int, run_id: str) -> None:
        try:
            await self._notifier.delete_message(chat_id, message_id)
        except Exception as e:
            logger.error("Skill-run message %d in chat %s (run %s) is not anchored and not deleted: %s; a reply to "
                         "it is not the skill flow's and reaches the ticket pipeline's commands: delete the message "
                         "by hand", message_id, chat_id, run_id, type(e).__name__)

    async def _anchor(self, chat_id: str, message_id: int, run_id: str) -> None:
        for attempt in range(1, _ANCHOR_TRIES + 1):
            try:
                self._store.add_anchor(chat_id, message_id, run_id, self._now().isoformat())
                return
            except Exception as e:
                if attempt == _ANCHOR_TRIES:
                    raise SendError(f"message {message_id} not anchored: {type(e).__name__}") from None
                await self._sleep(_ANCHOR_WAIT)


def _parts(text: str) -> list[str]:
    """The parts `text` goes out in. A blank one is left out: Telegram rejects a blank text, and the
    runner would send it again on every cycle."""
    return [part for part in split_message(text, MESSAGE_LIMIT) if part.strip()]


def _owner(run: SkillRun) -> str:
    """The owner of a run's live message."""
    return f"run:{run.id}"


def _drop(run: SkillRun) -> list[Button]:
    """The run's Drop button alone, as its message that asked shows it."""
    return run_buttons(run, ("drop",), ())
