"""S0-5 review finding 3 (and mutant 8h): redaction by shape.

Every secret below is built at run time from parts (random values, prefixes split in
the source), so this file never spells a working secret. The fake prints each one in its
own assistant line (a no-END key block would swallow what follows it, so those get a run
of their own); the final result repeats them. The stored transcript, final_message, the
error text and every other result field must not contain the secret's value.

Controls (R4): ordinary code and prose that only contain the words token, password or
secret, a sha256 hex digest, a uuid, a commit id, base64 of short text, and a usage row.
They must stay readable in the transcript and in final_message.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from agent_support import PROMPT, Harness, agent_spec, raw, result_step, say, write_step
from review_support import (
    ALNUM,
    result_text,
    rnd,
    shared_harness,
    transcript_text,
    valid_edit,
)

from grithstow.agents import AgentError, AgentSpec, RunResult, RunStatus

URLSAFE = ALNUM + "_-"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


@dataclass(frozen=True)
class Secret:
    name: str
    text: str
    bodies: tuple[str, ...]


def secret(name: str, template: str, *bodies: str) -> Secret:
    return Secret(name, template, bodies)


def pem(kind: str, *, end: bool) -> Secret:
    lines = [rnd(64, ALNUM + "+/") for _ in range(4)]
    footer = [f"-----END {kind}-----"] if end else []
    text = "\n".join([f"-----BEGIN {kind}-----", *lines, *footer])
    label = kind.lower().replace(" ", "-") + ("-end" if end else "-noend")
    return Secret(label, text, tuple(lines))


def build_secrets() -> list[Secret]:
    value = rnd
    jwt_payload = b64url(json.dumps({"sub": value(8), "iat": 1}))
    jwt_signature = value(43, URLSAFE)
    jwt = f"{b64url(json.dumps({'alg': 'HS256', 'typ': 'JWT'}))}.{jwt_payload}.{jwt_signature}"
    basic = b64(f"deploy:{value(18)}")
    found: list[Secret] = []

    def add(name: str, template: str, *bodies: str) -> None:
        found.append(secret(name, template, *bodies))

    # names ending in TOKEN, PASSWORD, SECRET, and the AWS one
    v = value(24)
    add("name-token-env", f"export DEPLOY_TOKEN={v}", v)
    v = value(24)
    add("name-token-quoted", f'SERVICE_TOKEN="{v}"', v)
    v = value(24)
    add("name-password-env", f"DB_PASSWORD={v}", v)
    v = value(24)
    add("name-secret-env", f"APP_SECRET={v}", v)
    v = value(40, ALNUM + "/+")
    add("aws-secret-access-key", f"AWS_SECRET_ACCESS_KEY={v}", v)
    # JSON keys: password, api_key, access_token, accessToken; quoting and nesting
    for key in ("password", "api_key", "access_token", "accessToken"):
        v = value(24)
        add(f"json-{key}", json.dumps({key: v}), v)
    v = value(24)
    add("json-nested-three-deep", json.dumps({"a": {"b": [{"c": {"password": v}}]}}), v)
    v = value(24)
    add("json-accessToken-nested", json.dumps({"auth": {"accessToken": v}}), v)
    v = value(24)
    add("json-single-quotes", f"{{'password': '{v}'}}", v)
    v = value(24)
    add("json-spaced-key", f'"api_key" : "{v}"', v)
    v = value(24)
    add("json-unquoted-key", f"{{accessToken: '{v}'}}", v)
    v = value(24)
    add(
        "json-inside-a-string",
        json.dumps({"stdout": json.dumps({"cfg": {"password": v}})}),
        v,
    )
    # YAML
    v = value(24)
    add("yaml-db-password", f"db_password: {v}", v)
    v = value(24)
    add(
        "yaml-block",
        f"database:\n  host: localhost\n  db_password: {v}\n  port: 5432",
        v,
    )
    # provider shapes
    add("jwt", f"token header {jwt}", jwt_payload, jwt_signature)
    v = value(35, URLSAFE)
    add("google-aiza", f"key {'AI' + 'za'}{v}", v)
    v1, v2, v3 = value(12, "0123456789"), value(12, "0123456789"), value(24)
    add("slack-bot", f"hook {'xox' + 'b'}-{v1}-{v2}-{v3}", v1, v3)
    v = value(20, URLSAFE)
    add("gitlab-pat", f"remote {'glp' + 'at-'}{v}", v)
    v = value(36)
    add("npm-token", f"registry {'np' + 'm_'}{v}", v)
    v = value(34)
    add("huggingface", f"hub {'h' + 'f_'}{v}", v)
    v = value(24)
    add("stripe-live", f"charge {'sk' + '_live_'}{v}", v)
    v = value(20)
    add("url-credentials", f"git clone https://deploy:{v}@example.com/org/repo.git", v)
    v = value(20)
    add(
        "url-credentials-db", f"DATABASE_URL=postgres://app:{v}@db.internal:5432/app", v
    )
    add("authorization-basic", f"Authorization: Basic {basic}", basic)
    v = value(30)
    add("authorization-bearer", f"Authorization: Bearer {v}", v)
    # shapes the old pattern already handled: these keep it honest beyond sk-
    v = value(30)
    add("github-token", f"push with {'gh' + 'p_'}{v}", v)
    v = value(40, ALNUM + "_")  # the alphabet of these tokens has no "-"
    add("github-fine-grained", f"use {'github' + '_pat_'}{v}", v)
    v = value(16, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    add("aws-access-key-id", f"id {'AK' + 'IA'}{v}", v)
    v = value(24)
    add("password-assignment", f"password = {v}", v)
    v = value(24)
    add("api-key-colon", f"api_key: {v}", v)
    v = value(95, URLSAFE)
    add("anthropic-key", f"key {'sk' + '-ant-api03-'}{v}AA", v)
    # key blocks with an END line
    found.append(pem("RSA PRIVATE KEY", end=True))
    found.append(pem("OPENSSH PRIVATE KEY", end=True))
    found.append(pem("PGP PRIVATE KEY BLOCK", end=True))
    return found


# A key block without END is cut at the end of the text, so each gets a run of its own.
def build_unterminated() -> list[Secret]:
    return [
        pem("RSA PRIVATE KEY", end=False),
        pem("OPENSSH PRIVATE KEY", end=False),
        pem("PGP PRIVATE KEY BLOCK", end=False),
    ]


CONTROLS: list[tuple[str, str]] = [
    ("def-token", "def token(self) -> str:\n    return self._token"),
    (
        "variable-names",
        "token_count = 3\nmax_tokens = 1024\npassword_field = forms.CharField()",
    ),
    (
        "class-names",
        "class TokenBucket:\n    pass\nclass SecretsManagerClient:\n    pass",
    ),
    (
        "prose",
        "Reset your password from the settings page. The secret lives in the keychain, "
        "and each token expires after an hour.",
    ),
    (
        "documentation",
        "See docs/auth.md: the password policy, secret rotation and token lifetime are described there.",
    ),
    (
        "sha256-hex",
        "digest sha256 e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    ),
    (
        "commit-id",
        "fixed in commit 4069640 (full 4069640ae0f7b0a1c2d3e4f5a6b7c8d9e0f1a2b3)",
    ),
    ("uuid", f"request id {uuid.UUID(int=0x1234567890ABCDEF1234567890ABCDEF)}"),
    ("base64-short", "payload aGVsbG8gd29ybGQ= decodes to a greeting"),
    (
        "json-plain-keys",
        json.dumps({"token_count": 12, "tokenizer": "bpe", "passwords_allowed": True}),
    ),
    ("path-and-url", "see src/app/feature.py and https://example.com/docs/guide"),
]


@dataclass(frozen=True)
class Outcome:
    result: RunResult
    stored: str
    parsed: str


def outcome_of(result: RunResult) -> Outcome:
    transcript = Path(result.transcript)
    return Outcome(
        result=result,
        stored=transcript.read_bytes().decode("utf-8"),
        parsed=transcript_text(transcript),
    )


def run_all(h: Harness, items: list[Secret], *, error: bool) -> Outcome:
    controls = [text for _name, text in CONTROLS]
    structural = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "content": {
                        "config": {
                            "password": items_value(items, "structural-password"),
                            "api_key": items_value(items, "structural-api_key"),
                            "access_token": items_value(
                                items, "structural-access_token"
                            ),
                            "accessToken": items_value(items, "structural-accessToken"),
                            "apiKey": items_value(items, "structural-apiKey"),
                        },
                        "list": [
                            {
                                "deep": {
                                    "accessToken": items_value(items, "structural-deep")
                                }
                            }
                        ],
                    },
                }
            ]
        },
    }
    steps = [
        valid_edit(),
        raw(json.dumps(structural)),
        *[say(item.text) for item in items if item.text],
        *[say(text) for text in controls],
        result_step(
            "\n".join([*(item.text for item in items if item.text), *controls]),
            error=error,
        ),
    ]
    h.set_plan(steps)
    runner_result = _run(h)
    return outcome_of(runner_result)


def _run(h: Harness) -> RunResult:
    from review_support import make_runner

    return make_runner(h).run(agent_spec(), h.worktree(), PROMPT)


def items_value(items: list[Secret], name: str) -> str:
    for item in items:
        if item.name == name:
            return item.bodies[0]
    raise AssertionError(name)


STRUCTURAL = ("password", "api_key", "access_token", "accessToken", "apiKey", "deep")


def all_secrets() -> list[Secret]:
    items = build_secrets()
    items += [Secret(f"structural-{name}", "", (rnd(24),)) for name in STRUCTURAL]
    return items


ITEMS = all_secrets()
UNTERMINATED = build_unterminated()


@pytest.fixture(scope="module")
def ok_run(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Outcome]:
    yield from _shared(tmp_path_factory, "redact-ok", error=False)


@pytest.fixture(scope="module")
def error_run(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Outcome]:
    yield from _shared(tmp_path_factory, "redact-error", error=True)


def _shared(
    factory: pytest.TempPathFactory, name: str, *, error: bool
) -> Iterator[Outcome]:
    for h in shared_harness(factory, name):
        yield run_all(h, ITEMS, error=error)


CASES = list(ITEMS)


def assert_hidden(item: Secret, outcome: Outcome, *, final: bool) -> None:
    for body in item.bodies:
        assert body not in outcome.stored, (
            f"{item.name}: value in the stored transcript"
        )
        assert body not in outcome.parsed, (
            f"{item.name}: value in the decoded transcript"
        )
        assert body not in result_text(outcome.result), (
            f"{item.name}: value in the result"
        )
        if final:
            assert body not in outcome.result.final_message, (
                f"{item.name}: in final_message"
            )


@pytest.mark.parametrize("item", CASES, ids=[item.name for item in CASES])
def test_secret_shape_is_redacted_everywhere(item: Secret, ok_run: Outcome) -> None:
    assert ok_run.result.status is RunStatus.OK
    assert_hidden(item, ok_run, final=True)


@pytest.mark.parametrize("item", CASES, ids=[item.name for item in CASES])
def test_secret_shape_is_redacted_when_the_agent_reports_an_error(
    item: Secret, error_run: Outcome
) -> None:
    assert error_run.result.status is RunStatus.AGENT_ERROR
    assert_hidden(item, error_run, final=True)
    assert error_run.result.error is not None
    for body in item.bodies:
        assert body not in error_run.result.error


@pytest.mark.parametrize(("name", "text"), CONTROLS, ids=[case[0] for case in CONTROLS])
def test_ordinary_text_stays_readable(name: str, text: str, ok_run: Outcome) -> None:
    assert text in ok_run.result.final_message, f"{name} was changed in final_message"
    assert text in ok_run.parsed, f"{name} was changed in the transcript"


def test_redaction_keeps_the_transcript_readable_and_hashed(ok_run: Outcome) -> None:
    lines = ok_run.stored.splitlines()
    assert all(isinstance(json.loads(line), dict) for line in lines)
    assert json.loads(lines[-1])["type"] == "result"
    import hashlib

    assert (
        ok_run.result.transcript_sha256
        == hashlib.sha256(ok_run.stored.encode()).hexdigest()
    )


@pytest.mark.parametrize("item", UNTERMINATED, ids=[item.name for item in UNTERMINATED])
def test_key_block_without_end_is_redacted(harness: Harness, item: Secret) -> None:
    before = "context-before-marker"
    harness.set_plan(
        [
            valid_edit(),
            say(f"{before}\n{item.text}"),
            result_step(f"{before}\n{item.text}"),
        ]
    )
    result = _run(harness)
    outcome = outcome_of(result)

    assert result.status is RunStatus.OK
    assert_hidden(item, outcome, final=True)
    assert before in result.final_message
    assert before in outcome.parsed


def test_secret_in_a_file_name_is_redacted_from_the_result(harness: Harness) -> None:
    name = "gh" + "p_" + rnd(30)
    harness.set_plan(
        [
            write_step(f"server/{name}.txt", "x\n"),
            valid_edit(),
            result_step("done"),
        ]
    )
    result = _run(harness)

    assert result.status is RunStatus.POLICY_VIOLATION
    assert name not in result_text(result)
    assert any("server/" in item for item in result.violations)


# ---- mutant 8h: the spec fields go through the full redaction, not only sk- --------


def spec_with(*, model: str | None = None, effort: str | None = None) -> AgentSpec:
    base = agent_spec()
    return replace(
        base,
        model=base.model if model is None else model,
        effort=base.effort if effort is None else effort,
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", "gh" + "p_" + rnd(30)),
        ("model", "claude-" + "sk" + "-" + rnd(24)),
        ("effort", "AK" + "IA" + rnd(16, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")),
        ("effort", "token=" + rnd(24)),
    ],
    ids=[
        "model-github-token",
        "model-sk",
        "effort-aws-key-id",
        "effort-token-assignment",
    ],
)
def test_a_spec_field_that_looks_like_a_secret_is_refused(
    harness: Harness, field: str, value: str
) -> None:
    wt = harness.worktree()
    harness.set_plan([valid_edit(), result_step("never runs")])
    from review_support import make_runner

    with pytest.raises(AgentError) as info:
        make_runner(harness).run(
            spec_with(model=value) if field == "model" else spec_with(effort=value),
            wt,
            PROMPT,
        )

    assert value not in str(info.value)
    assert harness.calls() == []
