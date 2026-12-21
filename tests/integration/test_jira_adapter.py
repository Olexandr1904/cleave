"""Integration tests for Jira adapter with mocked HTTP."""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import respx

from integrations.base.tracker import StatusChange, TicketComment
from integrations.jira.jira_adapter import JiraAdapter


@pytest.fixture
def adapter():
    return JiraAdapter(
        url="https://test.atlassian.net",
        email="test@example.com",
        token="fake-token",
        project_key="TEST",
        trigger_labels=["ai-ready"],
        ignore_labels=["blocked"],
    )


MOCK_ISSUE = {
    "key": "TEST-123",
    "self": "https://test.atlassian.net/rest/api/3/issue/10001",
    "fields": {
        "summary": "Add login button",
        "description": {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Implement login"}]}
        ]},
        "labels": ["ai-ready", "repo:test-repo"],
        "priority": {"name": "High"},
        "sprint": None,
        "issuelinks": [],
        "assignee": None,
        "reporter": {"displayName": "Alice"},
    },
}


class TestJiraPollTickets:
    @respx.mock
    async def test_poll_returns_tickets(self, adapter):
        respx.post(
            "https://test.atlassian.net/rest/api/3/search/jql",
        ).mock(return_value=httpx.Response(200, json={"issues": [MOCK_ISSUE]}))

        tickets = await adapter.poll_tickets()
        assert len(tickets) == 1
        assert tickets[0].id == "TEST-123"
        assert tickets[0].summary == "Add login button"
        assert "ai-ready" in tickets[0].labels

    @respx.mock
    async def test_poll_empty(self, adapter):
        respx.post(
            "https://test.atlassian.net/rest/api/3/search/jql",
        ).mock(return_value=httpx.Response(200, json={"issues": []}))

        tickets = await adapter.poll_tickets()
        assert tickets == []

    async def test_the_poll_reads_every_page(self, adapter):
        request = AsyncMock(side_effect=[
            {"issues": [MOCK_ISSUE], "nextPageToken": "t1"},
            {"issues": [{**MOCK_ISSUE, "key": "TEST-124"}]},
        ])
        with patch.object(adapter, "_request", request):
            tickets = await adapter.poll_tickets()
        assert [t.id for t in tickets] == ["TEST-123", "TEST-124"]
        first, second = (c.kwargs["json"] for c in request.await_args_list)
        assert "nextPageToken" not in first
        assert second["nextPageToken"] == "t1"

    async def test_a_poll_that_never_ends_stops_after_twenty_pages(self, adapter, caplog):
        # Each answer offers one more page, with a token never seen before.
        request = AsyncMock(side_effect=(
            {"issues": [{**MOCK_ISSUE, "key": f"TEST-{n}"}], "nextPageToken": f"t{n}"} for n in range(1, 100)
        ))
        with patch.object(adapter, "_request", request):
            tickets = await adapter.poll_tickets()
        assert request.await_count == 20
        assert [t.id for t in tickets] == [f"TEST-{n}" for n in range(1, 21)]
        assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1

    async def test_a_poll_whose_page_token_repeats_stops_there(self, adapter, caplog):
        request = AsyncMock(return_value={"issues": [MOCK_ISSUE], "nextPageToken": "t1"})
        with patch.object(adapter, "_request", request):
            tickets = await adapter.poll_tickets()
        assert request.await_count == 2
        assert [t.id for t in tickets] == ["TEST-123", "TEST-123"]
        assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1


class TestJiraGetTicket:
    @respx.mock
    async def test_get_ticket(self, adapter):
        respx.get(
            "https://test.atlassian.net/rest/api/3/issue/TEST-123",
        ).mock(return_value=httpx.Response(200, json=MOCK_ISSUE))

        ticket = await adapter.get_ticket("TEST-123")
        assert ticket.id == "TEST-123"
        assert ticket.description == "Implement login"


