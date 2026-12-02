# Voice commands: which model extracts the changes (come back to this)

**Decision for Thursday:** keep the LLM. Voice commands (gibson/voice.py) use Qwen3.6-35B-A3B served by MTPLX on
:8888 (select it in the MTPLX app). The alternatives below are faster but not yet accurate enough.

## Results so far (2026-12-01)

Same 34 test commands (25 single changes, 2 clock-name variants, 7 that should change nothing or need two changes),
scored on the resulting values through `voice.plan_change`:

| Approach | Correct | Time per command | Notes |
|---|---|---|---|
| Qwen3.6-35B-A3B LLM, JSON schema (current) | 33/34 | ~520 ms | handles several changes in one command |
| Turion Extract alpha, no fine-tuning | 31/34 | ~145 ms | one change per command only |
| Kev-4b decision model, no fine-tuning | 18/34 | ~115 ms | 4 choice questions: who, which value, operation, amount |
| Kev-4b, characters/pools/clocks in the state | 15/34 | ~120 ms | |

Earlier LLM benchmark (25 cases): Qwen3.8-27B 24/25 at 0.81 s; 35B-A3B 25/25 at ~0.4 s; 9B 23/25; 4B 19/25.

Kev-4b failure pattern: the "none" option wins too often, "give" isn't read as "add", Intel/Gear missed, "a destiny"
gave amount 0. Its confidence on the misses is low (~0.3), so it looks like missing vocabulary that fine-tuning would fix.
Clock commands mostly right already.

## To try next: fine-tune Kev-4b overnight

- Generate synthetic training data in code: random character names, playbooks, pool and clock names per example
  (Kev picks among the options in the request, so it should learn the task, not our campaign); verbs
  (give/add/spend/use/take away/set/clear/tick/advance), number words, "a"/"an", ASR mishearings seen live
  (to/two, spin/spend, Vivien, dark faith, in tell); ~1/3 negatives (chatter, objects, stress, "give Clem",
  "give Clem one in") labelled none.
- Keep the 34 real cases out of training as the test set.
- Train with `mds2lux.train` (~/Development/llm/jevs/mds-to-lux), which wraps `kev.train` and continues the
  released checkpoint. The mds2lux run took 19.5 s/record on long states; our states are ~150 tokens, so thousands
  of records should fit in a night. Check whether kev.train can use MLX or only torch/MPS.
- Two changes in one command: split on "and" before asking, or add a second set of questions.
- Also log real voice commands (JSONL: text, extracted changes, applied/rejected) during play, as test and
  training data.

## Scripts

Scratchpad (temporary, copy somewhere durable before relying on them):
`/private/tmp/claude-1741373022/-Users-rs2668-Development-home-gibson/da5a9605-c720-44c3-870f-894516d79509/scratchpad/turion_exp/`
— `common.py` (state, 34 cases, scoring), `run_llm.py`, `run_turion.py`, `run_enum*.py`, `run_kev.py`
(run with mds-to-lux's `.venv/bin/python`).
