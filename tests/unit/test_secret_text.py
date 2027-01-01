"""The mask of what the repo Settings page and the log are sent (config/secret_text.py). Every token here is fake and
joined from pieces, so that no secret scanner reads one in this file."""
import time
from pathlib import Path

import pytest

from config.secret_text import HIDDEN, Mask, option_secret, secret_key

FAKE = "FAKEfake0123456789FAKEfake0123456789"
TOKENS = {
    "github": "gh" + "p_" + FAKE, "github app": "gh" + "s_" + FAKE, "github fine-grained": "github" + "_pat_" + FAKE,
    "gitlab": "gl" + "pat-" + FAKE[:20], "gitlab runner": "gl" + "rt-" + FAKE[:20],
    "slack": "xo" + "xb-" + "0123456789-" + FAKE, "slack app": "xa" + "pp-1-" + FAKE,
    "slack hook": "hooks.slack.com" + "/services/T000/B000/" + FAKE[:24],
    "telegram": "123456789" + ":" + "AA" + FAKE[:33],
    "atlassian": "AT" + "ATT3x" + FAKE, "aws": "AK" + "IA" + "FAKE0123456789AB",
    "anthropic": "sk-" + "ant-api03-" + FAKE, "openai": "sk-" + "proj-" + FAKE, "openai old": "sk-" + FAKE,
    "jwt": "ey" + "JhbGciOi." + "ey" + "JzdWIiOi." + FAKE,
}


@pytest.mark.parametrize("token", TOKENS.values(), ids=TOKENS)
@pytest.mark.parametrize("around", ["{}", "# was {}", "('{}')", "x: [a, {}]", "https://h.invalid/x?y={}&z=1", "-H{}!"])
def test_a_token_is_hidden_wherever_it_stands(token, around):
    if around.startswith("-H"):
        around = around.replace("-H", "-H ")
    assert Mask().text(around.format(token)) == around.format(HIDDEN)


def test_a_private_key_is_hidden_line_by_line():
    begin, end = "-----BEGIN " + "RSA PRIVATE KEY-----", "-----END " + "RSA PRIVATE KEY-----"
    assert Mask().text(f"key: |\n  {begin}\n  MIIfake\n\n  fake==\n  {end}\nnext: 1\n") == \
        f"key: |\n  {HIDDEN}\n  {HIDDEN}\n\n  {HIDDEN}\n  {HIDDEN}\nnext: 1\n"
    assert Mask().text(f"{begin}\nMIIfake\n") == f"{HIDDEN}\n{HIDDEN}\n"          # cut short: hidden to the end
    public = "-----BEGIN PUBLIC KEY-----\nMIIfake\n-----END PUBLIC KEY-----\n"
    assert Mask().text(public) == public


@pytest.mark.parametrize("text,shown", [
    ("# export GITHUB_TOKEN=abcdef", f"# export GITHUB_TOKEN={HIDDEN}"),
    ("https://h.invalid/api?private_token=abcdef&page=2", f"https://h.invalid/api?private_token={HIDDEN}&page=2"),
    ("PRIVATE-TOKEN: abcdef", f"PRIVATE-TOKEN: {HIDDEN}"),
    ("Authorization: Bearer abcdef", f"Authorization: Bearer {HIDDEN}"),
    ("curl -H 'Authorization: Basic abcdef' https://h.invalid", f"curl -H 'Authorization: Basic {HIDDEN}' https://h.invalid"),
    ('{"token": "abc def", "a": 1}', f'{{"token": "{HIDDEN}", "a": 1}}'),
    ("--password=abcdef next", f"--password={HIDDEN} next"),
    ("old password: hunter2 (rotated)", f"old password: {HIDDEN} (rotated)"),
])
def test_a_secrets_name_with_its_value_hides_the_value(text, shown):
    assert Mask().text(text) == shown
    assert Mask().text(shown) == shown