def test_parse_ticket_reads_type_and_status():
    ticket = JiraAdapter._parse_ticket({"key": "ACME-1", "fields": {
        "summary": "s", "issuetype": {"name": "Bug"}, "status": {"name": "To Do"}}})
    assert (ticket.issue_type, ticket.status) == ("Bug", "To Do")


def test_parse_ticket_without_type_and_status_reads_empty():
    ticket = JiraAdapter._parse_ticket(MOCK_ISSUE)
    assert (ticket.issue_type, ticket.status) == ("", "")


class TestJiraTransition:
    @respx.mock
    async def test_transition_ticket(self, adapter):
        respx.get(
            "https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions",
        ).mock(return_value=httpx.Response(200, json={
            "transitions": [
                {"id": "31", "name": "In Progress", "to": {"name": "In Progress"}},
                {"id": "41", "name": "Done", "to": {"name": "Done"}},
            ]
        }))
        respx.post(
            "https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions",
        ).mock(return_value=httpx.Response(204))

        await adapter.transition_ticket("TEST-123", "In Progress")

    @respx.mock
    async def test_transition_not_found(self, adapter):
        respx.get(
            "https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions",
        ).mock(return_value=httpx.Response(200, json={"transitions": []}))
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123").mock(
            return_value=httpx.Response(200, json={"fields": {"status": {"name": "Open"}}}))

        with pytest.raises(ValueError, match="Cannot transition"):
            await adapter.transition_ticket("TEST-123", "Nonexistent")

    @respx.mock
    async def test_a_transition_it_was_not_told_to_take_is_never_taken(self, adapter):
        """From an "Open" status the first transition offered can be "Resolve Issue": it is never a step."""
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(200, json={"transitions": [
                {"id": "5", "name": "Resolve Issue", "to": {"name": "Resolved"}},
                {"id": "61", "name": "Accept to Develop", "to": {"name": "Ready For Development"}},
            ]}))
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123").mock(
            return_value=httpx.Response(200, json={"fields": {"status": {"name": "Open"}}}))
        posted = respx.post("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(204))

        with pytest.raises(ValueError, match=r"Cannot transition TEST-123 to 'In Progress'.*Resolved"):
            await adapter.transition_ticket("TEST-123", "In Progress")
        assert not posted.called

    @respx.mock
    async def test_steps_through_the_statuses_it_is_told_to(self):
        adapter = JiraAdapter(url="https://test.atlassian.net", email="e", token="t", project_key="TEST",
                              transition_via=["Ready For Development", "In Progress"])
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(side_effect=[
            httpx.Response(200, json={"transitions": [
                {"id": "5", "name": "Resolve Issue", "to": {"name": "Resolved"}},
                {"id": "61", "name": "Accept to Develop", "to": {"name": "Ready For Development"}},
            ]}),
            httpx.Response(200, json={"transitions": [
                {"id": "64", "name": "On Hold", "to": {"name": "On Hold"}},
                {"id": "62", "name": "Start Progress", "to": {"name": "In Progress"}},
            ]}),
            httpx.Response(200, json={"transitions": [
                {"id": "5", "name": "Resolve Issue", "to": {"name": "Resolved"}},
                {"id": "63", "name": "Ready For Build", "to": {"name": "Ready for Build"}},
            ]}),
        ])
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123").mock(
            return_value=httpx.Response(200, json={"fields": {"status": {"name": "Open"}}}))
        posted = respx.post("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(204))

        await adapter.transition_ticket("TEST-123", "Ready for Build")
        ids = [json.loads(call.request.content)["transition"]["id"] for call in posted.calls]
        assert ids == ["61", "62", "63"]

    @respx.mock
    async def test_a_status_already_visited_is_not_stepped_into_again(self):
        adapter = JiraAdapter(url="https://test.atlassian.net", email="e", token="t", project_key="TEST",
                              transition_via=["Ready For Development", "In Progress"])
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(side_effect=[
            httpx.Response(200, json={"transitions": [
                {"id": "62", "name": "Start Progress", "to": {"name": "In Progress"}}]}),
            httpx.Response(200, json={"transitions": [
                {"id": "65", "name": "Stop Progress", "to": {"name": "Ready For Development"}}]}),
            httpx.Response(200, json={"transitions": [
                {"id": "62", "name": "Start Progress", "to": {"name": "In Progress"}}]}),
        ])
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123").mock(
            return_value=httpx.Response(200, json={"fields": {"status": {"name": "Ready For Development"}}}))
        posted = respx.post("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(204))

        with pytest.raises(ValueError, match="Cannot transition"):
            await adapter.transition_ticket("TEST-123", "Ready for Build")
        assert len(posted.calls) == 2

    @respx.mock
    async def test_a_ticket_already_in_the_status_is_left_as_it_is(self, adapter):
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(200, json={"transitions": [
                {"id": "5", "name": "Resolve Issue", "to": {"name": "Resolved"}}]}))
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123").mock(
            return_value=httpx.Response(200, json={"fields": {"status": {"name": "In Progress"}}}))
        posted = respx.post("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(204))

        await adapter.transition_ticket("TEST-123", "in progress")
        assert not posted.called

    @respx.mock
    async def test_a_move_into_a_dated_status_sets_its_empty_date_fields_to_today(self):
        """A workflow can require dates on a transition: Cleave sets the ones the ticket has no value for."""
        adapter = JiraAdapter(url="https://test.atlassian.net", email="e", token="t", project_key="TEST",
                              transition_via=["In Progress"],
                              transition_dates={"In Progress": ["customfield_10015", "duedate"]})
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(side_effect=[
            httpx.Response(200, json={"transitions": [
                {"id": "62", "name": "Start Progress", "to": {"name": "In Progress"}}]}),
            httpx.Response(200, json={"transitions": [
                {"id": "63", "name": "Ready For Build", "to": {"name": "Ready for Build"}}]}),
        ])
        fields = respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123").mock(
            return_value=httpx.Response(200, json={"fields": {
                "status": {"name": "Reopened"}, "customfield_10015": None, "duedate": "2026-12-04"}}))
        posted = respx.post("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(204))

        await adapter.transition_ticket("TEST-123", "Ready for Build")
        bodies = [json.loads(call.request.content) for call in posted.calls]
        assert bodies == [
            {"transition": {"id": "62"}, "fields": {"customfield_10015": date.today().isoformat()}},
            {"transition": {"id": "63"}},
        ]
        assert any(call.request.url.params.get("fields") == "customfield_10015,duedate" for call in fields.calls)

    @respx.mock
    async def test_a_refused_transition_says_what_jira_said(self, adapter):
        respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(200, json={"transitions": [
                {"id": "62", "name": "Start Progress", "to": {"name": "In Progress"}}]}))
        respx.post("https://test.atlassian.net/rest/api/3/issue/TEST-123/transitions").mock(
            return_value=httpx.Response(400, json={
                "errorMessages": ["Field Due date is required.", "Field Start date is required."], "errors": {}}))

        with patch("integrations.jira.jira_adapter.RETRY_BACKOFF", [0, 0, 0]), \
                pytest.raises(ValueError) as refused:
            await adapter.transition_ticket("TEST-123", "In Progress")
        assert str(refused.value) == ("Jira refused 'Start Progress' on TEST-123: "
                                      "Field Due date is required. Field Start date is required.")


