#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Streamlit UI for arknights_calc.

Run:
    python -m streamlit run app.py

Features:
- operator + skill selection (S1/S2/S3)
- dynamic elite/level/potential/trust/module
- enemy DEF/RES/HP/speed/reduction/shield/dodge, 1-5 dummies
- top-tail probability slider (0.1% = P99.9, 50% = P50)
- Plotly cumulative curves with "9s27f" time formatting
- total damage and single-enemy damage curves
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

import numpy as np
import plotly.express as px
import plotly.graph_objects as go
import re
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))

from calculator import FPS, load_data, parse_cast_frames, simulate_once  # noqa: E402

try:
    from calculator import parse_block_windows  # noqa: E402
except ImportError:
    # Streamlit may cache an older calculator module after a hot reload.
    def parse_block_windows(text: str) -> list[tuple[int, int]]:
        def parse_time(token: str) -> int:
            token = token.strip()
            m = re.fullmatch(r"(\d+(?:\.\d+)?)s(?:(\d+)f)?", token, flags=re.IGNORECASE)
            if m:
                return round(float(m.group(1)) * FPS) + int(m.group(2) or 0)
            return round(float(token) * FPS)

        out: list[tuple[int, int]] = []
        for part in re.split(r"[,;，；]+", str(text).strip()):
            part = part.strip()
            if not part:
                continue
            m = re.fullmatch(r"(.+?)\s*[-~—]\s*(.+)", part)
            if not m:
                continue
            start = max(0, parse_time(m.group(1)))
            end = max(start, parse_time(m.group(2)))
            out.append((start, end + 1))
        out.sort()
        merged: list[tuple[int, int]] = []
        for a, b in out:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        return merged

DATA = load_data()
RUNS = 100
SEED = 20261129
CACHE_VERSION = 3

OPERATOR_NAMES = {op["id"]: op["name"] for op in DATA["operators"]}
OPERATOR_DATA = {op["id"]: op for op in DATA["operators"]}
CATALOG = json.loads(
    (Path(__file__).resolve().parent / "catalog.json").read_text(encoding="utf-8")
)["operators"]


def make_args(
    operator: str,
    skill: str,
    elite: int,
    level: int,
    potential: int,
    trust: float,
    module: str,
    defense: float,
    res: float,
    hp: float,
    move_speed: float,
    damage_reduction: float,
    shield: float,
    dodge: float,
    dummies: int,
    duration: float,
    cast_frames: tuple[int, ...] = (),
    deploy_frame: int = 0,
    warm_start: bool = False,
    dm_config: dict | None = None,
    immunities: tuple[str, ...] = (),
    block_windows: str = "",
    auto_cast: bool = False,
    enemy_type: str = "ground",
    enemy_weight: int = 1,
    float_immune: bool = False,
    float_windows: str = "",
    xielv_tools: list | None = None,
    aphrisa_repeater: bool = True,
    random_hit_pct: float = 100.0,
) -> argparse.Namespace:
    dm_config = dm_config or {}
    return argparse.Namespace(
        operator=operator,
        skill=skill,
        cast_frames=list(cast_frames),
        deploy_frame=deploy_frame,
        warm_start=warm_start,
        duration=duration,
        skill_start=0.0,
        dummies=dummies,
        elite=elite,
        level=level,
        potential=potential,
        trust=trust,
        module=module,
        defense=defense,
        res=res,
        hp=hp,
        move_speed=move_speed,
        damage_reduction=damage_reduction,
        physical_reduction=0.0,
        shield=shield,
        dodge=dodge,
        buff_atk=0.0,
        buff_as=0.0,
        damage_dealt=0.0,
        fragile=0.0,
        moving=False,
        plot="none",
        verbose=False,
        json=False,
        self_test=False,
        monte_carlo=False,
        compare=False,
        runs=RUNS,
        seed=SEED,
        threshold=50.0,
        dm_s1_bursts=int(dm_config.get("s1_bursts", 3)),
        dm_special_level=int(dm_config.get("special_level", 0)),
        dm_special_sp=float(dm_config.get("special_sp", 15)),
        dm_block_intervals=str(dm_config.get("block_intervals", "")),
        dm_buff_times=str(dm_config.get("buff_times", "")),
        dm_buff_enabled=bool(dm_config.get("buff_enabled", True)),
        dm_minions=dm_config.get("minions", []),
        immunities=list(immunities),
        block_windows=block_windows,
        auto_cast=bool(auto_cast),
        enemy_type=enemy_type,
        enemy_weight=enemy_weight,
        float_immune=bool(float_immune),
        float_windows=float_windows,
        xielv_tools=xielv_tools or [],
        aphrisa_repeater=bool(aphrisa_repeater),
        random_hit_pct=float(random_hit_pct),
        marcus_mana=float(dm_config.get("marcus_mana", 76)),
        marcus_first=float(dm_config.get("marcus_first", 6.0)),
        marcus_manual_casts=int(dm_config.get("marcus_manual_casts", 0)),
        marcus_close_offset=float(dm_config.get("marcus_close_offset", 10.0)),
        marcus_post_lock=float(dm_config.get("marcus_post_lock", 5.0)),
        dm_servant_hits=int(dm_config.get("servant_hits", 0)),
        dm_boss_attack_interval=float(dm_config.get("boss_attack_interval", 2.0)),
        dm_s3_aoe_count=int(dm_config.get("s3_aoe_count", 3)),
        dm_as_pct=float(dm_config.get("as_pct", 100.0)),
    )


def single_enemy_curve(sim, frames: int) -> np.ndarray:
    """Cumulative damage dealt to enemy index 0 (the primary dummy)."""
    per_frame = np.zeros(frames, dtype=float)
    for event in sim.events:
        if event.target_id == 0:
            per_frame[event.frame] += event.damage
    return np.cumsum(per_frame)


def elemental_burst_curve(sim, frames: int) -> np.ndarray:
    """Cumulative elemental-burst DoT damage (all enemies)."""
    per_frame = np.zeros(frames, dtype=float)
    for event in sim.events:
        if event.skill_id == "elemental_burst":
            per_frame[event.frame] += event.damage
    return np.cumsum(per_frame)


def type_curves(sim, frames: int, target_id: int | None = None) -> dict[str, np.ndarray]:
    """Cumulative damage split by type, optionally only one enemy."""
    buffers = {
        "physical": np.zeros(frames, dtype=float),
        "arts": np.zeros(frames, dtype=float),
        "true": np.zeros(frames, dtype=float),
        "elemental": np.zeros(frames, dtype=float),
    }
    for event in sim.events:
        if target_id is not None and event.target_id != target_id:
            continue
        key = event.damage_type if event.damage_type in buffers else "true"
        buffers[key][event.frame] += event.damage
    return {key: np.cumsum(buf) for key, buf in buffers.items()}


