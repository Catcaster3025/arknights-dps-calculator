# Handover — Arknights DPS Calculator

This document is the handover for the next maintainer/agent (WorkBuddy). It
describes what exists, what is verified, what is still approximate, and which
mistakes are easy to make.

Repository: <https://github.com/Catcaster3025/arknights-dps-calculator>

---

## 1. What this project is

A frame-based Arknights damage simulator with a Streamlit UI.

- Simulation runs at **30 FPS** (`FPS = 30`).
- Damage is resolved on discrete frames, not with continuous DPS formulas only.
- Random effects use Monte Carlo runs (currently `RUNS = 100` in the UI).
- The UI can show a single deterministic timeline and percentile bands.
- Data is stored in JSON; there is no database and no server-side state.

Run it:

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Windows: double-click `run.bat`.

CLI self-test:

```bash
python calculator.py --self-test --plot none
```

---

## 2. Architecture

```text
app.py
  Streamlit UI.
  - operator/skill/module selection
  - operator filter (rarity/subclass)
  - enemy settings (DEF/RES/HP/weight/air/immunities/block/float windows)
  - skill timing sliders and auto-cast
  - chart, probability bands, effect lanes
  - some self-contained custom engines:
      _deathmau5_v2()   Deathmau5 custom engine
      _marcille_s3()    Marcille S3 mana/chant state machine
  - calls calculator.simulate_once for generic operators

calculator.py
  Core simulator.
  - frame loop
  - Operator / Enemy / Summon / Drone models
  - SP, skills, attacks, projectiles, buffs, debuffs
  - generic damage formulas
  - Logos / Goldenglow / Deathmau5 support code (some is used, some legacy)
  - CLI (`--operator`, `--skill`, `--self-test`, `--monte-carlo`)

data.json
  Runtime game data.
  - attributes / progression / trust / potential / modules
  - talents with effects and potential_scaling
  - skills: SP, duration, multipliers, attack speed, periodic ticks, target type
  - calculation_mechanics: human-readable mechanism registry

catalog.json
  Lightweight operator catalog for the UI selector.
  - id, name, rarity, class, subclass
  - implemented, engine_profile

docs/
  formulas.md, deathmau5_design.md, probability_comparison.md
  screenshots/ui.png

.github/
  Issue forms, PR template, CI (compile + self-test)
```

Important: `app.py` imports `calculator` at module import time. Streamlit does
not hot-reload imported modules reliably. After changing `calculator.py`, fully
restart Streamlit, not only refresh the page.

`run_simulation` in `app.py` is decorated with `@st.cache_data`. Cache keys
include the arguments; when changing calculation logic, bump `CACHE_VERSION` or
restart to avoid stale results.

---

## 3. Data model

A normal operator entry contains:

```json
{
  "id": "eyjafjalla",
  "name": "艾雅法拉",
  "rarity": 6,
  "class": "术师",
  "subclass": "中坚术师",
  "attributes": {},
  "progression": { "phases": [], "potential_ranks": [], "trust_atk_max": 0 },
  "talents": [],
  "modules": [],
  "skills": [],
  "calculation_mechanics": []
}
```

Skill fields used by the generic engine include:

```text
sp_cost, initial_sp, duration, sp_recovery, sp_regen_per_sec, sp_trigger
atk_buff_pct, atk_multiplier, interval_delta, attack_speed, targets
damage_type, range_ref, tick_interval_frames, atk_multiplier_start/max
main_hits, next_attack, max_charges, post_skill_stun_seconds
end_burst_multiplier, float_seconds, target_type, target_max_hp_pct
```

Module levels are read by `compute_stats` / `Operator.talent_value`:

```text
atk, hp, def, res, attack_speed, res_ignore_flat, trait_res_ignore_flat
talent_atk_pct, talent_atk_pct_pot6, proc_chance, extra_multiplier
extra_hit_multiplier, element_multiplier, self_destruct_multiplier
self_destruct_multiplier_pot3, drone_initial_multiplier, drone_max_multiplier
talent_res_debuff_pct, talent_res_aura_pct, talent_fragile_arts_pct
extra_sp_chance, extra_sp_bonus, talent_initial_sp
```