class TestJiraComment:
    @staticmethod
    async def _posted(adapter, comment: str) -> dict:
        """The ADF body add_comment sends for `comment`."""
        with respx.mock:
            route = respx.post(
                "https://test.atlassian.net/rest/api/3/issue/TEST-123/comment",
            ).mock(return_value=httpx.Response(201, json={"id": "1"}))
            await adapter.add_comment("TEST-123", comment)
        return json.loads(route.calls[0].request.content)["body"]

    async def test_add_comment_one_line_is_one_text(self, adapter):
        body = await self._posted(adapter, "Pipeline started")
        assert body == {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Pipeline started"}]},
        ]}

    async def test_add_comment_blank_line_starts_a_paragraph(self, adapter):
        # Jira shows a "\n" inside a text node as a space: the note after "PR opened" ran on in one line.
        body = await self._posted(adapter, "PR opened: https://x/pr/1\n\nFirst line\nSecond line")
        assert body["content"] == [
            {"type": "paragraph", "content": [{"type": "text", "text": "PR opened: https://x/pr/1"}]},
            {"type": "paragraph", "content": [
                {"type": "text", "text": "First line"},
                {"type": "hardBreak"},
                {"type": "text", "text": "Second line"},
            ]},
        ]

    async def test_add_comment_normalises_breaks_and_blank_runs(self, adapter):
        body = await self._posted(adapter, "\r\n  \nA\r\nB\r\n\r\n \t \n\nC\n\n")
        assert body["content"] == [
            {"type": "paragraph", "content": [
                {"type": "text", "text": "A"}, {"type": "hardBreak"}, {"type": "text", "text": "B"},
            ]},
            {"type": "paragraph", "content": [{"type": "text", "text": "C"}]},
        ]

    async def test_add_comment_lone_carriage_return_is_a_break(self, adapter):
        body = await self._posted(adapter, "A\rB")
        assert body["content"] == [{"type": "paragraph", "content": [
            {"type": "text", "text": "A"}, {"type": "hardBreak"}, {"type": "text", "text": "B"},
        ]}]

    async def test_add_comment_only_whitespace(self, adapter):
        # ADF refuses an empty text node; a paragraph with no content is valid.
        body = await self._posted(adapter, " \n\n ")
        assert body["content"] == [{"type": "paragraph", "content": []}]

    async def test_add_comment_reads_back_with_its_prefix(self, adapter):
        # Intake and base rules know Cleave's own comment by its first words (PR_COMMENTS).
        from integrations.jira.jira_adapter import _extract_adf_text
        body = await self._posted(adapter, "PR opened: https://x/pr/1\n\nFirst line\nSecond line")
        text = _extract_adf_text(body)
        assert text == "PR opened: https://x/pr/1\nFirst line\nSecond line"
        assert text.startswith("PR opened: ")