@pytest.mark.parametrize("text", [
    "9bd8a3f0c1d2e3f405162738495a6b7c8d9e0f12",                                       # a commit SHA
    "sha256:" + "9bd8a3f0c1d2e3f4" * 4, "20261218:9bd8a3f0c1d2e3f405162738495a6b7c8d9e0f12",
    "123e4567-e89b-12d3-a456-426614174000", "1234567:123e4567-e89b-12d3-a456-426614174000",   # a UUID
    "tools/threads/runs/PR_{pr}/replies_{head9}.json", "/Users/dev/Projects/App2/app/src/main/java/com/example",
    "token: ${GITHUB_TOKEN}", "GITHUB_TOKEN=${GITHUB_TOKEN}", 'GITHUB_TOKEN="$GITHUB_TOKEN"', "token=$(cat x)",
    "PRIVATE-TOKEN: <your token>", "token: {token}", "max_total_tokens: 200000", "max-tokens=4096",
    "the token: it is read from the environment", "ghp_…", "glpat-xxx", "project_key: ABC", "eyJ", "sk-learn",
    "password: null", "token=***", "https://h.invalid/a?project_key=ABC&page=2", "risk-assessment-of-the-new-module",
    "./gradlew :design-tokens:test", "./gradlew :design-tokens:testDebug", "./gradlew :secrets:check", "npm run secrets:scan",
    "yarn tokens:build", "ghcr.io/org/design-tokens:1.2.3",
])
def test_what_is_no_secret_stays(text):
    assert Mask().text(text) == text


def test_a_literal_is_compared_whole_at_any_length_and_replaced_inside_from_8_characters():
    mask = Mask(["abc", "longenough"])
    assert mask.scalar("abc") == HIDDEN and mask.scalar("abcd") == "abcd" and mask.scalar("the abc") == "the abc"
    assert mask.scalar("x-longenough-y") == f"x-{HIDDEN}-y"
    assert Mask(["1234"]).scalar(1234) == HIDDEN and Mask(["1"]).scalar(True) is True


def test_a_literal_is_hidden_as_a_message_quotes_it():
    mask = Mask(["ab\\cd'ef\"gh"])
    assert "cd" not in mask.text(f"x: {'ab' + chr(92) + 'cd' + chr(39) + 'ef' + chr(34) + 'gh'!r} is wrong")


@pytest.mark.parametrize("name,secret", [
    ("tokens", True), ("authorization", True), ("PRIVATE-TOKEN", True), ("api_keys", True), ("passwords", True),
    ("max_total_tokens", False), ("max_tokens", False), ("project_key", False), ("path", False), ("keys", False),
])
def test_which_names_are_a_secrets(name, secret):
    assert secret_key(name) is secret


@pytest.mark.parametrize("text", [
    "# token: the forge's own\n", "| `token` | the token: read from `.env` |\n", "Set the password: see the wiki.\n",
    "export GITHUB_TOKEN=<your token>\n", "token: ${GITHUB_TOKEN}\n", "`GITHUB_TOKEN=$TOKEN`\n", "glpat-…\n",
    "https://oauth2:$GITLAB_TOKEN@gitlab.example.com/x.git\n", "https://user:<token>@gitlab.example.com/x.git\n",
    "https://user:***@gitlab.example.com/x.git\n", 'token = os.environ["GITHUB_TOKEN"]\n', "token = read_token()\n",
    "Check that no token: a leaked one is rotated.\n", "secret: true\n",
])
def test_a_document_that_only_mentions_a_secret_holds_none(text):
    assert not Mask().in_document(text)


@pytest.mark.parametrize("text", [
    f"clone with {TOKENS['github']}\n", "export GITHUB_TOKEN=abcdef\n", "password: hunter2hunter2\n",
    "https://bot:s3cretPw9@gitlab.example.com/x.git\n",
])
def test_a_document_with_a_secret_holds_one(text):
    assert Mask().in_document(text)


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("path", sorted(
    str(p.relative_to(ROOT)) for folder in ("config", "docs", "plugins", "config-live.example")
    for p in (ROOT / folder).rglob("*.md") if "superpowers" not in p.parts))   # its plans quote tests with fake tokens
