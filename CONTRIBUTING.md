# Contributing

Thanks for helping improve the calculator.

## Ways to contribute

- Report a wrong number with the exact build, enemy, skill timing, and expected
  result.
- Correct operator data and include a PRTS / Arknights Wiki link.
- Add hand-calculation tests for an existing operator.
- Implement a missing operator or mechanic.
- Improve UI, documentation, or performance.

## Data corrections

Every data change should include:

1. Operator ID and field changed.
2. Old value and new value.
3. Source link (PRTS preferred).
4. Whether the change affects only display or also damage.

Do not add values from memory or unsourced assumptions.

## Operator implementation checklist

- [ ] Add operator to `data.json`
- [ ] Add to `catalog.json` with `implemented: true`
- [ ] Add skills, talents, modules, progression
- [ ] Add `calculation_mechanics` entries if applicable
- [ ] Run at least 3 scenarios with different duration / RES / level
- [ ] Compare program output with a hand calculation
- [ ] Run `python calculator.py --self-test --plot none`
- [ ] Check the UI with AppTest or manually

## Testing

```bash
python -m py_compile app.py calculator.py
python calculator.py --self-test --plot none
```

If you add a new custom engine, add a small test script under `tests/` and
describe the expected number in the PR.

## Code style

- Keep custom operator engines self-contained where practical.
- Do not hardcode operator-specific values in the generic path unless they are
  data-driven.
- Prefer adding a data field over `if operator == ...` when the mechanic is
  reusable.
- Do not commit game art, audio, or other proprietary assets.

## Pull requests

- Keep PRs focused and small.
- Explain what changed and how it was verified.
- Link the issue if one exists.
- Include before/after numbers for damage changes.

## Licensing

By contributing code, you agree to license it under MIT. By contributing data
or documentation, you agree to license it under CC BY-NC-SA 4.0.
