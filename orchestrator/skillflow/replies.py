"""SkillReplies: a reply to a skill run's message, or a tap on its Approve / Drop / Back to Unsorted / Move buttons,
made one compare-and-set on the run.

Approve (the button, or a reply that is an OK word), Drop, Back to Unsorted and Move count only on the run's newest
message that went out with buttons, and not while a newer one waits in its outbox: an approval binds to what was
shown. A Move names its repo (repo_tag), which must still be among the run's targets at the tap (else the answer is
that the repo cannot take the ticket now). Any other reply is
new information for the session, taken on any message of the run. Inside a plan review neither reaches the session: its
stop before code has not reached the operator yet. The runner alone saves run objects and sends outboxes: a
change here is one SkillStore.claim, so a second tap finds nothing to take, and every answer is one SkillChat.answer,
or a line of the run's live message (SkillChat.note). A run taken keeps Drop alone on the live message that asked
while it can be dropped, and no button after (SkillChat.settle). An answer about no run is a dead end: a reply to it
is answered here, never left to the intent parser. Answers are in the language of the run's project (language_of),
an answer about no run in the chat's.

The comparisons of the staged and the skill flow are gone; their old messages are still anchored, to ids that begin
"cmp:". A reply to one is answered that comparisons are gone, and a tap on one of their buttons is an unknown action.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from orchestrator.reviewer.service import _where, utcnow
from orchestrator.skillflow.actions import SkillActions, outcome_text
from orchestrator.skillflow.chat import SkillChat
from orchestrator.skillflow.messages import repo_tag
from orchestrator.skillflow.models import SkillRun
from orchestrator.skillflow.store import SkillStore
from orchestrator.tg_i18n import ENGLISH, N_, current_language, telegram_language, tr

logger = logging.getLogger(__name__)

OK_WORDS = frozenset({"ok", "okay", "yes", "go", "approve", "ок", "окей", "так", "да", "добре"})

# TelegramAdapter.start_polling() keeps pending updates: a reply older than this (one sent while the daemon was down,
# say) changes nothing.
_REPLY_MAX_AGE = timedelta(minutes=15)
_TAPS = {"sk_ok": "approve", "sk_drop": "drop", "sk_un": "unsort", "sk_mv": "move"}
_NOT_KNOWN = N_("This skill run is not known; nothing was done.")
_UNREADABLE = N_("This skill run cannot be read; nothing was done.")
_NOT_LATEST = N_("That is not this run's latest message; nothing was done. Use the newest one.")
_NO_TARGET = N_("That repo cannot take this ticket now; nothing was done.")
_DEAD_END = N_("Reply to a skill run's own message to act on it; nothing was done.")
_UNKNOWN_ACTION = N_("Unknown action; nothing was done.")
# The command handler's answer too, when the daemon has no skill flow at all.
SKILL_OFF = N_("The skill flow is off on this daemon; nothing was done.")
# The anchors of the removed comparison's messages.
_OLD_COMPARISON = "cmp:"
_COMPARISON_GONE = N_("Comparisons with the staged flow are gone; nothing was done.")



class SkillReplies:
    def __init__(self, store: SkillStore, chat: SkillChat, wake: Callable[[], None],
                 now: Callable[[], datetime] = utcnow, *,
                 language_of: Callable[[str, str], str] = lambda scope, chat_id: ENGLISH,
                 actions: SkillActions | None = None) -> None:
        self._store = store
        self._chat = chat
        self._now = now
        self._language_of = language_of  # (scope, chat_id): scope "" when the answer is about nothing known
        # The rules of a run's actions. One built here settles in the language current at the take: _act's, the
        # run's.
        self._actions = actions or SkillActions(store, chat, wake, now,
                                                language_of=lambda scope: current_language())

    def is_anchor(self, chat_id: str, message_id: int) -> bool:
        """Whether the message is a skill run's (or an old comparison's); a store error propagates (the caller
        answers it)."""
        return self._store.anchor(chat_id, message_id) is not None

    async def handle_reply(self, chat_id: str, message_id: int, text: str, sent_at: datetime | None = None) -> None:
        """Act on a reply to a run's message, or answer why nothing is done. `sent_at` is the reply's Telegram date:
        a reply to a run's message older than _REPLY_MAX_AGE changes nothing. Never raises (cancellation aside)."""
        try:
            # Called for anchors only (is_anchor): an anchor gone since, or one whose run cannot be read, is
            # answered here all the same, never left to the intent parser.
            run_id = self._store.anchor(chat_id, message_id)
            run = None if not run_id or run_id.startswith(_OLD_COMPARISON) else self._store.run(run_id)
            now = self._now()
            with telegram_language(self._language_of("" if run is None else run.scope, chat_id)):
                if run_id == "":  # a dead end: an answer about no run
                    await self._chat.answer(None, chat_id, message_id, tr(_DEAD_END))
                elif run_id.startswith(_OLD_COMPARISON):
                    await self._chat.answer(None, chat_id, message_id, tr(_COMPARISON_GONE))
                elif run is None:
                    await self._chat.answer(None, chat_id, message_id, tr(_UNREADABLE))
                elif sent_at is not None and now - sent_at > _REPLY_MAX_AGE:
                    await self._answer(run, chat_id, message_id, _too_old_line(sent_at, now))
                elif _is_ok(text):
                    await self._act(run, "approve", chat_id, message_id)
                else:
                    await self._act(run, "text", chat_id, message_id, text)
        except Exception as e:
            await self._internal_error(chat_id, message_id, e)

    async def handle_callback(self, action: str, target: str, chat_id: str, message_id: int) -> None:
        """A tap on Approve (sk_ok), Drop (sk_drop), Back to Unsorted (sk_un) or Move (sk_mv) of a run's message
        `message_id`; `target` is the run's id, for Move "<run id>:<repo_tag of the repo>". A tap carries no
        date of its own: no age rule. Never raises (cancellation aside)."""
        try:
            what = _TAPS.get(action)
            run_id, _, tag = target.partition(":") if what == "move" else (target, "", "")
            run = None if what is None else self._store.run(run_id)
            with telegram_language(self._language_of("" if run is None else run.scope, chat_id)):
                if what is None:
                    logger.warning("Skill-run button %r not known: nothing was done", action)
                    await self._chat.answer(None, chat_id, message_id, tr(_UNKNOWN_ACTION))
                elif run is None:
                    await self._chat.answer(None, chat_id, message_id, tr(_NOT_KNOWN))
                else:
                    await self._act(run, what, chat_id, message_id, tag=tag)
        except Exception as e:
            await self._internal_error(chat_id, message_id, e)

    async def answer(self, chat_id: str, reply_to: int, text: str) -> None:
        """An answer about no run that the command handler sends itself ("Reply not handled"): a dead end like this
        module's own, so a reply to it is the skill flow's too. Never raises."""
        await self._chat.answer(None, chat_id, reply_to, text)

    async def _act(self, run: SkillRun, what: str, chat_id: str, message_id: int, text: str = "",
                   tag: str = "") -> None:
        """`what` (approve, text, drop, unsort or move) on the run as read, or the answer why nothing is done; in the
        current language, the run's. `tag`: move's, the repo_tag of its repo."""
        # Correct only because no await falls between this read and the layer's claim: the daemon's one event loop
        # runs no tap or keeper cycle in between. Keep it that way, or the verdict can be claimed meanwhile.
        target = ""
        if what == "move":
            # Move's refusals but its target's first (they are unsort's): a dropped run answers its state, a layer
            # without the moves that it cannot move.
            if (refusal := self._actions.refusal(run, "unsort")) is not None:
                await self._answer(run, chat_id, message_id, outcome_text(refusal))
                return
            # The repo the button named, among the targets as they are now; never another one.
            named = [repo for repo in self._actions.targets(run) if repo_tag(repo) == tag]
            if len(named) > 1:   # the tag names two targets: the tap cannot tell which, so neither is chosen
                await self._answer(run, chat_id, message_id, tr(_NO_TARGET))
                return
            target = named[0] if named else ""
            if not target:   # no longer a target since the message, or a tap on an older message
                await self._answer(run, chat_id, message_id,
                                   tr(_NO_TARGET if message_id in run.ask_message_ids else _NOT_LATEST))
                return
        refusal = self._actions.refusal(run, what, target)
        if refusal is not None:
            await self._answer(run, chat_id, message_id, outcome_text(refusal))
            return
        if what != "text" and message_id not in run.ask_message_ids:
            await self._answer(run, chat_id, message_id, tr(_NOT_LATEST))
            return
        outcome = await self._actions.take(run, what, text, target)
        await self._answer(outcome.run or run, chat_id, message_id, outcome_text(outcome))

    async def _answer(self, target: SkillRun, chat_id: str, message_id: int, text: str) -> None:
        """An answer about a run is a line of the run's live message when it can be; else a reply to the message."""
        if await self._chat.note(target, text):
            return
        await self._chat.answer(target, chat_id, message_id, f"{target.ticket_id} · {text}")

    async def _internal_error(self, chat_id: str, message_id: int, e: Exception) -> None:
        # Never the error's text: the class and where it was raised in the log, the class alone in the chat.
        logger.warning("Skill-run reply or tap not handled: %s", _where(e))
        with telegram_language(self._language_of("", chat_id)):
            text = tr("Internal error ({name}); nothing was done.", name=type(e).__name__)
        await self._chat.answer(None, chat_id, message_id, text)


