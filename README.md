# Arknights DPS Calculator

A frame-based Arknights damage simulator with a Streamlit UI, focused on
caster operators, skill timing, enemy debuffs, summons, and per-hit mechanics.

![UI screenshot](docs/screenshots/ui.png)

> **Status: alpha.** The calculator is usable for complex comparisons, but some
> operator mechanics are still partial or approximate. See
> [Known limitations](#known-limitations).

## Features

- 30 FPS frame-level simulation
- Operator / skill / module selection
- Elite, level, potential, trust, and module gates
- Enemy DEF / RES / HP / weight / air-ground / immunities
- Manual or automatic skill casting
- Frame-accurate cast sliders with jump-to-frame inputs
- Cumulative damage chart with per-source curves
- Negative-area effect lanes for block, sleep, float, kill buffs, etc.
- Monte-Carlo runs for random effects
- Built-in self-test: `python calculator.py --self-test --plot none`

## Quick start

Requires Python 3.10+.

```bash
git clone https://github.com/Catcaster3025/arknights-dps-calculator.git
cd arknights-dps-calculator
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

On Windows you can also double-click `run.bat`.

## Project structure

```text
app.py                 Streamlit UI and some custom engines
calculator.py          Generic frame simulator and CLI
data.json              Operator, skill, talent, module data
catalog.json           Operator catalog used by the selector
docs/                  Design notes, formulas, screenshots
docs/formulas.md       Damage formula notes
docs/deathmau5_design.md
```

## Implemented operators

The catalog contains 60 caster entries. 24 currently have calculation support:

| Operator | Rarity | Subclass | Status |
|---|---:|---|---|
| 艾雅法拉 | 6 | 中坚术师 | Stable |
| 逻各斯 | 6 | 中坚术师 | Stable |
| 澄闪 | 6 | 驭械术师 | Stable |
| 死芒 | 6 | 塑灵术师 | Custom engine, partial |
| 伊芙利特 | 6 | 轰击术师 | Partial |
| 刻俄柏 | 6 | 中坚术师 | Stable |
| 谬因 | 6 | 轰击术师 | Partial |
| 玛露西尔 | 6 | 扩散术师 | Partial (S3 state machine) |
| 天火 | 5 | 扩散术师 | Stable |
| 寒檀 | 5 | 扩散术师 | Partial |
| 炎狱炎熔 | 5 | 扩散术师 | Partial |
| 莱恩哈特 | 5 | 扩散术师 | Partial |
| 蚀清 | 5 | 轰击术师 | Partial |
| 阿罗玛 | 5 | 轰击术师 | Partial |
| 特米米 | 5 | 中坚术师 | Partial |
| 雪绒 | 5 | 中坚术师 | Partial |
| 苦艾 | 5 | 中坚术师 | Stable |
| 夜烟 | 4 | 中坚术师 | Stable |
| 格雷伊 | 4 | 扩散术师 | Stable |
| 远山 | 4 | 扩散术师 | Partial |
| 协律 | 4 | 轰击术师 | Abstract soundburst tools |
| 12F | 2 | 扩散术师 | Stable |
| 炎熔 | 3 | 扩散术师 | Stable |
| 史都华德 | 3 | 中坚术师 | Stable |

Unimplemented catalog entries are visible in the UI but show a warning instead
of producing numbers.

## Data model

Each implemented operator can contain:

- `attributes`, `progression`, `talents`, `modules`
- `skills` with SP, duration, multipliers, attack speed, periodic ticks, etc.
- `calculation_mechanics` for the mechanism/status table
- `engine_profile`: `generic`, `custom`, or `null`

Module equip rules in the UI:

```text
Elite 2, level >= 60, trust >= 100
```

Default build: max elite/level, potential 6, trust 100, last 3-level module.

## Known limitations

This is not a complete game engine. Current limitations include:

- Some operators use simplified mechanics (summons, mana, random tiles,
  multi-target landing, etc.)
- Multi-operator composition is not fully supported
- Some modules and talents are partial
- Enemy control effects are recorded but may not change damage
- Random-tile skills can use an equivalent hit probability instead of full
  tile simulation
- Results are only as accurate as the data and assumptions in `data.json`

See the in-app **机制与加成明细** and **干员接入状态** tables for the current
status of each operator.

## Data sources and attribution

Data was cross-checked against:

- [PRTS Wiki](https://prts.wiki/)
- [Arknights Wiki (Bilibili)](https://wiki.biligame.com/arknights/)

See `NOTICE.md` and `DATA_LICENSE.md`.

## Contributing

Contributions are welcome, especially:

- data corrections with a PRTS source
- new operator implementations
- hand-calculation tests for existing operators
- UI/UX improvements
- documentation fixes

Please read `CONTRIBUTING.md` before opening a PR.

## License

- Code: MIT License, see `LICENSE`
- Data and documentation: CC BY-NC-SA 4.0, see `DATA_LICENSE.md`

This is an unofficial fan project, not affiliated with Hypergryph.