class TestJiraRetry:
    @respx.mock
    async def test_retries_on_timeout(self, adapter):
        route = respx.get("https://test.atlassian.net/rest/api/3/issue/TEST-123")
        route.side_effect = [
            httpx.TimeoutException("timeout"),
            httpx.Response(200, json=MOCK_ISSUE),
        ]

        ticket = await adapter.get_ticket("TEST-123")
        assert ticket.id == "TEST-123"

    @respx.mock
    async def test_auth_failure_no_retry(self, adapter):
        respx.get(
            "https://test.atlassian.net/rest/api/3/issue/TEST-123",
        ).mock(return_value=httpx.Response(401))

        with pytest.raises(httpx.HTTPStatusError):
            await adapter.get_ticket("TEST-123")


def test_build_jql_ands_multiple_trigger_labels():
    adapter = JiraAdapter(
        url="https://example.atlassian.net",
        email="bot@example.com",
        token="tok",
        project_key="ACME",
        trigger_labels=["ai-pipeline", "acme-mobile"],
    )
    jql = adapter._build_todo_jql()
    assert 'labels = "ai-pipeline"' in jql
    assert 'labels = "acme-mobile"' in jql
    assert jql.count("AND") >= 3  # project AND label1 AND label2 AND status


@pytest.mark.asyncio
async def test_get_comments_returns_ticketcomment_list() -> None:
    adapter = JiraAdapter(
        url="https://x", email="e", token="t", project_key="P",
    )
    raw = {
        "fields": {
            "comment": {
                "comments": [
                    {
                        "id": "1001",
                        "author": {"displayName": "Alice"},
                        "created": "2026-05-10T12:00:00.000+0000",
                        "body": "first comment",
                    },
                    {
                        "id": "1002",
                        "author": {"displayName": "Bob"},
                        "created": "2026-05-11T09:00:00.000+0000",
                        "body": {
                            "type": "doc", "version": 1,
                            "content": [{"type": "paragraph", "content": [
                                {"type": "text", "text": "ADF comment"},
                            ]}],
                        },
                    },
                ],
            },
        },
    }
    with patch.object(adapter, "_request", AsyncMock(return_value=raw)):
        comments = await adapter.get_comments("PROJ-1")

    assert len(comments) == 2
    assert isinstance(comments[0], TicketComment)
    assert comments[0].id == "1001"
    assert comments[0].author == "Alice"
    assert comments[0].body == "first comment"
    assert comments[0].created == "2026-05-10"
    assert comments[1].body == "ADF comment"


