# 17. Tests instead of pointers

Journal 16 left 28 one-line pointers, `# D157: ...`, where a change could cause a regression. A pointer only helps if someone reads it, at the right moment, and believes it. A test checks every time CI runs, and reading it costs nothing. So 26 pointers became tests (D164).

## The idea: break it on purpose

How do you know whether a test already guards a choice? Make the mistake the pointer warns about, run the module's tests, and see whether anything fails. That's *mutation testing*, done by hand. Each mutation is a small, deliberate edit:

| Pointer said | Mutation | Result |
| --- | --- | --- |
| `BaseException`, so Ctrl-C is tidied too | `except Exception` | a test failed: covered |
| not `stop_reason`: a cut-off reply can hold a tool request | `if completed.stop_reason != "tool_use"` | nothing failed |
| `str()` first, so a float's error isn't carried into the Decimal | `Decimal(data[...])` | nothing failed |

13 mutations were caught already, so those pointers just went. 12 got through, so each got a test first, and then the mutation was run again to see it fail. A test that passes with the bug in place proves nothing.

The process turned up two surprises.

- **The HS256 pointer guarded the wrong line.** It sat on `SIGNATURE_ALGORITHMS`, but the forgery test passed even with `HS256` added to that list. Wren takes the algorithm from OpenAI's published key, never from the token, and that is what stops the forgery. The list guards something else: a published key that uses a shared secret. The new test signs a token with a symmetric key and expects it refused. D153 now says what each part does.
- **One pointer guarded nothing a test can see.** Replacing `focus(scroll_visible=False)` with plain `focus()` didn't break the scrolling test, because `to_the_end()` re-anchors after layout either way. The pointer went, without a test, and D161 says why.

## Python worth knowing

**Faking a library function with `monkeypatch`.** The `git status` test never runs git. It replaces `subprocess.run` inside the footer module, then checks what Wren would have run:

```python
def fake_run(args, **kwargs):
    seen.update(args=args, env=kwargs["env"])
    return subprocess.CompletedProcess(args, 0, "# branch.head main\n", "")

monkeypatch.setattr(footer.subprocess, "run", fake_run)
git_state(tmp_path)
assert seen["args"][:3] == ["git", "-c", "core.fsmonitor=false"]
```

**Changing one event in a stream.** The cut-off test wraps the fake provider and rewrites only its last event. `dataclasses.replace` makes a copy with one field changed:

```python
class CutOff(FakeProvider):
    def stream(self, *args, **kwargs):
        for event in super().stream(*args, **kwargs):
            yield replace(event, stop_reason="max_tokens") if isinstance(event, Completed) else event
```

**A time limit turns "slow" into "failed".** Killing only the shell, not its process group, didn't fail the old stop test. It just took 30 seconds, because `sleep` held the pipe open. `assert time.monotonic() - started < 10` makes that a failure.

**Constants that tests can reach.** The coloured prompt was chosen at import time, from whether stdout is a terminal, and under pytest it never is. Naming it, `COLOR_PROMPT`, lets a test check that readline's `\001`...`\002` markers wrap each escape code.

## Things to try

1. Pick any change from D150 to D162, make it, and run that module's tests. Did one fail?
2. Delete the `max_retries=0` in `providers/openai_plan.py`, then run `pytest tests/test_openai_plan.py -k retries`.

## Known limits

- Two pointers remain. The refresh lock's one would need a test that hangs rather than fails. CI's job names are configuration, and branch protection lives on GitHub.
- The mutations were chosen by hand, one per pointer. A tool like `mutmut` would try thousands, which is thorough but slow, and noisy for a codebase this size.
- The sandbox tests run only on macOS, so the temporary-folder test is checked on CI's macOS jobs alone.