**Warning:** this is a partial key-based override system. New module fields do
not automatically work; they must be read by `talent_value`, `compute_stats`,
`current_atk`, or the relevant custom engine. This has already caused bugs.

### Module equip rule in the UI

```text
Elite 2, level >= 60, trust >= 100
```

Default build:

```text
max elite/level, potential 6, trust 100, last 3-level module
```

---

## 4. Implemented operators

24 of 60 catalog entries currently have calculation support. “Stable” means
the main path has been tested; it does not mean every frame interaction is
perfect.

| Operator | Rarity | Subclass | Status |
|---|---:|---|---|
| 艾雅法拉 | 6 | 中坚术师 | Stable |
| 逻各斯 | 6 | 中坚术师 | Stable (recent parameter fixes) |
| 澄闪 | 6 | 驭械术师 | Stable (recent parameter fixes) |
| 死芒 | 6 | 塑灵术师 | Custom v2, partial |
| 伊芙利特 | 6 | 轰击术师 | Partial |
| 刻俄柏 | 6 | 中坚术师 | Stable |
| 谬因 | 6 | 轰击术师 | Partial |
| 玛露西尔 | 6 | 扩散术师 | Partial (S3 custom state machine) |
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

Unimplemented catalog entries are selectable but show a warning and stop
before producing numbers.

---

## 5. Implemented core mechanics

- 30 FPS frame simulation
- elite / level / potential / trust / module panel calculation
- manual cast frames and auto-cast when SP is full
- attack windup / hit delay / projectile landing
- arts / physical / true / elemental damage channels
- DEF and RES debuffs, flat and percentage
- fragile / vulnerability, same-name refresh and category multiplication
- elemental necrosis: EP accumulation, burst, 800/s for 15s (Logos Δ)
- Goldenglow drones: ramp, pity self-destruct, X module multipliers
- Logos extra random hits and RES/DEF-ish debuffs
- Deathmau5 custom v2: body, special servant, S1/S2/S3, minions, X kill buff,
  block windows, sleep, minion removal
- Marcille S3 custom mana/chant/multi-blast state machine
- enemy air/ground, weight, float, block windows, sleep immunity
- negative-area effect lanes on the chart
- Monte Carlo percentiles for total damage

## 6. Mechanics that are still partial

- **Ifrit**: no burn (灼燃) accumulation, no 1000/2000 burst thresholds, no
  leader/normal distinction, no Δ S3 elemental follow-up.
- **Deathmau5**: v2 is parametric, not a full path/blocking simulation. Minion
  counts are abstract. Some S3 special-servant upgrade/consume behavior is
  approximate.
- **Marcille**: S1 mana is basic; S2 summon upgrade/second use incomplete;
  S3 extra explosions are modeled but chant interruption and early stop are
  simplified.
- **Aroma**: landing damage can hit all targets; real radius/position is not
  simulated.
- **Snow**: float is approximated; Y-module fragile split and true landing
  radius need work.
- **Tomimi**: S2 random three-way effects are approximate; range shrink not
  modeled.
- **Corroserum**: idle SP regen condition rarely triggers; multi-target not
  validated.
- **Xielv**: two “soundburst tool” operators are an abstraction, not a real
  multi-operator position system.
- **Enemy control**: cold/freeze/slow are recorded and displayed but do not
  yet change damage or enemy attack behavior consistently.
- **Multi-operator**: no general team/aura/debuff composition engine.

---

## 7. Known bugs / high-risk areas

### 7.1 Parameter resolution is not generic

`talent_value` handles a fixed list of keys. New module fields can be ignored
silently. Recently fixed:

- Goldenglow X3 self-destruct multiplier: was 3.15, now 3.75 at P3.
- Goldenglow drone initial multiplier: was hardcoded 0.20, now module 0.35.
- Logos Δ3 extra hit multiplier: was 0.60, now 0.65; element multiplier kept
  at 0.60.
- Goldenglow self-destruct now replaces the normal hit instead of adding it.

Any new module field must be checked end-to-end with a single-event log.

### 7.2 Self-destruct replacement

The current engine treats a self-destruct as replacing that drone's normal hit.
This is based on community frame-test claims, not a direct PRTS field. Keep a
single-event test asserting:

```text
X3 P6 self-destruct = 2083.86 at panel 454 / RES 50 / 18 pen
```

### 7.3 Deathmau5 block state

Deathmau5 v2 uses user-entered block windows rather than a full summon
blocking simulation. It does not automatically know whether a specific summon
is alive and blocking. The generic engine has summon blocking, but the v2
engine does not fully share it.

### 7.4 Cache / stale modules

Streamlit caches `calculator` module and `run_simulation` results. After code
changes, restart Streamlit and/or increment `CACHE_VERSION`. An ImportError for
a newly added function usually means an old Streamlit process is running.

### 7.5 Death cap

The generic engine caps enemy HP naturally by stopping damage at 0. Deathmau5
v2 post-processes curves to the boss HP cap. Check death frame and source-curve
sums when adding new damage sources.

### 7.6 Multi-target attribution

Total damage and single-target damage can diverge. Do not describe a
single-target drop as the cause of a total-damage drop without per-enemy
breakdowns. Add per-enemy/per-source columns before optimizing.

### 7.7 Data quality

Some values were transcribed manually from PRTS and may use M3 or a particular
potential assumption. Always record the source and the potential/level used.
Do not silently change data to make a number match.

---

## 8. Special conventions

1. **All time UI must use `秒+帧`**, e.g. `9s27f`, never bare decimals.
   Use `format_frame()`.
2. Default simulation duration is **90s**.
3. Default enemy block/float windows are empty: the enemy is not blocked and
   not floating unless the user enters a window.
4. Default operator build is max elite/level, potential 6, trust 100, last
   3-level module.
5. Module equip requires E2, level >= 60, trust >= 100.
6. UI labels and documentation are Chinese-first; code comments can be English.
7. Prefer data fields over `if operator == ...` when a mechanic is reusable.
8. Do not add unsourced game values.
9. Do not commit game art/audio; only UI screenshots and derived data.
10. Keep the app usable without a server-side database.

---

## 9. Damage formulas in plain language

These are the formulas the current engine uses. Read `compute_damage()` before
changing anything.

### 9.1 Basic attack

```text
basic = current_ATK × skill_multiplier + flat_add
```

For arts, add the target's `flat_arts_taken` (e.g. Logos 165) to `basic` before
RES.

### 9.2 Effective RES

```text
res = base_res
res += sum of flat RES debuffs (same-name: strongest only)
res *= product of (1 - percentage_RES_reduction/100) for each category
res = clamp(res, 0, 100)
eff_res = clamp((1 - p_res/100) × (res - f_res), 0, 100)
```

Important: flat RES shred and percentage RES shred are different. Do not add
them into one number. Percentage shred is multiplicative with itself by
category; same-name entries refresh, not stack.

### 9.3 Effective DEF

```text
eff_def = max(0, (1 - p_def/100) × (effective_def - f_def))
```

### 9.4 Arts damage

```text
damage = max(0.05 × basic, basic × (100 - eff_res) / 100)
```

The 5% is a floor, not a separate multiplier.

### 9.5 Physical damage

```text
damage = max(0.05 × basic, basic - eff_def)
```

### 9.6 True damage

```text
damage = basic
```

### 9.7 Elemental damage

Elemental damage bypasses DEF/RES, but has its own vulnerability channel:

```text
damage = basic × elemental_vulnerability_multiplier
```

Necrosis burst currently:

