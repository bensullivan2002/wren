"""Agent evals: does Wren, driven by a real model, behave the way its prompt says?

The tests in tests/ use a scripted FakeProvider, so they prove the harness
works. They can't say whether a real model follows the harness's rules: read
before editing, stop when the user declines, put notes only in MEMORY.md,
report test results as they were. These evals can. Each case is a small
scratch project and a request; the model runs a whole turn with Wren's real
tools, and plain Python checks grade what it left behind. Real models vary
from run to run, so every case can be repeated (`--trials`) and reports a
pass rate. See docs/journal/19-evals.md.
"""