def _deathmau5_v2(data: dict, args, runs: int) -> dict:
    """Self-contained Deathmau5 v2 parametric engine.

    Lives in app.py so it does not depend on the calculator module having been
    reloaded by Streamlit.
    """
    op = next(o for o in data["operators"] if o["id"] == "deathmau5")
    frames = int(round(args.duration * FPS))
    times = np.array([f / FPS for f in range(frames)], dtype=float)

    # Body ATK from progression + trust + potential + module.
    prog = op["progression"]
    e2 = next(p for p in prog["phases"] if int(p["elite"]) == 2)
    base_atk = float(e2["frames"][-1]["atk"])
    potential_atk = sum(
        float(r.get("atk", 0))
        for r in prog.get("potential_ranks", [])
        if int(r.get("rank", 0)) <= int(args.potential) - 1
    )
    trust_atk = float(prog.get("trust_atk_max", 0)) * min(100, int(args.trust)) / 100.0
    module_atk = 0.0
    module_level = None
    if args.module and args.module != "none":
        module_id, stage = args.module[:-1], int(args.module[-1])
        for mod in op.get("modules", []):
            if mod.get("id") == module_id:
                for lv in mod.get("levels", []):
                    if int(lv.get("stage", 0)) == stage:
                        module_level = lv
                        module_atk = float(lv.get("atk", 0))
    body_atk = base_atk + potential_atk + trust_atk + module_atk

    # Second talent (potential scaling).
    talent = next(t for t in op.get("talents", []) if t.get("name") == "回光黯淡")
    threshold = float(talent.get("effects", {}).get("hp_threshold_pct", 50))
    talent_mult = float(talent.get("effects", {}).get("atk_multiplier", 1.4))
    for scale in talent.get("potential_scaling", []):
        if int(args.potential) >= int(scale.get("min_potential", 999)):
            threshold = float(scale.get("hp_threshold_pct", threshold))
            talent_mult = float(scale.get("atk_multiplier", talent_mult))

    blocked_mult = float((module_level or {}).get("blocked_target_atk_multiplier", 1.0))
    kill_buff = float((module_level or {}).get("on_kill_atk_buff_pct", 0.0))
    boss_hp = float(args.hp)
    res = float(args.res)
    arts_mult = (100.0 - max(0.0, min(100.0, res))) / 100.0

    def parse_intervals(text: str) -> list[tuple[int, int]]:
        intervals = []
        if not text:
            return [(0, frames)]
        for part in text.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-", 1)
                intervals.append((int(float(a)), int(float(b))))
            else:
                intervals.append((int(float(part)), frames))
        return intervals or [(0, frames)]

    block_intervals = parse_block_windows(str(getattr(args, "block_windows", "") or ""))
    float_intervals = parse_block_windows(str(getattr(args, "float_windows", "") or ""))
    special_level = int(getattr(args, "dm_special_level", 0) or 0)
    special_sp = float(getattr(args, "dm_special_sp", 15) or 15)
    s1_bursts = int(getattr(args, "dm_s1_bursts", 3) or 3)
    buff_times_text = str(getattr(args, "dm_buff_times", "") or "")
    buff_enabled = bool(getattr(args, "dm_buff_enabled", True))
    minion_specs = getattr(args, "dm_minions", []) or []
    immunities = set(getattr(args, "immunities", []) or [])
    sleep_immune = "沉睡" in immunities
    unblockable = "不可阻挡" in immunities
    servant_hits = int(getattr(args, "dm_servant_hits", 0) or 0)
    boss_interval = float(getattr(args, "dm_boss_attack_interval", 2.0) or 2.0)

    def _servant_base() -> tuple[float, float, float]:
        stats = op.get("summon_stats", {}).get("normal", {})
        phases = stats.get("phases", [])
        phase = next((p for p in phases if int(p["elite"]) == int(args.elite)), None)
        if not phase:
            return 308.0, 1850.0, 255.0
        fr = phase["frames"]
        lv = max(int(fr[0]["level"]), min(int(args.level), int(fr[-1]["level"])))
        span = max(1, int(fr[-1]["level"]) - int(fr[0]["level"]))
        t = (lv - int(fr[0]["level"])) / span
        return (
            float(fr[0]["atk"]) + (float(fr[-1]["atk"]) - float(fr[0]["atk"])) * t,
            float(fr[0]["hp"]) + (float(fr[-1]["hp"]) - float(fr[0]["hp"])) * t,
            float(fr[0]["def"]) + (float(fr[-1]["def"]) - float(fr[0]["def"])) * t,
        )

    base_atk, base_hp, base_def = _servant_base()

    def summon_stats(kind: str, level: int) -> dict:
        level = int(level)
        if kind == "normal":
            level = min(1, max(0, level))
            return {"atk": base_atk * (1 + level), "def": base_def * (1 + 0.4 * level), "block": 1 + level, "interval": 54, "radius": 1.0}
        level = min(6, max(0, level))
        return {"atk": base_atk * (3 + 0.8 * level), "def": base_def * (2 + 0.4 * level), "block": 2 + (1 if level >= 3 else 0) + (1 if level >= 6 else 0), "interval": 75, "radius": 1 + (1 if level >= 3 else 0) + (1 if level >= 6 else 0)}

    special = summon_stats("special", special_level)
    special_atk = special["atk"]
    special_interval = special["interval"]
    skill_active_frames = 8 * FPS
    skill_recharge_frames = 15 * FPS
    first_skill_frame = round((15.0 - special_sp) * FPS)
    s3_aoe_count = int(getattr(args, "dm_s3_aoe_count", 3) or 3)
    as_pct = float(getattr(args, "dm_as_pct", 100.0) or 100.0)
    aoe_gap_frames = max(1, round(48 * 100.0 / as_pct))
    sp_block_frames = int(s3_aoe_count) * aoe_gap_frames

    def is_blocked(frame: int) -> bool:
        if unblockable:
            return False
        if any(a <= frame < b for a, b in float_intervals):
            return False
        return any(a <= frame < b for a, b in block_intervals)

    def death_frame() -> int:
        if servant_hits <= 0:
            return frames
        engage = next((a for a, _ in block_intervals), 0)
        return engage + servant_hits * round(boss_interval * FPS)

    special_death = death_frame()

    # Minion timeline (parametric): each minion dies when S3 AoE + special skill
    # Kill-buff timing: up to 12 trigger points (秒+帧), non-stacking.
    # Each trigger refreshes/extends the buff to trigger + 10s; overlapping
    # triggers are merged into one region, so the +25% never stacks.
    kill_buff_regions: list[tuple[int, int]] = []
    if buff_times_text and buff_enabled:
        triggers: list[int] = []
        for part in re.split(r"[,，]", buff_times_text):
            part = part.strip()
            if not part:
                continue
            triggers.append(parse_frame_text(part))
        for t in triggers[:12]:
            if 0 <= t < frames:
                kill_buff_regions.append((t, min(frames, t + round(10.0 * FPS))))
        kill_buff_regions.sort()
        merged: list[tuple[int, int]] = []
        for a, b in kill_buff_regions:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        kill_buff_regions = merged
    if kill_buff <= 0:
        kill_buff_regions = []
    minion_lines: list[tuple[int, int]] = []
    explicit_casts = sorted(int(x) for x in (getattr(args, "cast_frames", []) or []))
    auto_cast = bool(getattr(args, "auto_cast", False))

    def auto_frames(cost: float, initial: float, skill_frames: int, block_frames: int) -> list[int]:
        first = 0 if getattr(args, "warm_start", False) else max(0.0, cost - initial)
        t = round(first * FPS)
        out: list[int] = []
        while t < frames and len(out) < 20:
            out.append(t)
            t += skill_frames + round(cost * FPS) + block_frames
        return out

    def buff_active(frame: int) -> bool:
        return kill_buff > 0 and any(a <= frame < b for a, b in kill_buff_regions)

    def atk_at(frame: int, base: float) -> float:
        mult = blocked_mult if is_blocked(frame) else 1.0
        if buff_active(frame):
            mult *= 1.0 + kill_buff / 100.0
        return base * mult

    def boss_ratio(cum: float) -> float:
        return max(0.0, (boss_hp - cum) / boss_hp * 100.0)

    body = np.zeros(frames, dtype=float)
    sp_hits = np.zeros(frames, dtype=float)
    skill_hits = np.zeros(frames, dtype=float)
    s1_burst = np.zeros(frames, dtype=float)
    s2_hits = np.zeros(frames, dtype=float)
    s3_aoe = np.zeros(frames, dtype=float)
    minion_hits = np.zeros(frames, dtype=float)

    cum = 0.0
    interval = round(float(op["attributes"]["base_attack_interval"]) * FPS)
    hit_delay = int(op.get("attack_animations", {}).get("normal", {}).get("hit_delay_frames", 20))

    # Cast / mode schedule (computed before body attacks so a cast can cancel
    # an in-flight normal windup, and S3 mode suppresses normal attacks).
    cast_frames_list: list[int] = []
    mode_windows: list[tuple[int, int]] = []
    if args.skill == "s1":
        s1 = next(s for s in op["skills"] if s["id"] == "s1")
        cost, initial = float(s1.get("sp_cost", 13)), float(s1.get("initial_sp", 8))
        fallback = round(((cost - initial) / 1.0) * FPS)
        cast_frames_list = auto_frames(cost, initial, 0, round(2.0 * FPS)) if auto_cast else (list(explicit_casts) if explicit_casts else [fallback])
    if args.skill == "s2":
        s2 = next(s for s in op["skills"] if s["id"] == "s2")
        cost, initial = float(s2.get("sp_cost", 20)), float(s2.get("initial_sp", 14))
        fallback = round(((cost - initial) / 1.0) * FPS)
        cast_frames_list = auto_frames(cost, initial, round(12.0 * FPS), 0) if auto_cast else (list(explicit_casts) if explicit_casts else [fallback])
        for cast in cast_frames_list:
            mode_windows.append((cast, cast + round(12.0 * FPS)))
    if args.skill == "s3":
        s3 = next(s for s in op["skills"] if s["id"] == "s3")
        cost, initial = float(s3.get("sp_cost", 16)), float(s3.get("initial_sp", 5))
        fallback = round(((cost - initial) / 1.0) * FPS)
        cast_list = auto_frames(cost, initial, s3_aoe_count * aoe_gap_frames, sp_block_frames) if auto_cast else (list(explicit_casts) if explicit_casts else [fallback])
        for cast in cast_list:
            cast_frames_list.append(cast)
            mode_end = cast + s3_aoe_count * aoe_gap_frames
            mode_windows.append((cast, mode_end))

    sleep_regions: list[tuple[int, int]] = []
    if args.skill == "s2" and not sleep_immune:
        sleep_regions = [(c, min(frames, c + round(12.0 * FPS))) for c in cast_frames_list]

    def sleep_active(frame: int) -> bool:
        return any(a <= frame < b for a, b in sleep_regions)

    def normal_cancelled_or_suppressed(start: int, land: int) -> bool:
        for c in cast_frames_list:
            if start <= c < land:
                return True
        return any(a <= start < b for a, b in mode_windows)

    next_body = hit_delay
    while next_body < frames:
        land = next_body + hit_delay
        if land >= frames:
            break
        if normal_cancelled_or_suppressed(next_body, land):
            # Jump past any overlapping S3 mode so we resume normal attacks
            # after the mode window instead of firing during it.
            for a, b in mode_windows:
                if a <= next_body < b:
                    next_body = b
                    break
            else:
                next_body += interval
            continue
        mult = talent_mult if boss_ratio(cum) < threshold else 1.0
        dmg = max(0.05 * atk_at(next_body, body_atk) * mult, atk_at(next_body, body_atk) * mult * arts_mult)
        body[next_body] += dmg
        cum += dmg
        next_body += interval

    if args.skill == "s1":
        pre_delay = int(op.get("attack_animations", {}).get("s1", {}).get("hit_delay_frames", 13))
        for cast in cast_frames_list:
            for k in range(max(0, s1_bursts)):
                bf = cast + pre_delay + k * 3
                if bf >= frames:
                    break
                mult = talent_mult if boss_ratio(cum) < threshold else 1.0
                dmg = max(0.05 * atk_at(bf, body_atk) * 4.5 * mult, atk_at(bf, body_atk) * 4.5 * mult * arts_mult)
                s1_burst[bf] += dmg
                cum += dmg

    if args.skill == "s2":
        for cast in cast_frames_list:
            for k in range(24):
                f = cast + 15 + k * 15
                if f >= frames:
                    break
                mult = talent_mult if boss_ratio(cum) < threshold else 1.0
                base = body_atk
                if buff_active(f):
                    base *= 1.0 + kill_buff / 100.0
                dmg = max(0.05 * base * 1.6 * mult, base * 1.6 * mult * arts_mult)
                s2_hits[f] += dmg
                cum += dmg

    if args.skill == "s3":
        s3 = next(s for s in op["skills"] if s["id"] == "s3")
        cost, initial = float(s3.get("sp_cost", 16)), float(s3.get("initial_sp", 5))
        cast_list = auto_frames(cost, initial, s3_aoe_count * aoe_gap_frames, sp_block_frames) if auto_cast else (list(explicit_casts) if explicit_casts else [round(((cost - initial) / 1.0) * FPS)])
        # S3: each cast = N × 800% AoE, spaced by effective attack interval.
        for cast in cast_list:
            for k in range(s3_aoe_count):
                f = cast + k * aoe_gap_frames
                if f >= frames:
                    break
                mult = talent_mult if boss_ratio(cum) < threshold else 1.0
                dmg = max(0.05 * atk_at(f, body_atk) * 8.0 * mult, atk_at(f, body_atk) * 8.0 * mult * arts_mult)
                s3_aoe[f] += dmg
                cum += dmg

        ns = special_interval
        while ns < special_death and ns < frames:
            mult = talent_mult if boss_ratio(cum) < threshold else 1.0
            dmg = max(0.05 * special_atk * mult, special_atk * mult * arts_mult)
            sp_hits[ns] += dmg
            cum += dmg
            ns += special_interval
        t = max(0, first_skill_frame)
        while t < special_death and t < frames:
            if ((t - first_skill_frame) % skill_recharge_frames) < skill_active_frames:
                mult = talent_mult if boss_ratio(cum) < threshold else 1.0
                dmg = max(0.05 * special_atk * 1.2 * mult, special_atk * 1.2 * mult * arts_mult)
                skill_hits[t] += dmg
                cum += dmg
            t += FPS

    # Independent normal servants (up to 3 configurable minions).
    s3_removal_frames = list(cast_frames_list) if args.skill == "s3" else []
    for spec in minion_specs:
        if not spec.get("enabled"):
            continue
        lv = 2 if int(spec.get("level", 1)) >= 2 else 1
        spawn = parse_frame_text(str(spec.get("spawn", "0s0f")))
        end = parse_frame_text(str(spec.get("end", f"{int(args.duration)}s0f")))
        remove = min((c for c in s3_removal_frames if c >= spawn), default=None)
        if remove is not None:
            end = min(end, remove)
        end = min(end, frames)
        atk = base_atk * lv
        f = spawn + hit_delay
        while f < end and f < frames:
            start = f - hit_delay
            if remove is not None and start < remove < f:
                # S3 cast interrupted this servant's last windup.
                break
            if not sleep_active(f):
                mult = talent_mult if boss_ratio(cum) < threshold else 1.0
                dmg = max(0.05 * atk * mult, atk * mult * arts_mult)
                minion_hits[f] += dmg
                cum += dmg
            f += 54

    body_curve = np.cumsum(body)
    special_curve = np.cumsum(sp_hits)
    special_skill_curve = np.cumsum(skill_hits)
    s1_curve = np.cumsum(s1_burst)
    s2_curve = np.cumsum(s2_hits)
    s3_curve = np.cumsum(s3_aoe)
    minion_curve = np.cumsum(minion_hits)
    source_curves = {
        "body": body_curve,
        "special": special_curve,
        "special_skill": special_skill_curve,
        "s1": s1_curve,
        "s2": s2_curve,
        "s3": s3_curve,
        "minions": minion_curve,
    }
    raw_total = sum(source_curves.values())
    death_frame_idx: int | None = None
    if raw_total[-1] >= boss_hp:
        death_frame_idx = int(np.argmax(raw_total >= boss_hp))
        before = float(raw_total[death_frame_idx - 1]) if death_frame_idx > 0 else 0.0
        increments = 0.0
        for c in source_curves.values():
            prev = float(c[death_frame_idx - 1]) if death_frame_idx > 0 else 0.0
            increments += float(c[death_frame_idx] - prev)
        scale = (boss_hp - before) / increments if increments > 0 else 0.0
        for c in source_curves.values():
            prev = float(c[death_frame_idx - 1]) if death_frame_idx > 0 else 0.0
            capped = prev + (float(c[death_frame_idx]) - prev) * scale
            c[death_frame_idx] = capped
            c[death_frame_idx + 1:] = capped
    total_curve = sum(source_curves.values())

    hit_frames = sorted({
        f for f in range(frames)
        if body[f] + sp_hits[f] + skill_hits[f] + s1_burst[f] + s2_hits[f] + s3_aoe[f] + minion_hits[f] > 0
    })
    if death_frame_idx is not None:
        hit_frames = [f for f in hit_frames if f <= death_frame_idx]
    matrix_total = np.tile(total_curve, (runs, 1)).T
    arts_matrix = matrix_total.copy()
    zero = np.zeros((frames, runs), dtype=float)
    totals = np.full(runs, float(total_curve[-1]))

    return {
        "times": times,
        "matrix_total": matrix_total,
        "matrix_single": matrix_total,
        "matrix_elemental": zero.copy(),
        "matrix_total_by_type": {"physical": zero.copy(), "arts": arts_matrix, "true": zero.copy(), "elemental": zero.copy()},
        "matrix_single_by_type": {"physical": zero.copy(), "arts": arts_matrix, "true": zero.copy(), "elemental": zero.copy()},
        "matrix_body": np.tile(body_curve, (runs, 1)).T,
        "matrix_special": np.tile(special_curve, (runs, 1)).T,
        "matrix_special_skill": np.tile(special_skill_curve, (runs, 1)).T,
        "matrix_s1": np.tile(s1_curve, (runs, 1)).T,
        "matrix_s2": np.tile(s2_curve, (runs, 1)).T,
        "matrix_s3": np.tile(s3_curve, (runs, 1)).T,
        "matrix_minions": np.tile(minion_curve, (runs, 1)).T,
        "totals": totals,
        "elemental_totals": np.zeros(runs, dtype=float),
        "type_totals": {"physical": np.zeros(runs), "arts": totals, "true": np.zeros(runs), "elemental": np.zeros(runs)},
        "damage_by_type": {"arts": float(total_curve[-1])},
        "runs": runs,
        "operator": "deathmau5",
        "skill": args.skill,
        "duration": args.duration,
        "casts": [
            {"frame": int(f), "time": f / FPS, "status": "ok",
             "reason": "auto" if auto_cast else "manual"}
            for f in sorted(set(cast_frames_list))
        ],
        "skill_intervals": [],
        "damage_frames": hit_frames,
        "minion_lines": minion_lines,
        "kill_buff_regions": kill_buff_regions,
        "enemy_dead": death_frame_idx is not None,
        "death_frame": death_frame_idx,
        "sleep_regions": sleep_regions,
    }