def test_the_shipped_documents_hold_no_secret(path):
    assert not Mask().in_document((ROOT / path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("piece", ["a", "a.", "token", "token=", "token: ", "=", ": ", "\\", "\\\"", " ", "eyJ",
                                   "eyJaaaaa.", "123456789:", "gh" + "p_", "-----BEGIN PRIVATE KEY-----", "://", "a://b:", "token=<a",
                                   "sk-", "max_", "token=\"", "bearer ", "0", "abcdefg", "AKIA", "glpat-", "token=$(", "token=a(",
                                   "token:a;", "token: `", "api key", "API ", "private key: ", "**api key:** ", "**token:** ", "--token ", "--token", "`", "*", "\\\n"])
def test_the_mask_is_linear(piece):
    text = piece * (400_000 // len(piece))
    began = time.perf_counter()
    mask = Mask(["abcdefgh" * 4, "abcdefgabcdefgX"])
    mask.text(text)
    mask.in_document(text)
    assert time.perf_counter() - began < 3


# --- the wave's review: what is hidden and what stays, in one table ---

V = "Zq7k" + "Lm2Xw9"
A_COMMAND, A_DOCUMENT = "a command", "a document"

@pytest.mark.parametrize("text,hidden_in", [
    # Markdown around a name or its value
    (f"Password: `{V}`", (A_COMMAND, A_DOCUMENT)), (f"**Token:** {V}", (A_COMMAND, A_DOCUMENT)),
    (f"**Token**: `{V}`", (A_COMMAND, A_DOCUMENT)), (f"- `token`: `{V}`", (A_COMMAND, A_DOCUMENT)),
    (f"token = `{V}`", (A_COMMAND, A_DOCUMENT)), (f"**`token`:** {V}", (A_COMMAND, A_DOCUMENT)),
    (f"*password*: {V}", (A_COMMAND, A_DOCUMENT)), (f"Password:`{V}`", (A_COMMAND, A_DOCUMENT)),
    # a label of several words
    *((text.format(V), (A_COMMAND, A_DOCUMENT)) for text in (
        "**GitHub token:** {}", "- **Jenkins password:** `{}`", "**Access token:** {}", "***Bot token:*** {}",
        "*Bot token:* {}", "**API key:** {}", "`API key`: {}", "API key: {}", "Private key: {}", "- **SSH key**: `{}`",
        "GitHub token: {}", "**GitHub token**: {}", "secret key = {}", "access\tkey: {}")),
    # prose with such a label, and the same words as no name
    ("**API key:** see the wiki", ()), ("The API key: it is read from `.env`", ()), ("**Private key:** ${SSH_KEY}", ()),
    ("**GitHub token:** <your token>", ()), ("Set the **GitHub token:** then restart", ()),
    ("the public key: RSA4096abc", ()), ("API keys rotate: every 30 days", ()), ("api key-value: store2024", ()),
    ("**Note:** token rotation is in build2024x", ()), ("token=*** build2024x", ()), ("press a key: F12345678", ()),
    # an Authorization header's scheme
    (f"Authorization: ApiKey {V}", (A_COMMAND, A_DOCUMENT)), (f"Authorization: OAuth {V}", (A_COMMAND, A_DOCUMENT)),
    (f"Authorization: Key {V}", (A_COMMAND, A_DOCUMENT)), (f"Authorization: `Bearer {V}`", (A_COMMAND, A_DOCUMENT)),
    # a colon with no blank after it
    (f"PRIVATE-TOKEN:{V}", (A_COMMAND, A_DOCUMENT)), (f'{{"token":"{V}"}}', (A_COMMAND, A_DOCUMENT)),
    ('{"token":"abc"}', (A_COMMAND,)),
    # an option and its value
    (f"x.py --token {V} --repo r", (A_COMMAND, A_DOCUMENT)), ("x.py --token abc --repo r", (A_COMMAND,)),
    (f"x.py --api-key '{V}'", (A_COMMAND, A_DOCUMENT)), (f'x.py --password "{V}"', (A_COMMAND, A_DOCUMENT)),
    (f"x.py --token \\\n  {V}", (A_COMMAND, A_DOCUMENT)), (f'["x.py", "--token", "{V}"]', (A_COMMAND, A_DOCUMENT)),
    ("x.py --token YWJjZGVmZ2gx==", (A_COMMAND, A_DOCUMENT)),
    # commands, tasks and images that only hold a secret's name
    ("./gradlew :design-tokens:test", ()), ("./gradlew :design-tokens:testDebug", ()), ("./gradlew :secrets:check", ()),
    ("npm run secrets:scan", ()), ("yarn tokens:build", ()), ("ghcr.io/org/design-tokens:1.2.3", ()),
    # ordinary options, and a secret one without a literal
    ("x.py --tokens-file path1234", ()), ("x.py --token-limit 5", ()), ("x.py --max-tokens 4096", ()),
    ("x.py --token --repo r", ()), ("x.py --token ${GITHUB_TOKEN}", ()), ('x.py --token "$GITHUB_TOKEN"', ()),
    ("x.py --token $(cat f)", ()), ("x.py --token `cat f`", ()), ("x.py --token $1", ()), ("x.py --token", ()),
    ("docker build --secret id=npm1,src=.npmrc .", ()), ("x.py --token <your token>", ()),
    ("the `--token` option, `token:` and `secret:` keys", ()),
    # a shell's command, a variable of a pipeline, a placeholder
    ("TOKEN=`cat f1234567`", ()), ("GITHUB_TOKEN=${{ secrets.GITHUB_TOKEN }}", ()), ("TOKEN=$1", ()),
    ("GITHUB_TOKEN=changeme", ()),
    # code: a document may quote it
    ("val token = prefs.token", (A_COMMAND,)), ("secret = BuildConfig.SECRET", (A_COMMAND,)),
    ('token = "prefs.token"', (A_COMMAND, A_DOCUMENT)),
    # a count of tokens
    ("context_tokens: 200000", ()), ("cache_read_tokens=10", ()), ("tokens: 1200,", ()), ("tokens: 12345678", ()),
    (f"tokens: {V}", (A_COMMAND, A_DOCUMENT)), ("token: 12345678", (A_COMMAND, A_DOCUMENT)),
])
def test_what_is_hidden_and_what_stays(text, hidden_in):
    shown = Mask().text(text)
    assert (shown != text) is (A_COMMAND in hidden_in), shown
    assert Mask().in_document(text + "\n") is (A_DOCUMENT in hidden_in)
    assert V not in shown and Mask().text(shown) == shown and shown.count("\n") == text.count("\n")


def test_a_long_value_is_hidden_to_its_end():
    for text in ("token={}", 'token: "{}"', "--token {}", "token: {}"):
        for value in ("a" * 5000 + "1", "1" + "a" * 5000):
            assert Mask().text(text.format(value) + " next") == text.format(HIDDEN) + " next"


@pytest.mark.parametrize("option,value,secret", [
    ("--token", "abc", True), ("--api-key", "abc", True), ("--token", "YWJj==", True), ("--token", "", False),
    ("--token", "--repo", False), ("--token", "a=b", False), ("--token", "${X}", False), ("--token", "$X", False),
    ("--tokens-file", "path", False), ("--token-limit", "5", False), ("token", "abc", False), ("--tokens", "9", False),
])
def test_the_item_after_a_secret_option(option, value, secret):
    assert option_secret(option, value) is secret