class SkillOff:
    """The skill flow on a daemon that serves no repo: a reply to an old skill-run message, or a tap on
    one of its buttons, is answered "The skill flow is off on this daemon; nothing was done." in the chat's language
    and never reaches the intent parser."""

    def __init__(self, store: SkillStore, chat: SkillChat,
                 language_of: Callable[[str], str] = lambda chat_id: ENGLISH) -> None:
        self._store = store
        self._chat = chat
        self._language_of = language_of  # (chat_id)

    def is_anchor(self, chat_id: str, message_id: int) -> bool:
        """Whether the message is a skill run's (or an old comparison's); a store error propagates (the caller
        answers it)."""
        return self._store.anchor(chat_id, message_id) is not None

    async def handle_reply(self, chat_id: str, message_id: int, text: str, sent_at: datetime | None = None) -> None:
        await self._off(chat_id, message_id)

    async def handle_callback(self, action: str, target: str, chat_id: str, message_id: int) -> None:
        await self._off(chat_id, message_id)

    async def answer(self, chat_id: str, reply_to: int, text: str) -> None:
        """An answer the command handler sends itself: a dead end, so a reply to it is answered here too."""
        await self._chat.answer(None, chat_id, reply_to, text)

    async def _off(self, chat_id: str, message_id: int) -> None:
        with telegram_language(self._language_of(chat_id)):
            await self._chat.answer(None, chat_id, message_id, tr(SKILL_OFF))


def _is_ok(text: str) -> bool:
    """Whether the reply is one OK word, its case and one closing "." or "!" aside: "ok, but skip the UI tests" is
    new information."""
    word = text.strip().casefold()
    return (word[:-1] if word.endswith((".", "!")) else word) in OK_WORDS


def _too_old_line(sent_at: datetime, now: datetime) -> str:
    """The answer to a reply too old to act on: its time in UTC, its day in front when that is not today."""
    when = sent_at.astimezone(timezone.utc)
    day = "" if when.date() == now.astimezone(timezone.utc).date() else f"{when.day} {when:%b} "
    return tr("Your reply from {when} UTC is more than 15 minutes old; nothing was done. Reply again if it still"
              " holds.", when=f"{day}{when:%H:%M}")