```text
800 damage per second for 15 seconds
```

This is separate from normal arts damage. Do not apply RES to it.

### 9.8 Fragile / vulnerability

Current implementation:

```text
for each vulnerability category:
    take the maximum active value in that category
multiplier = product of (1 + max_value/100) across categories
```

So:

- Same-name fragile refreshes; it does not stack additively.
- Different categories multiply.
- Fragile applies after DEF/RES, not before.
- Elemental damage uses a separate vulnerability channel.

### 9.9 Damage dealt / reductions

```text
damage *= 1 + damage_dealt_bonus/100
damage *= 1 - enemy_damage_reduction/100
if physical:
    damage *= 1 - enemy_physical_reduction/100
```

### 9.10 Common mistakes

- Do not apply RES to true or elemental damage.
- Do not add flat RES shred and percentage RES shred as one additive value.
- Do not apply fragile before the DEF/RES step.
- Do not count a “+25% ATK” as `×1.25` if the game defines it as additive with
  another ATK% category; check the category.
- Do not treat “attack interval reduced by 1.1s” as “attack speed +X%”.
- Do not assume a summon scales with the operator's module stats unless the
  data/source says so.
- Do not double-count a hit that is replaced by a self-destruct/special attack.

---

## 10. Testing workflow

For every new operator or mechanic:

1. Add data with sources.
2. Add a single-event test (one hit, known ATK/RES/DEF).
3. Add a 3-scenario test with different duration/RES/level.
4. Compare to hand calculation.
5. Run:

```bash
python -m py_compile app.py calculator.py
python calculator.py --self-test --plot none
```

6. Check the UI via Streamlit or `streamlit.testing.v1.AppTest`.
7. Update `calculation_mechanics` and the README status table.

Do not accept “the total looks plausible” as validation.

---

## 11. How to add a new operator

1. Add a full entry to `data.json`.
2. Add to `catalog.json` with `implemented: true` and `engine_profile`.
3. If the operator needs a custom engine, put it in `app.py` or a new module;
   avoid mixing it into the generic `Operator` class unless reusable.
4. Add module levels and talent `effects` using existing keys only after
   verifying the engine reads them.
5. Add `calculation_mechanics` entries and statuses.
6. Add tests/expected values.
7. Run the UI check.

---

## 12. Git / CI

The repository root is `F:\DSHarknights\arknights_calc` on the original
machine.

CI (`.github/workflows/ci.yml`) runs:

```text
python -m py_compile app.py calculator.py
python calculator.py --self-test --plot none
```

If a push is rejected with a `workflow` scope error, the token must have the
GitHub `workflow` permission. Do not commit tokens.

---

## 13. First tasks for WorkBuddy

Recommended priority:

1. Replace the key-by-key module override logic with a generic resolver.
2. Add single-event regression tests for:
   - Goldenglow X3 self-destruct
   - Logos Δ3 extra hit
   - Ifrit/Deathmau5 block interactions
3. Add per-enemy, per-source damage breakdown for multi-target runs.
4. Implement Ifrit burn accumulation and normal/leader thresholds.
5. Add 10,000-run Monte Carlo with confidence intervals.
6. Finish Marcille S2/S3 and Aroma/Snow/Tomimi partial mechanics.
7. Keep the README operator status table and `calculation_mechanics` in sync.

---

## 14. What not to do

- Do not “fix” a number by hardcoding a result.
- Do not change data without a source.
- Do not add operator-specific `if` branches to the generic engine when a data
  field would work.
- Do not use decimal seconds in the UI; use `秒+帧`.
- Do not assume the current total-damage result is correct just because it is
  reproducible.
- Do not commit `.log`, test screenshots, virtual environments, or tokens.

---

## 15. Contact / context

Original author’s GitHub: `Catcaster3025`

The project is an unofficial fan project. See `NOTICE.md`,
`DATA_LICENSE.md`, and `LICENSE` for attribution and licensing.