def _marcille_s3(data: dict, args, runs: int) -> dict:
    op = next(o for o in data["operators"] if o["id"] == "marcille")
    frames = int(round(args.duration * FPS))
    times = np.array([f / FPS for f in range(frames)], dtype=float)

    phases = op["progression"]["phases"]
    phase = next(p for p in phases if int(p["elite"]) == int(args.elite))
    fr = phase["frames"]
    lv = min(int(fr[-1]["level"]), max(int(fr[0]["level"]), int(args.level)))
    t = (lv - int(fr[0]["level"])) / max(1, int(fr[-1]["level"]) - int(fr[0]["level"]))
    base_atk = float(fr[0]["atk"]) + (float(fr[-1]["atk"]) - float(fr[0]["atk"])) * t
    potential = sum(
        float(r.get("atk", 0)) for r in op["progression"].get("potential_ranks", [])
        if int(r.get("rank", 0)) <= int(args.potential) - 1
    )
    trust = float(op["progression"].get("trust_atk_max", 0)) * min(100, int(args.trust)) / 100.0
    panel = base_atk + potential + trust
    module_atk = 0.0
    module_as = 0.0
    module_initial = 25.0
    if args.module and args.module != "none":
        module_id, stage = args.module[:-1], int(args.module[-1])
        for mod in op.get("modules", []):
            if mod.get("id") == module_id:
                for lv in mod.get("levels", []):
                    if int(lv.get("stage", 0)) == stage:
                        module_atk = float(lv.get("atk", 0))
                        module_as = float(lv.get("attack_speed", 0))
                        module_initial = float(lv.get("talent_initial_sp", 25))
    panel += module_atk

    mana = min(80.0, float(getattr(args, "marcus_mana", 76)) + (module_initial - 25.0))
    first = int(round(float(getattr(args, "marcus_first", 6.0)) * FPS))
    manual_casts = int(getattr(args, "marcus_manual_casts", 0))
    close_off = float(getattr(args, "marcus_close_offset", 10.0))
    post = int(round(float(getattr(args, "marcus_post_lock", 5.0)) * FPS))
    cost = 10.0
    blast_mult = 3.4
    arts = (100.0 - max(0.0, min(100.0, float(args.res)))) / 100.0

    body = np.zeros(frames, dtype=float)
    s3 = np.zeros(frames, dtype=float)
    skill_windows: list[tuple[int, int]] = []
    casts: list[dict] = []
    blast_times: list[int] = []

    t0 = first
    cast_index = 0
    while mana + 1e-9 >= cost and t0 < frames and cast_index < 30:
        skill_start = t0
        if cast_index < manual_casts:
            close = max(t0 + 5 * FPS, min(t0 + int(close_off * FPS), t0 + 15 * FPS))
            blast_times.append(close)
            mana -= cost
            end = close + post
            casts.append({"frame": skill_start, "time": skill_start / FPS,
                          "status": "ok", "reason": "manual"})
        else:
            start = t0 + 15 * FPS
            n = int(mana // cost)
            for i in range(n):
                blast_times.append(start + round(i * 0.45 * FPS))
            mana -= n * cost
            end = (blast_times[-1] if blast_times else start) + post
            casts.append({"frame": skill_start, "time": skill_start / FPS,
                          "status": "ok", "reason": "auto"})
        skill_windows.append((skill_start, end))
        t0 = end
        cast_index += 1

    for f in blast_times:
        if 0 <= f < frames:
            buff = 1.2 if mana > 0 else 1.0
            s3[f] += panel * buff * blast_mult * arts

    interval = round(
        float(op["attributes"]["base_attack_interval"]) * FPS
        * 100.0 / (100.0 + module_as)
    )
    hit_delay = 20
    nf = hit_delay
    while nf < frames:
        in_skill = any(a <= nf < b for a, b in skill_windows)
        if not in_skill:
            buff = 1.2 if mana > 0 else 1.0
            body[nf] += panel * buff * arts
        nf += interval

    body_curve = np.cumsum(body)
    s3_curve = np.cumsum(s3)
    total_curve = body_curve + s3_curve
    zero = np.zeros(frames, dtype=float)
    hit_frames = [f for f in range(frames) if body[f] + s3[f] > 0]
    return {
        "times": times,
        "matrix_total": np.tile(total_curve, (runs, 1)).T,
        "matrix_single": np.tile(total_curve, (runs, 1)).T,
        "matrix_elemental": np.tile(zero, (runs, 1)).T,
        "matrix_total_by_type": {
            "physical": np.tile(zero, (runs, 1)).T,
            "arts": np.tile(total_curve, (runs, 1)).T,
            "true": np.tile(zero, (runs, 1)).T,
            "elemental": np.tile(zero, (runs, 1)).T,
        },
        "matrix_single_by_type": {
            "physical": np.tile(zero, (runs, 1)).T,
            "arts": np.tile(total_curve, (runs, 1)).T,
            "true": np.tile(zero, (runs, 1)).T,
            "elemental": np.tile(zero, (runs, 1)).T,
        },
        "matrix_body": np.tile(body_curve, (runs, 1)).T,
        "matrix_s3": np.tile(s3_curve, (runs, 1)).T,
        "matrix_s1": np.tile(zero, (runs, 1)).T,
        "matrix_s2": np.tile(zero, (runs, 1)).T,
        "matrix_minions": np.tile(zero, (runs, 1)).T,
        "totals": [float(total_curve[-1]) for _ in range(runs)],
        "elemental_totals": np.zeros(runs),
        "type_totals": {"physical": np.zeros(runs), "arts": np.full(runs, float(total_curve[-1])),
                        "true": np.zeros(runs), "elemental": np.zeros(runs)},
        "damage_by_type": {"arts": float(total_curve[-1])},
        "runs": runs,
        "operator": "marcille",
        "skill": "s3",
        "duration": args.duration,
        "casts": casts,
        "skill_intervals": skill_windows,
        "damage_frames": hit_frames,
        "mana_left": mana,
    }


@st.cache_data(show_spinner=False)
def run_simulation(
    operator: str,
    skill: str,
    elite: int,
    level: int,
    potential: int,
    trust: float,
    module: str,
    defense: float,
    res: float,
    hp: float,
    move_speed: float,
    damage_reduction: float,
    shield: float,
    dodge: float,
    dummies: int,
    duration: float,
    cast_frames: tuple[int, ...] = (),
    deploy_frame: int = 0,
    warm_start: bool = False,
    runs: int = RUNS,
    dm_config: dict | None = None,
    cache_version: int = CACHE_VERSION,
    immunities: tuple[str, ...] = (),
    block_windows: str = "",
    auto_cast: bool = False,
    enemy_type: str = "ground",
    enemy_weight: int = 1,
    float_immune: bool = False,
    float_windows: str = "",
    xielv_tools: list | None = None,
    aphrisa_repeater: bool = True,
    random_hit_pct: float = 100.0,
) -> dict:
    args = make_args(
        operator, skill, elite, level, potential, trust, module,
        defense, res, hp, move_speed, damage_reduction, shield, dodge,
        dummies, duration, cast_frames, deploy_frame, warm_start,
        dm_config=dm_config,
        immunities=immunities,
        block_windows=block_windows,
        auto_cast=auto_cast,
        enemy_type=enemy_type,
        enemy_weight=enemy_weight,
        float_immune=float_immune,
        float_windows=float_windows,
        xielv_tools=xielv_tools or [],
        aphrisa_repeater=aphrisa_repeater,
        random_hit_pct=random_hit_pct,
    )
    if operator == "deathmau5":
        return _deathmau5_v2(DATA, args, runs)
    if operator == "marcille" and skill == "s3":
        return _marcille_s3(DATA, args, runs)

    total_curves: list[np.ndarray] = []
    single_curves: list[np.ndarray] = []
    elemental_curves: list[np.ndarray] = []
    totals: list[float] = []
    elemental_totals: list[float] = []
    times: np.ndarray | None = None
    casts: list[dict] = []
    skill_intervals: list[tuple[int, int]] = []
    damage_frames: list[int] = []
    damage_by_type: dict[str, float] = {}
    sp_flat_runs: list[float] = []
    sp_random_runs: list[float] = []
    sp_total_runs: list[float] = []
    sp_first: dict[str, float] = {}
    float_regions: list[tuple[int, int, int]] = []
    cold_regions: list[tuple[int, int]] = []
    type_series: dict[str, list[float]] = {
        "physical": [], "arts": [], "true": [], "elemental": [],
    }
    total_type_curves: dict[str, list[np.ndarray]] = {k: [] for k in type_series}
    single_type_curves: dict[str, list[np.ndarray]] = {k: [] for k in type_series}

    if operator == "eyjafjalla":
        # Deterministic: one timeline is enough; duplicate for a stable UI.
        sim, summary = simulate_once(DATA, args, rng=None, record_history=True)
        total_curve = np.array([p[2] for p in sim.history], dtype=float)
        single_curve = single_enemy_curve(sim, len(total_curve))
        times = np.array([p[1] for p in sim.history], dtype=float)
        elem_curve = elemental_burst_curve(sim, len(total_curve))
        total_curves = [total_curve for _ in range(runs)]
        single_curves = [single_curve for _ in range(runs)]
        elemental_curves = [elem_curve for _ in range(runs)]
        totals = [float(summary["total_damage"]) for _ in range(runs)]
        elemental_totals = [float(summary.get("elemental_burst_damage", 0.0)) for _ in range(runs)]
        casts = summary.get("casts", [])
        skill_intervals = summary.get("skill_intervals", [])
        damage_frames = summary.get("damage_frames", [])
        damage_by_type = summary.get("damage_by_type", {})
        for key in type_series:
            type_series[key] = [float(damage_by_type.get(key, 0.0)) for _ in range(runs)]
        tcurves = type_curves(sim, len(total_curve))
        scurves = type_curves(sim, len(total_curve), target_id=0)
        for key in type_series:
            total_type_curves[key] = [tcurves[key] for _ in range(runs)]
            single_type_curves[key] = [scurves[key] for _ in range(runs)]
    else:
        for i in range(runs):
            sim, summary = simulate_once(
                DATA, args, rng=random.Random(SEED + i), record_history=True
            )
            if times is None:
                times = np.array([p[1] for p in sim.history], dtype=float)
            if i == 0:
                casts = summary.get("casts", [])
                skill_intervals = summary.get("skill_intervals", [])
                damage_frames = summary.get("damage_frames", [])
                damage_by_type = summary.get("damage_by_type", {})
                float_regions = summary.get("float_regions", [])
                cold_regions = summary.get("cold_regions", [])
            op_summary = (summary.get("operators") or [{}])[0]
            if i == 0:
                sp_first = {
                    "flat": float(op_summary.get("extra_sp_flat_procs", 0)),
                    "random": float(op_summary.get("extra_sp_random_procs", 0)),
                    "total": float(op_summary.get("extra_sp_total", 0)),
                }
            sp_flat_runs.append(float(op_summary.get("extra_sp_flat_procs", 0)))
            sp_random_runs.append(float(op_summary.get("extra_sp_random_procs", 0)))
            sp_total_runs.append(float(op_summary.get("extra_sp_total", 0)))
            for key in type_series:
                type_series[key].append(float(summary.get("damage_by_type", {}).get(key, 0.0)))
            tcurves = type_curves(sim, len(sim.history))
            scurves = type_curves(sim, len(sim.history), target_id=0)
            for key in type_series:
                total_type_curves[key].append(tcurves[key])
                single_type_curves[key].append(scurves[key])
            total_curves.append(np.array([p[2] for p in sim.history], dtype=float))
            single_curves.append(single_enemy_curve(sim, len(sim.history)))
            elemental_curves.append(elemental_burst_curve(sim, len(sim.history)))
            totals.append(float(summary["total_damage"]))
            elemental_totals.append(float(summary.get("elemental_burst_damage", 0.0)))

    frames = min(len(c) for c in total_curves)
    matrix_total = np.vstack([c[:frames] for c in total_curves]).T
    matrix_single = np.vstack([c[:frames] for c in single_curves]).T
    matrix_elemental = np.vstack([c[:frames] for c in elemental_curves]).T
    matrix_total_by_type = {
        k: np.vstack([c[:frames] for c in v]).T for k, v in total_type_curves.items()
    }
    matrix_single_by_type = {
        k: np.vstack([c[:frames] for c in v]).T for k, v in single_type_curves.items()
    }
    return {
        "times": times[:frames] if times is not None else np.arange(frames) / FPS,
        "matrix_total": matrix_total,
        "matrix_single": matrix_single,
        "matrix_elemental": matrix_elemental,
        "matrix_total_by_type": matrix_total_by_type,
        "matrix_single_by_type": matrix_single_by_type,
        "totals": np.asarray(totals, dtype=float),
        "elemental_totals": np.asarray(elemental_totals, dtype=float),
        "damage_by_type": damage_by_type,
        "type_totals": {k: np.asarray(v, dtype=float) for k, v in type_series.items()},
        "runs": runs,
        "operator": operator,
        "skill": skill,
        "duration": duration,
        "casts": casts,
        "skill_intervals": skill_intervals,
        "damage_frames": damage_frames,
        "sp_flat_avg": float(np.mean(sp_flat_runs)) if sp_flat_runs else 0.0,
        "sp_random_avg": float(np.mean(sp_random_runs)) if sp_random_runs else 0.0,
        "sp_total_avg": float(np.mean(sp_total_runs)) if sp_total_runs else 0.0,
        "sp_first": sp_first,
        "float_regions": float_regions,
        "cold_regions": cold_regions,
    }


def format_frame(frame: int) -> str:
    """Global frame formatter: 297 -> '9s27f'."""
    frame = int(frame)
    sec, rem = divmod(frame, FPS)
    return f"{sec}s{rem}f"


def parse_frame_text(text: str) -> int:
    """Parse '9s27f', '20s', '297' or '9.9' into a frame count."""
    text = str(text).strip()
    m = re.match(r"(\d+(?:\.\d+)?)s(?:(\d+)f)?$", text)
    if m:
        return int(round(float(m.group(1)) * FPS)) + int(m.group(2) or 0)
    try:
        return int(round(float(text) * FPS))
    except ValueError:
        return 0


def fmt_time(t: float) -> str:
    """Seconds -> frame label, using the same global formatter."""
    return format_frame(int(round(float(t) * FPS)))


def fmt(value: float) -> str:
    return f"{value:,.0f}"


def compact_metric(label: str, value: str) -> None:
    st.markdown(
        f'<div class="compact-card"><div class="compact-label">{label}</div>'
        f'<div class="compact-value">{value}</div></div>',
        unsafe_allow_html=True,
    )


def stat_card(label: str, value: str, style: str = "global") -> None:
    st.markdown(
        f'<div class="{style}-card"><div class="stat-label">{label}</div>'
        f'<div class="stat-value">{value}</div></div>',
        unsafe_allow_html=True,
    )


def tick_values(times: np.ndarray) -> tuple[list[float], list[str]]:
    max_t = float(times[-1]) if len(times) else 0.0
    if max_t >= 180:
        step = 30.0
    elif max_t >= 90:
        step = 10.0
    elif max_t >= 40:
        step = 5.0
    else:
        step = 2.0
    vals = list(np.arange(0.0, max_t + 1e-9, step))
    if not vals or vals[-1] < max_t - 0.05:
        vals.append(max_t)
    return vals, [fmt_time(v) for v in vals]


def first_ready_seconds(skill: dict, deploy_time: float, warm_start: bool) -> float:
    if warm_start:
        return 0.0
    cost = float(skill.get("sp_cost", 0.0))
    initial = float(skill.get("initial_sp", 0.0))
    regen = max(0.001, float(skill.get("sp_regen_per_sec", 1.0)))
    return deploy_time + max(0.0, (cost - initial) / regen)


def default_cast_frames(
    skill: dict,
    duration: float,
    deploy_time: float,
    warm_start: bool,
) -> list[int]:
    if skill.get("sp_trigger") != "manual":
        return []
    t = first_ready_seconds(skill, deploy_time, warm_start)
    cost = float(skill.get("sp_cost", 0.0))
    skill_duration = float(skill.get("duration") or 0.0)
    block_seconds = float(skill.get("sp_block_seconds", 0.0))
    frames: list[int] = []
    while t <= duration + 1e-9 and len(frames) < 8:
        frames.append(int(round(t * FPS)))
        t += skill_duration + cost + block_seconds
    return frames


st.set_page_config(
    page_title="Arknights Probability Lab",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 2.2rem; padding-bottom: 0.4rem; }
    h1 { font-size: 1.75rem !important; margin: 0 0 0.15rem 0 !important; }
    h3 { font-size: 1.2rem !important; margin: 0.1rem 0 0.2rem 0 !important; }
    h5 { font-size: 0.95rem !important; margin: 0.1rem 0 0.15rem 0 !important; }
    [data-testid="stSidebar"] h1 {
        font-size: 1.3rem !important;
        line-height: 1.2 !important;
        margin-bottom: 0.4rem !important;
    }
    [data-testid="stSidebar"] [data-testid="stSlider"] {
        padding-top: 0 !important;
        padding-bottom: 0 !important;
    }
    [data-testid="stMetricValue"] { font-size: 1.25rem; }
    .small-note { color: #8b96a8; font-size: 0.82rem; }
    .global-card {
        background: #152033;
        border: 1px solid #263a55;
        border-radius: 8px;
        padding: 7px 10px;
        min-height: 52px;
        color: #f8fafc;
    }
    .global-card .stat-label { color: #aebdd1; font-size: 0.68rem; }
    .global-card .stat-value { color: #ffffff; font-size: 1.04rem; font-weight: 700; }
    .interval-card {
        background: #f8fafc;
        border: 1px solid #d7e0ec;
        border-radius: 8px;
        padding: 7px 9px;
        min-height: 52px;
        color: #111827;
    }
    .interval-card .stat-label { color: #64748b; font-size: 0.66rem; }
    .interval-card .stat-value { color: #111827; font-size: 0.98rem; font-weight: 700; }
    .compact-card {
        background: rgba(86,182,255,0.07);
        border: 1px solid rgba(86,182,255,0.18);
        border-radius: 8px;
        padding: 5px 8px;
        min-height: 48px;
    }
    .compact-label {
        color: var(--text-color, #31333F);
        opacity: 0.62;
        font-size: 0.68rem;
        line-height: 1.15;
    }
    .compact-value {
        color: var(--text-color, #31333F);
        font-size: 1.0rem;
        font-weight: 700;
        line-height: 1.3;
        margin-top: 1px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# sidebar
# ---------------------------------------------------------------------------
with st.sidebar:
    st.title("Arknights Probability Lab")
    catalog_by_id = {c["id"]: c for c in CATALOG}
    rarity_options = sorted({int(c["rarity"]) for c in CATALOG}, reverse=True)

    with st.expander("干员筛选", expanded=False):
        rarity_filter = st.multiselect(
            "星级",
            rarity_options,
            default=[6],
            key="filter_rarity",
        )
        rarity_set = set(rarity_filter) if rarity_filter else set(rarity_options)
        base_catalog = [c for c in CATALOG if int(c["rarity"]) in rarity_set]
        subclasses = sorted({c["subclass"] for c in base_catalog})
        subclass_options = ["全部"] + subclasses
        if st.session_state.get("filter_subclass") not in subclass_options:
            st.session_state["filter_subclass"] = "全部"
        subclass_filter = st.selectbox(
            "子职业",
            subclass_options,
            key="filter_subclass",
        )

    filtered = [
        c for c in base_catalog
        if subclass_filter == "全部" or c["subclass"] == subclass_filter
    ]
    if not filtered:
        st.warning("当前筛选条件下没有干员，已回退到全部术师。")
        filtered = list(CATALOG)
    st.caption(
        f"筛选：{('全部星级' if not rarity_filter else '/'.join(str(x) + '★' for x in sorted(rarity_set, reverse=True)))}"
        f" · {subclass_filter} · {len(filtered)} 位"
    )

    def _operator_label(cid: str) -> str:
        c = catalog_by_id[cid]
        return f"{c['rarity']}★ {c['name']} · {c['subclass']}"

    filtered_ids = [c["id"] for c in filtered]
    if st.session_state.get("selected_operator") not in filtered_ids:
        implemented_ids = [
            c["id"] for c in filtered
            if c["id"] in OPERATOR_DATA and c.get("implemented", False)
        ]
        st.session_state["selected_operator"] = (implemented_ids or filtered_ids)[0]
    operator = st.selectbox(
        "干员",
        filtered_ids,
        format_func=_operator_label,
        key="selected_operator",
    )

    if operator not in OPERATOR_DATA or not catalog_by_id[operator].get("implemented", False):
        st.warning("该干员已收录，但计算引擎尚未接入。")
        st.stop()

    skills = OPERATOR_DATA[operator]["skills"]
    skill_labels = {s["id"]: f"{s['id'].upper()} · {s['name']}" for s in skills}
    default_skill_index = next(
        (i for i, s in enumerate(skills) if s["id"] == "s3"), 0
    )
    skill_key = f"skill_{operator}"
    skill_ids = list(skill_labels.keys())
    if st.session_state.get(skill_key) not in skill_ids:
        st.session_state[skill_key] = skill_ids[default_skill_index]
    skill_id = st.selectbox(
        "技能",
        skill_ids,
        format_func=lambda sid: skill_labels[sid],
        key=skill_key,
    )
    current_skill = next(s for s in skills if s["id"] == skill_id)
    duration_text = f"{current_skill.get('duration')}s" if current_skill.get("duration") else "∞"
    trigger_label = "自动触发" if current_skill.get("sp_trigger") == "auto" else "手动触发"
    st.caption(f"持续 {duration_text} · SP {current_skill.get('initial_sp')}/{current_skill.get('sp_cost')} · {trigger_label}")
    auto_cast = st.checkbox("自动排轴（SP 满即释放）", value=False)
    aphrisa_repeater = True
    random_hit_pct = 100.0
    if operator == "aphrisa":
        aphrisa_repeater = st.checkbox("中继器在场（攻击力 +25%）", value=True)
    if operator == "kalt":
        random_hit_pct = float(st.slider("冰凌等效命中率 %", 0, 100, 100, step=1))
    xielv_tools: list[dict] = []
    if operator == "xielv":
        with st.expander("协律音爆工具人", expanded=True):
            for i in (1, 2):
                st.markdown(f"**工具人 {i}**")
                enabled = st.checkbox("启用", value=(i == 1), key=f"xielv_tool{i}_on")
                start_txt = st.text_input("出现时间", "0s0f", key=f"xielv_tool{i}_start")
                end_txt = st.text_input("消失时间", "60s0f", key=f"xielv_tool{i}_end")
                cover = st.checkbox("覆盖 Boss", value=True, key=f"xielv_tool{i}_cover")
                xielv_tools.append({
                    "enabled": enabled,
                    "start": parse_frame_text(start_txt),
                    "end": parse_frame_text(end_txt),
                    "cover_boss": cover,
                })
    if operator == "deathmau5" and skill_id == "s3":
        st.info("死芒 S3 采用 v2 参数模型：大兵等级/技力、阻挡区间、击杀增益、退场次数可在「死芒参数」中配置。")

    with st.expander("面板 / 模组", expanded=False):
        phases = OPERATOR_DATA[operator]["progression"]["phases"]
        elite_options = sorted([int(p["elite"]) for p in phases], reverse=True)
        elite_key = f"elite_{operator}"
        if st.session_state.get(elite_key) not in elite_options:
            st.session_state[elite_key] = elite_options[0]
        elite = st.selectbox(
            "精英阶段", elite_options,
            format_func=lambda x: f"E{x}", key=elite_key,
        )
        phase = next(p for p in phases if int(p["elite"]) == int(elite))
        max_level = int(phase["frames"][-1]["level"])
        level_key = f"level_{operator}"
        if level_key not in st.session_state:
            st.session_state[level_key] = max_level
        elif not (1 <= int(st.session_state[level_key]) <= max_level):
            st.session_state[level_key] = max_level
        level = st.number_input(
            "等级",
            min_value=1,
            max_value=max_level,
            step=1,
            key=level_key,
            help=f"当前精英阶段等级上限：{max_level}",
        )
        potential = st.slider("潜能", 1, 6, 6)
        trust = st.slider("信赖 %", 0, 100, 100, step=1)

        module_options = ["none"]
        for module in OPERATOR_DATA[operator].get("modules", []):
            for lv in module.get("levels", []):
                module_options.append(f"{module['id']}{lv['stage']}")
        module_key = f"module_{operator}"
        has_modules = len(module_options) > 1
        default_module = "none"
        if has_modules:
            last_module = OPERATOR_DATA[operator]["modules"][-1]
            last_stage = max(int(lv["stage"]) for lv in last_module.get("levels", []))
            default_module = f"{last_module['id']}{last_stage}"
        if st.session_state.get(module_key) not in module_options:
            st.session_state[module_key] = default_module
        can_equip_module = (
            has_modules and int(elite) >= 2 and int(level) >= 60 and int(trust) >= 100
        )
        if not can_equip_module:
            if st.session_state.get(module_key) != "none":
                st.session_state[module_key] = "none"
            if has_modules:
                st.warning("无法装备模组：需要精二 60 级且信赖 100。")
        module = st.selectbox(
            "模组",
            module_options,
            key=module_key,
            disabled=not can_equip_module,
        )

    duration = st.slider("模拟时长 (s)", 10, 300, 90, step=10)
    total_frames = int(round(duration * FPS))

    deploy_mode = st.radio(
        "部署状态",
        ["冷启动", "暖机"],
        horizontal=True,
        help="冷启动从部署帧开始计算 SP；暖机初始 SP 已满，可随时开技能。",
    )
    if deploy_mode == "暖机":
        warm_start = True
        deploy_time = 0.0
        deploy_frame = 0
    else:
        warm_start = False
        deploy_time = st.number_input(
            "部署时间 (s)",
            min_value=0.0,
            max_value=300.0,
            value=0.0,
            step=1.0 / FPS,
            format="%.2f",
        )
        deploy_time = min(float(deploy_time), float(duration))
        deploy_frame = int(round(deploy_time * FPS))

    if current_skill.get("sp_trigger") == "auto":
        st.info("该技能为自动触发；SP 满时自动开启，排轴滑块不生效。")
        cast_frames: tuple[int, ...] = ()
    else:
        st.markdown("**技能释放时间轴（帧级滑块）**")
        if st.session_state.get("cast_notice"):
            st.error(st.session_state["cast_notice"])

        first_ready_frame = int(round(
            first_ready_seconds(current_skill, deploy_time, warm_start) * FPS
        ))
        default_frames = default_cast_frames(
            current_skill, float(duration), deploy_time, warm_start
        )
        skill_duration_frames = int(round(float(current_skill.get("duration") or 0.0) * FPS))
        cooldown_frames = int(round(
            float(current_skill.get("sp_cost", 0.0))
            / max(0.001, float(current_skill.get("sp_regen_per_sec", 1.0)))
            * FPS
        ))

        if not default_frames:
            st.warning("当前时长内无法攒满 SP，没有可用的技能释放窗口。")
            cast_frames = ()
        else:
            selected_frames: list[int] = []
            previous = deploy_frame
            slot_cols = st.columns(2)
            n_slots = min(8, len(default_frames))
            split_at = (n_slots + 1) // 2
            pending_cast = st.session_state.pop("pending_cast", None)
            for i in range(n_slots):
                # First slot allows an invalid drag so we can demonstrate the
                # SP rollback; later slots are hard-locked to the CD window.
                min_frame = (
                    deploy_frame
                    if i == 0
                    else previous + skill_duration_frames + cooldown_frames
                )
                if min_frame >= total_frames:
                    break
                required_min = first_ready_frame if i == 0 else min_frame
                slot_key = (
                    f"cast_slot_{operator}_{skill_id}_{duration}_{deploy_frame}_"
                    f"{int(warm_start)}_{i}"
                )
                legal_key = f"{slot_key}_legal"
                jump_key = f"{slot_key}_jump"
                default_frame = min(max(default_frames[i], min_frame), total_frames)
                if slot_key not in st.session_state:
                    st.session_state[slot_key] = int(default_frame)
                if pending_cast is not None and pending_cast[0] == slot_key:
                    st.session_state[slot_key] = int(pending_cast[1])
                if st.session_state[slot_key] < min_frame:
                    st.session_state[slot_key] = int(min_frame)
                if st.session_state[slot_key] > total_frames:
                    st.session_state[slot_key] = int(total_frames)
                st.session_state[jump_key] = int(st.session_state[slot_key])
                if (
                    legal_key not in st.session_state
                    or st.session_state[legal_key] < min_frame
                ):
                    st.session_state[legal_key] = int(st.session_state[slot_key])

                def _on_slot_change(
                    *,
                    slot_key: str = slot_key,
                    legal_key: str = legal_key,
                    required_min: int = required_min,
                ) -> None:
                    attempted = int(st.session_state[slot_key])
                    if attempted < required_min:
                        fallback = int(st.session_state.get(legal_key, required_min))
                        st.session_state["pending_cast"] = (slot_key, fallback)
                        st.session_state["cast_notice"] = (
                            f"{format_frame(attempted)} SP 不足，已回弹到 "
                            f"{format_frame(fallback)}（需要 {format_frame(required_min)}）"
                        )
                    else:
                        st.session_state[legal_key] = attempted
                        st.session_state["pending_cast"] = (slot_key, attempted)
                        st.session_state["cast_notice"] = ""

                def _on_jump(
                    *,
                    slot_key: str = slot_key,
                    jump_key: str = jump_key,
                    min_frame: int = int(min_frame),
                    max_frame: int = int(total_frames),
                ) -> None:
                    value = max(min_frame, min(int(st.session_state[jump_key]), max_frame))
                    st.session_state["pending_cast"] = (slot_key, value)

                col = slot_cols[0] if i < split_at else slot_cols[1]
                col.number_input(
                    "跳转帧",
                    min_value=int(min_frame),
                    max_value=int(total_frames),
                    step=1,
                    key=jump_key,
                    on_change=_on_jump,
                )
                frame = col.slider(
                    f"{i + 1}: {format_frame(st.session_state[slot_key])}",
                    min_value=int(min_frame),
                    max_value=int(total_frames),
                    step=1,
                    key=slot_key,
                    on_change=_on_slot_change,
                )
                selected_frames.append(int(frame))
                previous = int(frame)
                if previous >= total_frames:
                    break
            cast_frames = tuple(selected_frames)
            if not selected_frames:
                st.warning("当前时长内没有足够的技能释放窗口。")
            elif len(selected_frames) < min(8, len(default_frames)):
                st.caption(
                    f"受当前时长 / SP 冷却限制，最多只能排 {len(selected_frames)} 次技能。"
                )

    dm_config: dict = {}
    if operator == "marcille" and skill_id == "s3":
        with st.expander("玛露西尔 S3 参数", expanded=True):
            dm_config["marcus_mana"] = st.slider("初始魔力", 0, 80, 76)
            dm_config["marcus_first"] = st.number_input("首次开启时间 (s)", 0.0, 300.0, 6.0, step=0.5)
            dm_config["marcus_manual_casts"] = st.slider("前几次手动关闭", 0, 10, 0)
            dm_config["marcus_close_offset"] = st.slider(
                "手动关闭时间（相对开启，s）", 5.0, 15.0, 10.0, step=0.5
            )
            dm_config["marcus_post_lock"] = st.slider("后摇/冷却 (s)", 0.0, 20.0, 5.0, step=0.5)
            max_cast = int(dm_config["marcus_mana"] // 10)
            st.caption(
                f"最多完整释放 {max_cast} 次，剩余魔力 "
                f"{int(dm_config['marcus_mana']) % 10}；每次 10 魔力。"
            )
    if operator == "deathmau5":
        with st.expander("死芒参数", expanded=True):
            buff_allowed = str(module) in ("X2", "X3")
            buff_key = "dm_buff_enabled"
            last_module = st.session_state.get("dm_last_module")
            if buff_key not in st.session_state:
                st.session_state[buff_key] = buff_allowed
            if last_module != module:
                # Entering X2/X3 auto-enables; leaving them force-disables.
                if buff_allowed:
                    st.session_state[buff_key] = True
                elif st.session_state.get(buff_key):
                    st.session_state[buff_key] = False
                    st.warning(
                        "击杀增益是 X2/X3 模组效果；当前模组不提供该效果，增益不会生效。"
                    )
                st.session_state["dm_last_module"] = module
            dm_config["buff_enabled"] = st.checkbox(
                "启用击杀增益",
                key=buff_key,
                disabled=not buff_allowed,
            )
            if not buff_allowed:
                st.caption("击杀增益需要 X2/X3 模组；X1 只有属性加成，没有击杀增益。")
            dm_config["buff_times"] = st.text_input(
                "击杀增益触发时间（秒+帧，逗号分隔，最多12个）",
                value="8s23f",
                help="每次触发使 X2 +15% / X3 +25% 攻击力，持续10s；不叠加，只刷新/延长。",
            )
            minion_cfgs = []
            for mi in (1, 2, 3):
                with st.expander(f"小兵 {mi}", expanded=False):
                    enabled = st.checkbox("启用", value=False, key=f"dm_minion{mi}_on")
                    level = st.radio("等级", [1, 2], horizontal=True, key=f"dm_minion{mi}_lv")
                    spawn_txt = st.text_input("出现时间", "0s0f", key=f"dm_minion{mi}_spawn")
                    end_txt = st.text_input("消失时间", f"{int(duration)}s0f", key=f"dm_minion{mi}_end")
                    minion_cfgs.append({
                        "enabled": enabled,
                        "level": level,
                        "spawn": spawn_txt,
                        "end": end_txt,
                    })
            dm_config["minions"] = minion_cfgs
            if skill_id == "s1":
                dm_config["s1_bursts"] = st.slider("S1 爆炸次数", 0, 6, 3)
                st.caption("S1 固定 2s 阻回 + 13s SP → 约 15s 一次")
            if skill_id == "s3":
                dm_config["special_level"] = st.slider("大兵等级", 0, 6, 0)
                dm_config["special_sp"] = st.slider("大兵初始技力", 0, 15, 15)
                dm_config["s3_aoe_count"] = st.slider("S3 爆发段数", 1, 4, 3)
                dm_config["as_pct"] = st.slider("攻击速度 %", 50, 300, 100, step=1)
                _eff = max(1, round(48 * 100 / int(dm_config["as_pct"])))
                st.caption(
                    f"有效攻击间隔 {_eff} 帧 · 推定阻回 "
                    f"{format_frame(_eff * int(dm_config['s3_aoe_count']))}"
                )
                dm_config["servant_hits"] = st.number_input("大兵可承受攻击次数（0=不死亡）", 0, 100, 0, step=1)
                dm_config["boss_attack_interval"] = st.number_input("Boss 攻击间隔 (s)", 0.1, 10.0, 2.0, step=0.1)

    st.subheader("敌人 / 木桩")
    if operator == "deathmau5" and skill_id == "s3":
        dummies = 1
        st.caption("死芒 S3 当前锁定为单体 Boss（1 个敌人）。")
    else:
        dummies = st.slider("独立木桩数量", 1, 5, 1)
    with st.expander("敌人高级属性", expanded=False):
        defense = st.number_input("防御力 DEF", min_value=0.0, value=500.0, step=10.0)
        res = st.number_input("法术抗性 RES", min_value=0.0, max_value=100.0, value=30.0, step=1.0)
        hp = st.number_input(
            "生命值 HP",
            min_value=1.0,
            value=1_000_000_000.0,
            step=100_000_000.0,
            format="%.0f",
            help="为了统计不被击杀截断，默认 1e9。",
        )
        move_speed = st.number_input("移动速度", min_value=0.0, value=0.5, step=0.1)
        damage_reduction = st.number_input("全类型减伤 %", min_value=0.0, max_value=95.0, value=0.0, step=1.0)
        shield = st.number_input("护盾值", min_value=0.0, value=0.0, step=100.0)
        dodge = st.number_input("闪避 %", min_value=0.0, max_value=100.0, value=0.0, step=1.0)
        immunities = st.multiselect(
            "敌人免疫效果",
            ["沉睡", "眩晕", "冻结", "沉默", "束缚", "减速", "不可阻挡"],
            default=[],
            help="当前引擎实际影响输出的：沉睡（S2）、不可阻挡（X 模组阻挡增伤）。",
        )
        block_windows_text = st.text_input(
            "敌人被阻挡区间",
            value="",
            placeholder="8s-12s23f,13s12f-20s2f",
            help="开始-结束，结束帧包含；逗号分隔多段。空=全程不阻挡。",
        )
        block_windows_text = str(block_windows_text)
        float_windows_text = st.text_input(
            "敌人浮空区间",
            value="",
            placeholder="8s-12s23f,13s12f-20s2f",
            help="用于多干员/手动测试：该区间内敌人视为浮空并不可阻挡。",
        )
        float_windows_text = str(float_windows_text)
        enemy_type = st.selectbox("敌人类型", ["地面", "空中"], index=0)
        enemy_weight = st.slider("敌人重量", 1, 7, 1)
        float_immune = st.checkbox("浮空免疫", value=False)

    st.subheader("模拟设置")
    threshold = st.slider(
        "目标概率阈值 %",
        min_value=0.1,
        max_value=99.9,
        value=50.0,
        step=0.1,
        help="0.1% = P99.9（只有0.1%样本更高）；50% = 中位数；99.9% = P0.1。",
    )
    st.caption(f"蒙特卡洛：{RUNS} 次 / 固定 seed={SEED}")

# ---------------------------------------------------------------------------
# simulation
# ---------------------------------------------------------------------------
with st.spinner(f"正在模拟 {RUNS} 条时间轴..."):
    result = run_simulation(
        operator, skill_id, int(elite), int(level), int(potential), float(trust), str(module),
        float(defense), float(res), float(hp), float(move_speed),
        float(damage_reduction), float(shield), float(dodge),
        int(dummies), float(duration), cast_frames,
        int(deploy_frame), bool(warm_start), RUNS,
        dm_config=dm_config,
        cache_version=CACHE_VERSION,
        immunities=tuple(immunities),
        block_windows=block_windows_text,
        auto_cast=bool(auto_cast),
        enemy_type="air" if enemy_type == "空中" else "ground",
        enemy_weight=int(enemy_weight),
        float_immune=bool(float_immune),
        float_windows=float_windows_text,
        xielv_tools=xielv_tools,
        aphrisa_repeater=bool(aphrisa_repeater),
        random_hit_pct=float(random_hit_pct),
    )

if operator == "marcille" and skill_id == "s3":
    st.caption(
        f"S3 施法 {len(result.get('casts', []))} 次 · "
        f"剩余魔力 {result.get('mana_left', 0):.0f}"
    )

failed_sp = [c for c in result.get("casts", []) if c.get("status") == "fail_sp"]

effect_regions: list[dict] = []
for a, b in parse_block_windows(block_windows_text):
    effect_regions.append({
        "name": "敌人被阻挡", "value": "阻挡窗口",
        "start": a, "end": b, "color": "#90a4ae",
    })
for a, b, w in result.get("float_regions", []):
    effect_regions.append({
        "name": "浮空", "value": f"重量{w} · 7s→{'3.5s' if w > 3 else '7s'}",
        "start": a, "end": b, "color": "#42a5f5",
    })
for a, b in result.get("cold_regions", []):
    effect_regions.append({
        "name": "寒冷/冻结", "value": "控制效果",
        "start": a, "end": b, "color": "#4dd0e1",
    })
for a, b in parse_block_windows(float_windows_text):
    effect_regions.append({
        "name": "浮空（手动）", "value": "不可阻挡",
        "start": a, "end": b, "color": "#42a5f5",
    })
if operator == "deathmau5":
    for a, b in result.get("kill_buff_regions", []):
        effect_regions.append({
            "name": "X 击杀增益", "value": "+15%/25% 攻击",
            "start": a, "end": b, "color": "#ffc107",
        })
    for a, b in result.get("sleep_regions", []):
        effect_regions.append({
            "name": "沉睡", "value": "无敌 / 不可阻挡",
            "start": a, "end": b, "color": "#64b5f6",
        })
elif skill_id == "s2" and "沉睡" not in immunities:
    for c in cast_frames:
        effect_regions.append({
            "name": "沉睡", "value": "无敌 / 不可阻挡",
            "start": int(c), "end": int(c) + round(12.0 * FPS),
            "color": "#64b5f6",
        })
if operator == "skyfire" and str(module).startswith("Y"):
    for a, b in parse_block_windows(block_windows_text):
        effect_regions.append({
            "name": "法术狙击易伤", "value": "+20%/23% 法术伤害",
            "start": a, "end": b, "color": "#ff8a65",
        })
failed_active = [c for c in result.get("casts", []) if c.get("status") == "fail_active"]
if failed_sp:
    detail = "；".join(
        f"{fmt_time(c['time'])}（SP {c['sp_before']:.1f}/{current_skill.get('sp_cost')}）"
        for c in failed_sp
    )
    st.warning(f"以下释放帧 SP 不足，本次技能没有开启，也不会消耗 SP：{detail}")
if failed_active:
    detail = "；".join(fmt_time(c["time"]) for c in failed_active)
    st.warning(f"以下释放帧处于技能持续期间，无法重复开启：{detail}")

matrix_total = result["matrix_total"]
matrix_single = result["matrix_single"]
matrix_elemental = result["matrix_elemental"]
matrix_total_by_type = result["matrix_total_by_type"]
matrix_single_by_type = result["matrix_single_by_type"]
times = result["times"]
totals = result["totals"]
elemental_totals = result["elemental_totals"]
q = 1.0 - threshold / 100.0

total_curve = np.quantile(matrix_total, q, axis=1)
single_curve = np.quantile(matrix_single, q, axis=1)
elemental_curve = np.quantile(matrix_elemental, q, axis=1)
single_totals = matrix_single[-1, :]
single_total_curve = np.quantile(matrix_single, q, axis=1)
mean_total = float(np.mean(totals))
selected_total = float(np.quantile(totals, q))
selected_single = float(np.quantile(single_totals, q))
selected_elemental = float(np.quantile(elemental_totals, q))
median_total = float(np.median(totals))
min_total = float(np.min(totals))
max_total = float(np.max(totals))
std_total = float(np.std(totals))

single_only = bool(st.session_state.get("single_view", False))
view_matrix = matrix_single if single_only else matrix_total
view_type_matrices = matrix_single_by_type if single_only else matrix_total_by_type

# Analysis interval state (the widgets themselves are rendered below the chart).
range_key = f"analysis_range_frames_{duration}"
start_key = f"analysis_start_frame_{duration}"
end_key = f"analysis_end_frame_{duration}"
last_start_key = f"analysis_last_start_frame_{duration}"
last_end_key = f"analysis_last_end_frame_{duration}"

if "analysis_start" not in st.session_state:
    st.session_state.analysis_start = 0.0
if "analysis_end" not in st.session_state:
    st.session_state.analysis_end = float(duration)

# Pending interval updates are applied BEFORE widgets are created, so we never
# mutate a widget key after that widget has been instantiated.
_pending = st.session_state.pop("analysis_pending", None)
if _pending is not None:
    _a = max(0, min(int(_pending[0]), total_frames))
    _b = max(_a, min(int(_pending[1]), total_frames))
    st.session_state[range_key] = (_a, _b)
    st.session_state[start_key] = _a
    st.session_state[end_key] = _b
    st.session_state[last_start_key] = _a
    st.session_state[last_end_key] = _b
    st.session_state.analysis_start = _a / FPS
    st.session_state.analysis_end = _b / FPS

analysis_start = max(0.0, min(float(st.session_state.analysis_start), float(duration)))
analysis_end = max(analysis_start, min(float(st.session_state.analysis_end), float(duration)))
st.session_state.analysis_start = analysis_start
st.session_state.analysis_end = analysis_end

start_frame = int(round(analysis_start * FPS))
end_frame = int(round(analysis_end * FPS))
start_frame = max(0, min(start_frame, len(total_curve) - 1))
end_frame = max(start_frame, min(end_frame, len(total_curve)))
end_value_frame = min(end_frame, len(total_curve) - 1)
interval_values = view_matrix[end_value_frame, :] - view_matrix[start_frame, :]
interval_damage = float(np.quantile(interval_values, q))
interval_mean = float(np.mean(interval_values))
interval_min = float(np.min(interval_values))
interval_max = float(np.max(interval_values))
interval_seconds = (end_frame - start_frame) / FPS
interval_dps = interval_damage / interval_seconds if interval_seconds > 0 else 0.0

damage_frames = list(result.get("damage_frames", []))
snap_frames = sorted(set(damage_frames))
hit_count = sum(1 for frame in damage_frames if start_frame <= frame < end_frame)


def render_interval_controls() -> None:
    """Compact interval controls for the right dashboard column."""
    st.markdown("**区间控制**")
    if range_key not in st.session_state:
        st.session_state[range_key] = (start_frame, end_frame)
    if start_key not in st.session_state:
        st.session_state[start_key] = start_frame
    if end_key not in st.session_state:
        st.session_state[end_key] = end_frame
    if last_start_key not in st.session_state:
        st.session_state[last_start_key] = start_frame
    if last_end_key not in st.session_state:
        st.session_state[last_end_key] = end_frame

    def _snap_frame(frame: int, old_frame: int | None = None) -> int:
        frame = int(frame)
        if not st.session_state.get("snap_on") or not snap_frames:
            return frame
        if old_frame is not None:
            if frame > old_frame:
                candidates = [f for f in snap_frames if f > frame]
                if candidates:
                    return min(candidates)
            elif frame < old_frame:
                candidates = [f for f in snap_frames if f < frame]
                if candidates:
                    return max(candidates)
        return min(snap_frames, key=lambda item: abs(item - frame))

    def _snap_frame_pair(a: int, b: int) -> tuple[int, int]:
        a = _snap_frame(a)
        b = _snap_frame(b)
        if b <= a:
            later = [f for f in snap_frames if f > a]
            b = later[0] if later else min(total_frames, a + 1)
        return a, b

    def _commit_interval(a: int, b: int) -> None:
        a = max(0, min(int(a), total_frames))
        b = max(a, min(int(b), total_frames))
        # Do not touch widget keys here; they may already be instantiated.
        st.session_state["analysis_pending"] = (a, b)

    def _toggle_snap() -> None:
        if not st.session_state.get("snap_on"):
            return
        a, b = _snap_frame_pair(
            int(st.session_state[start_key]),
            int(st.session_state[end_key]),
        )
        _commit_interval(a, b)

    def _sync_from_range() -> None:
        a, b = st.session_state[range_key]
        if b < a:
            a, b = b, a
        if st.session_state.get("snap_on"):
            a, b = _snap_frame_pair(int(a), int(b))
        _commit_interval(int(a), int(b))

    def _sync_from_numbers() -> None:
        old_a = int(st.session_state[last_start_key])
        old_b = int(st.session_state[last_end_key])
        a = int(st.session_state[start_key])
        b = int(st.session_state[end_key])
        if b < a:
            a, b = b, a
        if st.session_state.get("snap_on"):
            a = _snap_frame(a, old_a)
            b = _snap_frame(b, old_b)
            if b <= a:
                later = [f for f in snap_frames if f > a]
                b = later[0] if later else min(total_frames, a + 1)
        _commit_interval(a, b)

    st.toggle(
        "自动吸附到伤害判定帧",
        value=False,
        key="snap_on",
        on_change=_toggle_snap,
    )
    st.slider(
        "分析区间",
        min_value=0,
        max_value=int(total_frames),
        step=1,
        key=range_key,
        on_change=_sync_from_range,
    )
    n1, n2 = st.columns(2)
    with n1:
        st.number_input(
            "开始帧",
            min_value=0,
            max_value=int(total_frames),
            step=1,
            key=start_key,
            on_change=_sync_from_numbers,
        )
        st.caption(format_frame(st.session_state[start_key]))
    with n2:
        st.number_input(
            "结束帧",
            min_value=0,
            max_value=int(total_frames),
            step=1,
            key=end_key,
            on_change=_sync_from_numbers,
        )
        st.caption(format_frame(st.session_state[end_key]))
    st.caption(
        f"{format_frame(st.session_state[start_key])} ~ "
        f"{format_frame(st.session_state[end_key])}"
    )

    intervals = result.get("skill_intervals", [])
    if intervals:
        with st.expander("技能区间快捷选择", expanded=False):
            quick_cols = st.columns(4)
            for i, (a, b) in enumerate(intervals[:8]):
                if quick_cols[i % 4].button(
                    f"第 {i + 1} 次",
                    key=f"pick_skill_{operator}_{skill_id}_{i}_{a}_{b}",
                ):
                    _commit_interval(int(a), int(b))
                    st.rerun()


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------
st.markdown("##### 📊 全局模拟统计")
g1, g2, g3, g4 = st.columns(4)
with g1:
    stat_card("全局总伤（目标分位）", fmt(selected_total), "global")
with g2:
    stat_card("数学期望", fmt(mean_total), "global")
with g3:
    stat_card("中位数 P50", fmt(median_total), "global")
with g4:
    stat_card("样本范围", f"{fmt(min_total)} ~ {fmt(max_total)}", "global")

st.markdown("##### ✂️ 自定义区间统计")
i1, i2, i3, i4, i5, i6 = st.columns(6)
with i1:
    stat_card(
        "区间单目标总伤" if single_only else "区间总伤（分位）",
        fmt(interval_damage),
        "interval",
    )
with i2:
    stat_card("区间期望", fmt(interval_mean), "interval")
with i3:
    stat_card("区间时长", format_frame(end_frame - start_frame), "interval")
with i4:
    stat_card("区间平均 DPS", fmt(interval_dps), "interval")
with i5:
    stat_card("判定次数", f"{hit_count}", "interval")
with i6:
    stat_card("最小 ~ 最大", f"{fmt(interval_min)} ~ {fmt(interval_max)}", "interval")

if result.get("enemy_dead"):
    st.success(f"敌人已在 {format_frame(result['death_frame'])} 被击杀，累计伤害停止上升。")

# ---------------------------------------------------------------------------
# chart
# ---------------------------------------------------------------------------
time_labels = np.array([fmt_time(t) for t in times])
tick_vals, tick_text = tick_values(times)
single_type_curves = {
    k: np.quantile(matrix_single_by_type[k], q, axis=1)
    for k in ("physical", "arts", "true", "elemental")
}
single_elemental_curve = single_type_curves["elemental"]

fig = go.Figure()
if single_only:
    fig.add_trace(go.Scatter(
        x=times,
        y=single_total_curve,
        mode="lines",
        name="单目标总伤害",
        line=dict(color="#63e6be", width=3),
        customdata=time_labels,
        hovertemplate="时间 %{customdata}<br>单目标总伤害 %{y:,.0f}<extra></extra>",
    ))
    type_meta = {
        "physical": ("单目标-物理", "#ff8a80"),
        "arts": ("单目标-法术", "#56b6ff"),
        "true": ("单目标-真实", "#ffd166"),
        "elemental": ("单目标-元素", "#c77dff"),
    }
    for key, (label, color) in type_meta.items():
        curve = single_type_curves[key]
        if np.max(curve) <= 0:
            continue
        fig.add_trace(go.Scatter(
            x=times,
            y=curve,
            mode="lines",
            name=label,
            line=dict(color=color, width=2.1),
            customdata=time_labels,
            hovertemplate="时间 %{customdata}<br>" + label + " %{y:,.0f}<extra></extra>",
        ))
else:
    fig.add_trace(go.Scatter(
        x=times,
        y=total_curve,
        mode="lines",
        name="总伤害（所有木桩）",
        line=dict(color="#56b6ff", width=3),
        customdata=time_labels,
        hovertemplate="时间 %{customdata}<br>总伤害 %{y:,.0f}<extra></extra>",
    ))
    fig.add_trace(go.Scatter(
        x=times,
        y=np.mean(matrix_total, axis=1),
        mode="lines",
        name="总伤害均值",
        line=dict(color="#ffb454", width=1.3, dash="dot"),
        customdata=time_labels,
        hovertemplate="时间 %{customdata}<br>总伤害均值 %{y:,.0f}<extra></extra>",
    ))
    if selected_elemental > 0 or np.any(matrix_elemental[-1, :] > 0):
        fig.add_trace(go.Scatter(
            x=times,
            y=elemental_curve,
            mode="lines",
            name="元素爆条累计",
            line=dict(color="#c77dff", width=2.6),
            customdata=time_labels,
            hovertemplate="时间 %{customdata}<br>元素爆条 %{y:,.0f}<extra></extra>",
        ))

# Deathmau5: separate source curves (body / special servant / servant skill).
if operator == "deathmau5":
    source_meta = [
        ("死芒本体", "matrix_body", "#ffd166"),
        ("大兵普攻", "matrix_special", "#63e6be"),
        ("怨火缠身", "matrix_special_skill", "#c77dff"),
        ("S1 爆炸", "matrix_s1", "#ff8a80"),
        ("S2 周期", "matrix_s2", "#4dd0e1"),
        ("S3 爆发", "matrix_s3", "#ff6b6b"),
        ("小兵伤害", "matrix_minions", "#a5d6a7"),
    ]
    for label, key, color in source_meta:
        if key not in result:
            continue
        curve = np.quantile(result[key], q, axis=1)
        if np.max(curve) <= 0:
            continue
        fig.add_trace(go.Scatter(
            x=times,
            y=curve,
            mode="lines",
            name=label,
            line=dict(color=color, width=2.0),
            customdata=time_labels,
            hovertemplate="时间 %{customdata}<br>" + label + " %{y:,.0f}<extra></extra>",
        ))

    # Kill-buff regions + minion lifespan visualization.
    for a, b in result.get("sleep_regions", []):
        fig.add_vrect(
            x0=a / FPS,
            x1=b / FPS,
            fillcolor="rgba(100,181,246,0.16)",
            line_width=0,
            layer="below",
        )
    for a, b in result.get("kill_buff_regions", []):
        fig.add_vrect(
            x0=a / FPS,
            x1=b / FPS,
            fillcolor="rgba(255,200,0,0.18)",
            line_width=0,
            layer="below",
        )
    for i, (spawn, death) in enumerate(result.get("minion_lines", [])):
        y0 = 0.02 + 0.06 * (i % 6)
        fig.add_shape(
            type="rect",
            x0=spawn / FPS,
            x1=max(spawn, death) / FPS,
            y0=y0,
            y1=y0 + 0.035,
            yref="paper",
            fillcolor="#ffd166",
            line=dict(width=0),
        )
        fig.add_annotation(
            x=spawn / FPS,
            y=y0 + 0.017,
            yref="paper",
            text=f"小怪{i + 1}",
            showarrow=False,
            font=dict(size=9, color="#b8860b"),
        )

# Skill-active windows and cast markers.
for skill_start_frame, skill_end_frame in result.get("skill_intervals", []):
    fig.add_vrect(
        x0=skill_start_frame / FPS,
        x1=min(skill_end_frame / FPS, times[-1]),
        fillcolor="rgba(86,182,255,0.08)",
        line_width=0,
        layer="below",
    )
for cast in result.get("casts", []):
    if cast.get("status") != "ok":
        continue
    cast_t = cast["frame"] / FPS
    fig.add_vline(
        x=cast_t,
        line_width=1.4,
        line_dash="dash",
        line_color="#ff6b6b",
    )

# Custom analysis interval highlight.
fig.add_vrect(
    x0=analysis_start,
    x1=analysis_end,
    fillcolor="rgba(255,180,84,0.14)",
    line=dict(color="#ffb454", width=1),
    layer="above",
)

# Pinned click annotation (click chart point; clear button below).
pinned = st.session_state.get("pinned_point")
if pinned:
    idx = max(0, min(int(pinned["frame"]), len(times) - 1))
    y_value = float(single_total_curve[idx] if single_only else total_curve[idx])
    annotation_elemental = float(
        single_elemental_curve[idx] if single_only else elemental_curve[idx]
    )
    fig.add_vline(
        x=times[idx],
        line_width=1,
        line_dash="dot",
        line_color="#ffffff",
    )
    fig.add_annotation(
        x=times[idx],
        y=y_value,
        text=(
            f"<b>{format_frame(idx)}</b><br>"
            f"总伤害 {fmt(total_curve[idx])}<br>"
            f"单目标 {fmt(single_total_curve[idx])}<br>"
            f"元素爆条 {fmt(annotation_elemental)}"
        ),
        showarrow=True,
        arrowhead=2,
        ax=36,
        ay=-48,
        bgcolor="#1f2633",
        bordercolor="#56b6ff",
        borderwidth=1,
        font=dict(color="#e8edf7", size=11),
        align="left",
    )
    fig.add_trace(go.Scatter(
        x=[times[idx]],
        y=[y_value],
        mode="markers",
        marker=dict(color="#ffffff", size=9, line=dict(color="#56b6ff", width=2)),
        name="固定点",
        hovertemplate="固定点 %{x:.2f}s<extra></extra>",
    ))

# Buff lanes in the negative area below the damage axis.
if effect_regions:
    lane_ends: list[float] = []
    placed: list[tuple[dict, int]] = []
    for reg in sorted(effect_regions, key=lambda r: (r["start"], r["end"])):
        lane = next((i for i, end in enumerate(lane_ends) if reg["start"] >= end), None)
        if lane is None:
            lane = len(lane_ends)
            lane_ends.append(0)
        lane_ends[lane] = reg["end"]
        if lane < 6:
            placed.append((reg, lane))
    ymax = max(float(np.max(total_curve)), 1.0)
    gap = ymax * 0.055
    base = -ymax * 0.07
    for reg, lane in placed:
        y = base - lane * gap
        fig.add_shape(
            type="line",
            x0=reg["start"] / FPS,
            x1=reg["end"] / FPS,
            y0=y, y1=y,
            line=dict(color=reg["color"], width=4),
            layer="above",
        )
        fig.add_annotation(
            x=(reg["start"] + reg["end"]) / (2 * FPS),
            y=y + gap * 0.18,
            text=f"{reg['name']} · {reg['value']}",
            showarrow=False,
            font=dict(size=9, color=reg["color"]),
            bgcolor="rgba(15,20,28,0.75)",
            borderpad=1,
        )
    lanes = max((lane for _, lane in placed), default=0) + 1
    bottom = base - (lanes + 0.5) * gap
    hover_x, hover_y, hover_text = [], [], []
    for reg, lane in placed:
        y = base - lane * gap
        hover_x.append((reg["start"] + reg["end"]) / (2 * FPS))
        hover_y.append(y)
        hover_text.append(
            f"{reg['name']}<br>{reg['value']}<br>"
            f"{format_frame(reg['start'])} ~ {format_frame(reg['end'])}"
        )
    if hover_x:
        fig.add_trace(go.Scatter(
            x=hover_x, y=hover_y, mode="markers",
            marker=dict(size=14, opacity=0.01, color="#ffffff"),
            text=hover_text, hoverinfo="text", showlegend=False,
            name="效果轨道",
        ))
    hidden = len(effect_regions) - len(placed)
    if hidden > 0:
        fig.add_annotation(
            x=0.99, y=bottom, xref="paper", yref="y",
            text=f"还有 {hidden} 条效果未显示",
            showarrow=False, xanchor="right",
            font=dict(size=9, color="#b0bec5"),
        )
    fig.update_yaxes(range=[bottom, ymax * 1.06])

fig.update_layout(
    template="plotly_dark",
    height=750,
    margin=dict(l=20, r=20, t=18, b=52),
    xaxis=dict(
        title="时间（秒+帧）",
        tickmode="array",
        tickvals=tick_vals,
        ticktext=tick_text,
    ),
    yaxis_title="累计伤害",
    legend=dict(orientation="h", yanchor="top", y=-0.2, xanchor="center", x=0.5),
    hovermode="x unified",
    dragmode="pan",
)
main_left, main_right = st.columns([7, 3], gap="large")

with main_left:
    st.subheader(
        f"累计伤害曲线 · {OPERATOR_NAMES[operator]} · "
        f"{skill_labels[skill_id]} · {dummies} 敌人"
    )
    chart_event = st.plotly_chart(
        fig,
        width="stretch",
        on_select="rerun",
        selection_mode="points",
        key="main_chart",
        config={
            "scrollZoom": True,
            "displayModeBar": "hover",
            "displaylogo": False,
        },
    )

# Plotly point selection: click a point to pin an annotation.
points = []
if chart_event is not None:
    try:
        points = chart_event["selection"]["points"]
    except Exception:
        selection = getattr(chart_event, "selection", None)
        points = getattr(selection, "points", []) or []
if points:
    try:
        clicked_x = float(points[0]["x"])
        clicked_frame = max(0, min(int(round(clicked_x * FPS)), len(times) - 1))
        click_key = f"{clicked_frame}"
        if st.session_state.get("last_click_key") != click_key:
            st.session_state.pinned_point = {"frame": clicked_frame}
            st.session_state.last_click_key = click_key
            st.session_state["crosshair_frame"] = clicked_frame
            st.rerun()
    except Exception:
        pass

with main_right:
    st.toggle(
        "仅显示单目标伤害",
        value=False,
        key="single_view",
        help="开启后隐藏总伤害，只显示 1 号木桩。",
    )

    view_types = view_type_matrices
    pie_values = []
    for key in ("physical", "arts", "true", "elemental"):
        series = view_types.get(key)
        if series is None:
            continue
        value = float(np.quantile(series[end_value_frame, :] - series[start_frame, :], q))
        pie_values.append((key, max(0.0, value)))
    pie_labels_map = {
        "physical": "物理",
        "arts": "法术",
        "true": "真实",
        "elemental": "元素",
    }
    pie_values = [(k, v) for k, v in pie_values if v > 0]
    if pie_values:
        pie = px.pie(
            names=[pie_labels_map[k] for k, _ in pie_values],
            values=[v for _, v in pie_values],
            hole=0.68,
            color_discrete_sequence=px.colors.qualitative.Pastel,
        )
        pie.update_traces(
            textposition="inside",
            textinfo="percent",
            marker=dict(line=dict(width=0)),
        )
        pie.update_layout(
            template="plotly_white",
            width=250,
            height=250,
            margin=dict(l=5, r=5, t=24, b=5),
            title=dict(text="区间伤害构成", x=0.02, font=dict(size=12)),
            showlegend=True,
            legend=dict(orientation="h", y=-0.02, x=0.5, xanchor="center", font=dict(size=7)),
        )
        st.plotly_chart(pie, width="content", config={"displayModeBar": False})
    else:
        st.info("当前区间没有伤害。")

    def _crosshair_changed() -> None:
        frame = int(st.session_state.get("crosshair_frame", 0))
        st.session_state.pinned_point = {"frame": frame}
        st.session_state.last_click_key = None

    st.slider(
        "十字准星",
        min_value=0,
        max_value=int(total_frames),
        step=1,
        key="crosshair_frame",
        on_change=_crosshair_changed,
    )
    st.caption(f"当前准星：{format_frame(st.session_state.get('crosshair_frame', 0))}")
    if st.button("清除固定提示", key="clear_pinned_point"):
        st.session_state.pinned_point = None
        st.session_state.last_click_key = None
        st.rerun()

    render_interval_controls()

with st.expander("机制与加成明细", expanded=False):
    mech = OPERATOR_DATA[operator].get("calculation_mechanics", [])
    status_label = {
        "implemented": "✅ 已实现",
        "partial": "⚠️ 部分实现",
        "not_implemented": "❌ 未实现",
    }
    if mech:
        rows = []
        for m in mech:
            rows.append({
                "机制": m.get("name", ""),
                "类型": m.get("category", ""),
                "作用对象": m.get("target", ""),
                "触发": m.get("trigger", ""),
                "数值": m.get("value", ""),
                "叠加": m.get("stacking", ""),
                "公式/说明": m.get("formula", ""),
                "状态": status_label.get(m.get("status"), m.get("status", "")),
            })
        st.dataframe(rows, width="stretch", hide_index=True)
        st.caption(
            "表中“已实现”表示引擎已接入；部分实现/未实现会在总伤中缺失对应机制。"
        )
        if operator == "ifrit":
            sp_mode = st.radio(
                "SP 统计方式", ["多次平均", "首次运行"],
                horizontal=True, key="ifrit_sp_mode",
            )
            if sp_mode == "首次运行" and result.get("sp_first"):
                vals = result["sp_first"]
                flat, rnd, total = vals["flat"], vals["random"], vals["total"]
            else:
                flat = result.get("sp_flat_avg", 0)
                rnd = result.get("sp_random_avg", 0)
                total = result.get("sp_total_avg", 0)
            st.dataframe([{
                "每6秒固定+2 SP": f"{flat:.2f} 次",
                "随机+5 SP": f"{rnd:.2f} 次",
                "额外SP合计": f"{total:.2f}",
            }], width="stretch", hide_index=True)
            st.caption("随机 SP 每 6 秒判定一次；默认 Δ3 没有随机 SP。")
        pending = [r for r in rows if r["状态"] != "✅ 已实现"]
        if pending:
            st.warning(f"当前有 {len(pending)} 条机制未完全接入，请勿把结果当作完整伤害。")
    else:
        st.caption("当前干员尚未登记机制明细。")

with st.expander("干员接入状态", expanded=False):
    rows = []
    for c in CATALOG:
        if not c.get("implemented"):
            continue
        d = OPERATOR_DATA.get(c["id"], {})
        rows.append({
            "干员": c["name"],
            "星级": c["rarity"],
            "子职业": c["subclass"],
            "技能数": len(d.get("skills", [])),
            "模组数": len(d.get("modules", [])),
            "机制数": len(d.get("calculation_mechanics", [])),
            "引擎": c.get("engine_profile", ""),
        })
    st.dataframe(rows, width="stretch", hide_index=True)
    st.caption(f"已接入 {len(rows)} / {len(CATALOG)} 位术师。")

with st.expander("技能排轴结果", expanded=False):
    cast_rows = []
    for cast in result.get("casts", []):
        status = {
            "ok": "成功" if cast.get("reason") == "manual" else "自动成功",
            "fail_sp": "SP 不足",
            "fail_active": "技能进行中",
        }.get(cast.get("status"), cast.get("status"))
        cast_rows.append({
            "请求时间": format_frame(cast.get("frame", 0)),
            "帧": cast.get("frame"),
            "结果": status,
            "SP 前": round(float(cast.get("sp_before", 0.0)), 2),
            "SP 后": round(float(cast.get("sp_after", 0.0)), 2),
        })
    if cast_rows:
        st.dataframe(cast_rows, width="stretch", hide_index=True)
    else:
        st.caption("没有技能释放记录（时间轴为空或技能未满足 SP）。")

# ---------------------------------------------------------------------------
# percentile table
# ---------------------------------------------------------------------------
with st.expander("分位数明细", expanded=False):
    total_percentiles = [
        ("0.1% 上位 (P99.9)", 0.999),
        ("1% 上位 (P99)", 0.99),
        ("50% (P50)", 0.50),
        ("99% 上位 (P1)", 0.01),
        ("标准 P0.1", 0.001),
        ("标准 P1", 0.01),
        ("标准 P99", 0.99),
    ]
    rows = []
    for name, quantile in total_percentiles:
        row = {"分位": name, "总伤": round(float(np.quantile(totals, quantile)), 3)}
        if dummies > 1:
            row["单敌人"] = round(float(np.quantile(single_totals, quantile)), 3)
        rows.append(row)
    st.dataframe(rows, width="stretch", hide_index=True)
    st.caption(
        "“x% 上位”表示只有 x% 的样本高于该值；标准 P99 与 1% 上位是同一个数，"
        "标准 P1 与 99% 上位是同一个数。"
    )

st.markdown(
    '<div class="small-note">概率口径：逻各斯一天赋为独立 40% 判定、无保底；'
    "澄闪自爆为每层 1.5%、40 层强制，每单元独立；自爆不重置特性倍率。"
    "</div>",
    unsafe_allow_html=True,
)

