"""release-macos.yml keeps the macOS runtime dylib out of public Releases
unless the repository variable allows it (#458, PR #519 review follow-up).

The dylib gate (``CDUMM_MACOS_RUNTIME``) and the "Attach .dmg to GitHub
Release" step have to agree on what a release is. The Release step runs on
any ``refs/tags/v*`` ref, including a manual "Run workflow" started from a
tag (the way to redo a stuck tag build), so the gate is keyed on the ref too.
These tests evaluate the workflow's own expressions with a small evaluator of
the GitHub Actions expression syntax they use, instead of matching their text.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github" / "workflows" / "release-macos.yml"
GUARD_STEP = ("Refuse a runtime dylib in a release .app unless "
              "CDUMM_MACOS_RUNTIME is 1")

_TOKEN = re.compile(r"""\s*(?:
    (?P<str>'(?:[^']|'')*')
  | (?P<op>&&|\|\||==|!=|!|\(|\)|,)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_\-]*(?:\.[A-Za-z_][A-Za-z0-9_\-]*)*)
)""", re.VERBOSE)


def _tokens(src: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    src = src.strip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise ValueError(f"can't read the expression at {src[pos:]!r}")
        pos = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


def _truthy(v) -> bool:
    return v not in (None, False, "", 0)


def _eq(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.lower() == b.lower()   # GitHub compares strings ignoring case
    if a is None or b is None:
        return (a or "") == (b or "")
    return a == b


def evaluate(src: str, ctx: dict):
    """Evaluate a GitHub Actions expression (the subset release-macos.yml
    uses: string literals, true/false/null, dotted context names,
    startsWith(), !, ==, !=, && and || with GitHub's precedence and
    value-returning && / ||)."""
    toks = _tokens(src)
    i = 0

    def peek():
        return toks[i] if i < len(toks) else (None, None)

    def take(val=None):
        nonlocal i
        t = toks[i]
        if val is not None and t[1] != val:
            raise ValueError(f"expected {val!r}, got {t[1]!r}")
        i += 1
        return t

    def primary():
        kind, val = peek()
        if val == "(":
            take("(")
            v = or_()
            take(")")
            return v
        if val == "!":
            take("!")
            return not _truthy(primary())
        if kind == "str":
            take()
            return val[1:-1].replace("''", "'")
        if kind == "ident":
            take()
            if val in ("true", "false"):
                return val == "true"
            if val == "null":
                return None
            if peek()[1] == "(":
                take("(")
                args = [or_()]
                while peek()[1] == ",":
                    take(",")
                    args.append(or_())
                take(")")
                if val.lower() != "startswith":
                    raise ValueError(f"function {val} isn't modelled")
                a, b = (str(x if x is not None else "") for x in args)
                return a.lower().startswith(b.lower())
            cur = ctx
            for part in val.split("."):
                cur = cur.get(part) if isinstance(cur, dict) else None
            return cur
        raise ValueError(f"unexpected token {val!r}")

    def cmp_():
        v = primary()
        while peek()[1] in ("==", "!="):
            op = take()[1]
            r = primary()
            v = _eq(v, r) if op == "==" else not _eq(v, r)
        return v

    def and_():
        v = cmp_()
        while peek()[1] == "&&":
            take("&&")
            r = cmp_()
            v = r if _truthy(v) else v
        return v

    def or_():
        v = and_()
        while peek()[1] == "||":
            take("||")
            r = and_()
            v = v if _truthy(v) else r
        return v

    v = or_()
    if i != len(toks):
        raise ValueError(f"trailing tokens {toks[i:]}")
    return v


def _ctx(event: str, ref: str, *, macos_runtime=None, var: str | None = None):
    inputs = {} if event != "workflow_dispatch" else {
        "macos_runtime": True if macos_runtime is None else macos_runtime}
    return {"github": {"event_name": event, "ref": ref},
            "inputs": inputs,
            "vars": {} if var is None else {"CDUMM_MACOS_RUNTIME": var}}


def _workflow() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _gate_expr() -> str:
    m = re.search(r"CDUMM_MACOS_RUNTIME: \$\{\{ (.+) \}\}\n", _workflow())
    assert m, "the build step sets CDUMM_MACOS_RUNTIME from an expression"
    return m.group(1)


def _step_if(name: str) -> str:
    m = re.search(r"- name: " + re.escape(name) + r"\n\s+if: (.+)\n",
                  _workflow())
    assert m, f"step {name!r} has an if:"
    return m.group(1)


SCENARIOS = [
    # (event, ref, macos_runtime input, repo variable, expected gate)
    ("push", "refs/tags/v3.18.0", None, None, "0"),
    ("push", "refs/tags/v3.18.0", None, "0", "0"),
    ("push", "refs/tags/v3.18.0", None, "1", "1"),
    ("workflow_dispatch", "refs/heads/master", True, None, "1"),
    ("workflow_dispatch", "refs/heads/master", False, None, "0"),
    ("workflow_dispatch", "refs/heads/feat/x", True, "1", "1"),
    # A manual run started from a tag: the Release step attaches its .dmg,
    # so it is built like a tag push whatever the input says.
    ("workflow_dispatch", "refs/tags/v3.18.0", True, None, "0"),
    ("workflow_dispatch", "refs/tags/v3.18.0", False, None, "0"),
    ("workflow_dispatch", "refs/tags/v3.18.0", True, "1", "1"),
]


@pytest.mark.parametrize("event,ref,inp,var,want", SCENARIOS)
def test_dylib_gate_per_event_and_ref(event, ref, inp, var, want):
    got = evaluate(_gate_expr(), _ctx(event, ref, macos_runtime=inp, var=var))
    assert got == want


@pytest.mark.parametrize("event,ref,inp,var,want", SCENARIOS)
def test_a_release_never_gets_the_dylib_without_the_variable(
        event, ref, inp, var, want):
    ctx = _ctx(event, ref, macos_runtime=inp, var=var)
    releases = _truthy(evaluate(_step_if("Attach .dmg to GitHub Release"), ctx))
    gate = evaluate(_gate_expr(), ctx)
    if releases and var != "1":
        assert gate == "0"
    # The last check before the Release step runs on every release without
    # the variable.
    guard = _truthy(evaluate(
        _step_if(GUARD_STEP), ctx))
    assert guard is (releases and var != "1")


def test_guard_step_runs_before_the_release_step_and_checks_the_app():
    wf = _workflow()
    guard = wf.index(f"- name: {GUARD_STEP}")
    attach = wf.index("- name: Attach .dmg to GitHub Release")
    assert guard < attach
    assert "find dist/CDUMM.app -name 'libCdummRuntime.dylib'" in wf[guard:attach]
    assert "exit 1" in wf[guard:attach]


def test_evaluator_matches_github_semantics_on_known_cases():
    ctx = {"a": "x", "b": "", "github": {"ref": "refs/tags/v1"}}
    assert evaluate("a && 'y' || 'z'", ctx) == "y"
    assert evaluate("b && 'y' || 'z'", ctx) == "z"
    assert evaluate("!b", ctx) is True
    assert evaluate("startsWith(github.ref, 'REFS/TAGS/')", ctx) is True
    assert evaluate("missing.thing == 'q'", ctx) is False
    assert evaluate("missing.thing != '1'", ctx) is True
    # && binds tighter than ||.
    assert evaluate("'' || 'p' && 'q'", ctx) == "q"