@pytest.mark.asyncio
async def test_get_status_history_returns_status_changes() -> None:
    adapter = JiraAdapter(url="https://x", email="e", token="t", project_key="P")
    raw = {
        "changelog": {
            "histories": [
                {
                    "created": "2026-05-10T08:00:00.000+0000",
                    "author": {"displayName": "Alice"},
                    "items": [
                        {"field": "status", "fromString": "To Do",
                         "toString": "In Progress"},
                        {"field": "labels", "fromString": "", "toString": "x"},
                    ],
                },
                {
                    "created": "2026-05-11T15:00:00.000+0000",
                    "author": {"displayName": "Bob"},
                    "items": [
                        {"field": "status", "fromString": "In Progress",
                         "toString": "In Review"},
                    ],
                },
            ],
        },
    }
    with patch.object(adapter, "_request", AsyncMock(return_value=raw)):
        history = await adapter.get_status_history("PROJ-1")

    assert len(history) == 2  # non-status items skipped
    assert all(isinstance(h, StatusChange) for h in history)
    assert history[0].from_status == "To Do"
    assert history[0].to_status == "In Progress"
    assert history[0].created == "2026-05-10"
    assert history[1].to_status == "In Review"


@pytest.mark.asyncio
async def test_download_attachment_returns_bytes(monkeypatch) -> None:
    adapter = JiraAdapter(url="https://x", email="e", token="t", project_key="P")
    response = MagicMock()
    response.status_code = 200
    response.content = b"file bytes"
    response.request = MagicMock()

    class DummyClient:
        def __init__(self, *a, **kw): pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return None
        async def get(self, url, headers=None, follow_redirects=False):
            return response

    monkeypatch.setattr("integrations.jira.jira_adapter.httpx.AsyncClient", DummyClient)
    data = await adapter.download_attachment("https://x/file")
    assert data == b"file bytes"


@pytest.mark.asyncio
async def test_list_transitions_returns_to_names() -> None:
    adapter = JiraAdapter(url="https://x", email="e", token="t", project_key="P")
    raw = {"transitions": [
        {"id": "21", "name": "Start Review", "to": {"name": "In Review"}},
        {"id": "31", "name": "Send Back",    "to": {"name": "To Do"}},
        {"id": "41", "name": "Close",        "to": {"name": ""}},  # falls back to name
    ]}
    with patch.object(adapter, "_request", AsyncMock(return_value=raw)):
        names = await adapter.list_transitions("PROJ-1")
    assert names == ["In Review", "To Do", "Close"]


def test_extract_adf_text_preserves_media_reference() -> None:
    """A pasted image in an ADF body becomes an [image: name] placeholder
    so the agent knows the comment has a visual to inspect."""
    from integrations.jira.jira_adapter import _extract_adf_text

    adf = {
        "type": "doc", "version": 1,
        "content": [
            {"type": "paragraph", "content": [
                {"type": "text", "text": "See the crash below"},
            ]},
            {"type": "mediaSingle", "content": [
                {"type": "media", "attrs": {
                    "type": "file", "id": "abc-123",
                    "collection": "x", "alt": "crash-screenshot.png",
                }},
            ]},
        ],
    }
    text = _extract_adf_text(adf)
    assert "See the crash below" in text
    assert "[image: crash-screenshot.png]" in text


