# Jira Comment Line Breaks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A comment Cleave posts to Jira keeps its line breaks: a blank line starts a new paragraph, a single line break is a line break.

**Architecture:** `JiraAdapter.add_comment` sends the whole comment as one ADF text node today, and Jira shows its `\n`
characters as spaces, so "PR opened: <url>" followed by the session's ticket note, and a Move/Hide comment followed by
its status line, read as one run of text. A module-level `_adf_paragraphs(text)` in `integrations/jira/jira_adapter.py`
turns the text into ADF paragraphs, with `hardBreak` nodes between the lines of one paragraph. Markdown marks stay as
typed (the operator chose line breaks only, no Markdown).

**Tech Stack:** Python 3, httpx, respx, pytest.

**Spec:** the operator's choice in conversation on 2026-12-21: option A, line breaks only.

## Global Constraints

- A blank line (empty or whitespace only) ends a paragraph; several in a row are one break.
- Lines of one paragraph are joined by `{"type": "hardBreak"}`; no text node is empty (ADF refuses an empty text).
- `\r\n` and `\r` count as line breaks.
- A comment of one line is posted exactly as today: one paragraph, one text node.
- Read back through `_extract_adf_text`, a "PR opened: <url>\n\n<note>" comment still starts with "PR opened: ": intake
  and base rules recognise Cleave's own comment by that prefix (`orchestrator/pr_writes.py` `PR_COMMENTS`).
- Trello is unchanged: it renders line breaks itself.
- The repo is public: no ticket keys, company names or local paths in code, tests or docs.

## Review Focus

- A comment with leading or trailing blank lines: no empty paragraph at either end.
- A comment that is only whitespace: a valid ADF doc (one paragraph with no content), not an empty text node.
- A line made only of spaces inside a paragraph run: counts as a blank line, not as a text node of spaces.
- A Windows line ending from a session's file: no stray `\r` in any text node.
- The read-back prefix check above.

---

### Task 1: Paragraphs and line breaks in Jira comments

**Files:**
- Modify: `integrations/jira/jira_adapter.py` (`add_comment`, new `_adf_paragraphs`)
- Test: `tests/integration/test_jira_adapter.py` (`TestJiraComment`)
- Docs: `docs/features/jira-integration.md` (a dated section)

**Interfaces:**
- Produces: `_adf_paragraphs(text: str) -> list[dict]`, the `content` of the comment's ADF doc.

- [ ] **Step 1: Write the failing tests** in `TestJiraComment`, each reading the posted body with
  `json.loads(route.calls[0].request.content)["body"]`:
  - `test_add_comment` (one line): content is `[{"type": "paragraph", "content": [{"type": "text", "text": "Pipeline started"}]}]`.
  - `test_add_comment_blank_line_starts_a_paragraph`: `"PR opened: https://x/pr/1\n\nFirst line\nSecond line"` gives
    two paragraphs; the second is text "First line", hardBreak, text "Second line".
  - `test_add_comment_normalises_breaks_and_blank_runs`: `"\r\n  \nA\r\nB\r\n\r\n \t \n\nC\n\n"` gives paragraphs
    `[A, hardBreak, B]` and `[C]`, no `\r` in any text.
  - `test_add_comment_only_whitespace`: `" \n\n "` gives `[{"type": "paragraph", "content": []}]`.
  - `test_add_comment_reads_back_with_its_prefix`: `_extract_adf_text(body)` of the two-paragraph comment equals
    `"PR opened: https://x/pr/1\nFirst line\nSecond line"` and starts with `"PR opened: "`.
- [ ] **Step 2: Run them, see the new ones fail.** `.venv/bin/python -m pytest tests/integration/test_jira_adapter.py -k Comment -q`
- [ ] **Step 3: Implement `_adf_paragraphs` and use it in `add_comment`.**
- [ ] **Step 4: Run them, see them pass; run the whole suite** (`tests --ignore=tests/e2e`, under `timeout`): only the
  known environment failures.
- [ ] **Step 5: Add the docs section and commit.**