def test_extract_adf_text_media_falls_back_to_id() -> None:
    """When a media node has no alt filename, fall back to its id."""
    from integrations.jira.jira_adapter import _extract_adf_text

    adf = {
        "type": "doc", "version": 1,
        "content": [
            {"type": "mediaSingle", "content": [
                {"type": "media", "attrs": {"type": "file", "id": "uuid-9"}},
            ]},
        ],
    }
    assert "[image: uuid-9]" in _extract_adf_text(adf)


def test_extract_adf_text_keeps_smart_links() -> None:
    """Jira turns a pasted link into a smart link (inlineCard, blockCard, embedCard), which holds no text node: its
    URL is kept where it stands."""
    from integrations.jira.jira_adapter import _extract_adf_text

    mr = "https://gitlab.example.com/mobile/app/-/merge_requests"
    adf = {
        "type": "doc", "version": 1,
        "content": [
            {"type": "paragraph", "content": [
                {"type": "text", "text": "Seen on "},
                {"type": "inlineCard", "attrs": {"url": f"{mr}/44"}},
                {"type": "text", "text": " again"},
            ]},
            {"type": "blockCard", "attrs": {"url": f"{mr}/45"}},
            {"type": "embedCard", "attrs": {"url": "https://example.com/build/7", "layout": "wide"}},
        ],
    }
    assert _extract_adf_text(adf) == f"Seen on {mr}/44 again\n{mr}/45\nhttps://example.com/build/7"


def test_extract_adf_text_keeps_a_links_target() -> None:
    """A link's target is kept after its text, unless the text is the target itself."""
    from integrations.jira.jira_adapter import _extract_adf_text

    def linked(text, href):
        return {"type": "text", "text": text, "marks": [{"type": "strong"}, {"type": "link", "attrs": {"href": href}}]}

    adf = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [
        linked("the fix", "https://github.com/acme/app/pull/8"), {"type": "text", "text": " and "},
        linked("https://example.com/x", "https://example.com/x"),
    ]}]}
    assert _extract_adf_text(adf) == "the fix (https://github.com/acme/app/pull/8) and https://example.com/x"


def test_extract_adf_text_gives_a_links_target_once_after_all_its_text() -> None:
    """Jira splits a link's text into a node per mark (bold, code, …): the target follows the last of them, once."""
    from integrations.jira.jira_adapter import _extract_adf_text

    pr, mr = "https://github.com/acme/app/pull/8", "https://gitlab.example.com/mobile/app/-/merge_requests/9"

    def linked(text, href, *marks):
        return {"type": "text", "text": text,
                "marks": [*({"type": mark} for mark in marks), {"type": "link", "attrs": {"href": href}}]}

    adf = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [
        linked("the ", pr), linked("fix", pr, "strong"), linked(" here", pr, "em"),
        linked("MR", mr), {"type": "text", "text": " too"},
    ]}]}
    assert _extract_adf_text(adf) == f"the fix here ({pr})MR ({mr}) too"


def test_extract_adf_text_keeps_action_items_and_decisions() -> None:
    from integrations.jira.jira_adapter import _extract_adf_text

    mr = "https://gitlab.example.com/mobile/app/-/merge_requests/44"
    adf = {"type": "doc", "version": 1, "content": [
        {"type": "taskList", "attrs": {"localId": "t"}, "content": [
            {"type": "taskItem", "attrs": {"localId": "t1", "state": "TODO"}, "content": [
                {"type": "text", "text": "Retest on "}, {"type": "inlineCard", "attrs": {"url": mr}}]},
        ]},
        {"type": "decisionList", "attrs": {"localId": "d"}, "content": [
            {"type": "decisionItem", "attrs": {"localId": "d1", "state": "DECIDED"}, "content": [
                {"type": "text", "text": "Build on the MR"}]},
        ]},
    ]}
    assert _extract_adf_text(adf) == f"Retest on {mr}\nBuild on the MR"


class TestJiraAssigned:
    @respx.mock
    async def test_assigned_todo_asks_for_the_signed_in_accounts_to_do_tickets(self, adapter):
        route = respx.post("https://test.atlassian.net/rest/api/3/search/jql").mock(
            return_value=httpx.Response(200, json={"issues": [MOCK_ISSUE]}))
        tickets = await adapter.list_assigned_todo()
        assert [t.id for t in tickets] == ["TEST-123"]
        jql = json.loads(route.calls[0].request.content)["jql"]
        assert jql == ('project = TEST AND assignee = currentUser() AND statusCategory = "To Do" '
                       'ORDER BY priority ASC, created ASC')
        # Jira's `labels NOT IN (…)` drops the tickets without labels, the very ones wanted.
        assert "labels" not in jql

    async def test_assigned_todo_reads_every_page(self, adapter):
        request = AsyncMock(side_effect=[
            {"issues": [MOCK_ISSUE], "nextPageToken": "t1"},
            {"issues": [{**MOCK_ISSUE, "key": "TEST-124"}]},
        ])
        with patch.object(adapter, "_request", request):
            tickets = await adapter.list_assigned_todo()
        assert [t.id for t in tickets] == ["TEST-123", "TEST-124"]
        assert request.await_args_list[1].kwargs["json"]["nextPageToken"] == "t1"

    @respx.mock
    async def test_add_labels_adds_each_label_and_keeps_the_others(self, adapter):
        route = respx.put("https://test.atlassian.net/rest/api/3/issue/TEST-1").mock(
            return_value=httpx.Response(204))
        await adapter.add_labels("TEST-1", ["ai-ready", "repo:app"])
        assert json.loads(route.calls[0].request.content) == {
            "update": {"labels": [{"add": "ai-ready"}, {"add": "repo:app"}]}}

    @respx.mock
    async def test_add_labels_raises_on_a_refusal(self, adapter, monkeypatch):
        monkeypatch.setattr("asyncio.sleep", AsyncMock())
        respx.put("https://test.atlassian.net/rest/api/3/issue/TEST-1").mock(return_value=httpx.Response(400))
        with pytest.raises(httpx.HTTPStatusError):
            await adapter.add_labels("TEST-1", ["ai-ready"])

    @respx.mock
    async def test_remove_labels_sends_remove_update(self, adapter):
        route = respx.put("https://test.atlassian.net/rest/api/3/issue/ACME-1").mock(
            return_value=httpx.Response(204))
        await adapter.remove_labels("ACME-1", ["app"])
        request = route.calls[0].request
        assert request.method == "PUT"
        assert request.url.path.endswith("/issue/ACME-1")
        assert json.loads(request.content) == {"update": {"labels": [{"remove": "app"}]}}


async def test_the_base_tracker_lists_nothing_and_labels_nothing():
    from integrations.base.tracker import TrackerInterface

    class Bare(TrackerInterface):
        async def poll_tickets(self): return []
        async def get_ticket(self, ticket_id): raise KeyError(ticket_id)
        async def transition_ticket(self, ticket_id, status): pass
        async def add_comment(self, ticket_id, comment): pass
        async def get_comments(self, ticket_id): return []
        async def get_status_history(self, ticket_id): return []
        async def download_attachment(self, url): return b""
        async def list_transitions(self, ticket_id): return []

    assert await Bare().list_assigned_todo() is None
    with pytest.raises(NotImplementedError):
        await Bare().add_labels("ACME-1", ["x"])
    with pytest.raises(NotImplementedError):
        await Bare().remove_labels("ACME-1", ["x"])


@respx.mock
async def test_assigned_todo_leaves_out_the_statuses_the_column_hides():
    adapter = JiraAdapter(url="https://test.atlassian.net", email="test@example.com", token="fake-token",
                          project_key="TEST", todo_hidden_statuses=["On Hold", 'Odd "one"'])
    route = respx.post("https://test.atlassian.net/rest/api/3/search/jql").mock(
        return_value=httpx.Response(200, json={"issues": []}))
    await adapter.list_assigned_todo()
    assert json.loads(route.calls[0].request.content)["jql"] == (
        'project = TEST AND assignee = currentUser() AND statusCategory = "To Do" '
        'AND status NOT IN ("On Hold", "Odd \\"one\\"") ORDER BY priority ASC, created ASC')
