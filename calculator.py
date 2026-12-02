#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
arknights_calc/calculator.py

30 FPS frame-by-frame Arknights damage simulator (v1).

Design goals:
- dynamic build: elite / level / potential / trust / module
- real OnAttack hit frames (spine events), not skill-start frame
- multiple operators and multiple independent dummies
- enemy DEF/RES, percentage reduction, physical reduction, shield, dodge
- source-side snapshot at attack start; target-side state at hit frame
- cumulative damage + rolling DPS curve (PNG via Pillow if available)

Run the Eyjafjalla S3 test:
    python calculator.py --self-test

Run a custom case:
    python calculator.py --operator eyjafjalla --skill s3 --duration 20 \
        --dummies 3 --def 500 --res 30 --plot out.png
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

FPS = 30
DT = 1.0 / FPS


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def round_half_up(value: float) -> int:
    """Arknights frame alignment uses round-to-nearest; use half-up here."""
    return int(math.floor(value + 0.5))


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def parse_block_windows(text: str) -> list[tuple[int, int]]:
    """Parse '8s-12s23f,13s12f-20s2f' into inclusive-start/exclusive-end frames."""
    def parse_time(token: str) -> int:
        token = token.strip()
        m = re.fullmatch(r"(\d+(?:\.\d+)?)s(?:(\d+)f)?", token, flags=re.IGNORECASE)
        if m:
            return round_half_up(float(m.group(1)) * FPS) + int(m.group(2) or 0)
        return round_half_up(float(token) * FPS)

    out: list[tuple[int, int]] = []
    for part in re.split(r"[,;，；]+", text.strip()):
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


def parse_cast_frames(text: str) -> list[int]:
    """Parse '25, 120.5' or '25s0f, 120s15f' into sorted unique frames."""
    frames: set[int] = set()
    for token in re.split(r"[,;\s]+", text.strip()):
        if not token:
            continue
        m = re.fullmatch(r"(\d+(?:\.\d+)?)s(\d+)f", token, flags=re.IGNORECASE)
        if m:
            seconds = float(m.group(1)) + float(m.group(2)) / FPS
            frames.add(round_half_up(seconds * FPS))
            continue
        frames.add(round_half_up(float(token) * FPS))
    return sorted(frames)


def load_data(path: Path | None = None) -> dict[str, Any]:
    if path is None:
        path = Path(__file__).resolve().with_name("data.json")
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# build / stats
# ---------------------------------------------------------------------------

@dataclass
class Build:
    elite: int = 2
    level: int = 90
    potential: int = 6
    trust_percent: float = 100.0
    module: str = "none"


def find_module_level(op_data: dict[str, Any], module: str) -> dict[str, Any] | None:
    if not module or module == "none":
        return None
    if len(module) < 2 or not module[-1].isdigit():
        raise ValueError(f"bad module id: {module!r}; expected e.g. X3, Y2, Δ3")
    module_id, stage = module[:-1], int(module[-1])
    for mod in op_data.get("modules", []):
        if mod.get("id") == module_id:
            for level in mod.get("levels", []):
                if int(level.get("stage", 0)) == stage:
                    return level
    raise ValueError(f"module {module!r} not found for {op_data.get('name')}")


def compute_stats(op_data: dict[str, Any], build: Build) -> dict[str, Any]:
    prog = op_data["progression"]
    phase = next((p for p in prog["phases"] if int(p["elite"]) == int(build.elite)), None)
    if phase is None:
        raise ValueError(f"elite {build.elite} not found for {op_data.get('name')}")

    frames = phase["frames"]
    level = int(clamp(build.level, frames[0]["level"], frames[-1]["level"]))
    lo, hi = frames[0], frames[-1]
    denom = max(1, int(hi["level"]) - int(lo["level"]))
    t = (level - int(lo["level"])) / denom

    base_atk = lerp(float(lo["atk"]), float(hi["atk"]), t)
    base_hp = lerp(float(lo["hp"]), float(hi["hp"]), t)
    base_def = lerp(float(lo["def"]), float(hi["def"]), t)
    base_res = lerp(float(lo["res"]), float(hi["res"]), t)

    potential_atk = sum(
        float(rank.get("atk", 0))
        for rank in prog.get("potential_ranks", [])
        if int(rank.get("rank", 0)) <= int(build.potential) - 1
    )
    trust_atk = float(prog.get("trust_atk_max", 0)) * clamp(build.trust_percent, 0, 100) / 100.0

    module_level = find_module_level(op_data, build.module)
    module_atk = float(module_level.get("atk", 0)) if module_level else 0.0
    module_hp = float(module_level.get("hp", 0)) if module_level else 0.0
    module_def = float(module_level.get("def", 0)) if module_level else 0.0
    module_res = float(module_level.get("res", 0)) if module_level else 0.0
    module_as = 0.0
    if module_level:
        module_as = float(module_level.get("attack_speed", 0))
        if not module_as and "attack_speed_min" in module_level:
            # random attack speed: deterministic mode takes the minimum
            module_as = float(module_level["attack_speed_min"])

    res_ignore_flat = 0.0
    if module_level:
        res_ignore_flat += float(module_level.get("trait_res_ignore_flat", 0))
        res_ignore_flat += float(module_level.get("res_ignore_flat", 0))

    talent_atk_pct = sum(
        float(t.get("effects", {}).get("atk_pct", 0.0))
        for t in op_data.get("talents", [])
        if t.get("target") == "self"
    )
    if "solo_atk_pct" in (module_level or {}):
        talent_atk_pct = float(module_level["solo_atk_pct"])
    talent_as = sum(
        float(t.get("effects", {}).get("attack_speed", 0.0))
        for t in op_data.get("talents", [])
        if t.get("target") == "self"
    )
    if "solo_as" in (module_level or {}):
        talent_as = float(module_level["solo_as"])

    return {
        "elite": build.elite,
        "level": level,
        "base_atk": base_atk,
        "hp": base_hp + module_hp,
        "def": base_def + module_def,
        "res": base_res + module_res,
        "potential_atk": potential_atk,
        "trust_atk": trust_atk,
        "module_atk": module_atk,
        "panel_atk": (
            base_atk + potential_atk + trust_atk + module_atk
        ) * (1.0 + talent_atk_pct / 100.0),
        "base_interval": float(op_data["attributes"]["base_attack_interval"]),
        "attack_speed": 100.0 + module_as + talent_as,
        "res_ignore_flat": res_ignore_flat,
        "module_level": module_level,
    }


# ---------------------------------------------------------------------------
# buffs and debuffs
# ---------------------------------------------------------------------------

@dataclass
class Buff:
    source: str
    target: str                 # all_allies | all | operator:<id>
    stat: str                   # atk_pct | attack_speed | damage_dealt_pct
    value: float
    name: str
    start_frame: int = 0
    end_frame: int = 10**9
    stacking: str = "add"       # add | max
    class_filter: str | None = None

    def active(self, frame: int) -> bool:
        return self.start_frame <= frame < self.end_frame

    def matches(self, op: "Operator") -> bool:
        if self.target in ("all", "all_allies"):
            if self.class_filter and op.data.get("class") != self.class_filter:
                return False
            return True
        return self.target == f"operator:{op.id}"


class BuffBook:
    def __init__(self, buffs: Iterable[Buff] = ()) -> None:
        self.buffs = list(buffs)

    def add(self, buff: Buff) -> None:
        self.buffs.append(buff)

    def _value(self, op: "Operator", stat: str, frame: int) -> float:
        groups: dict[str, list[Buff]] = defaultdict(list)
        for buff in self.buffs:
            if buff.stat == stat and buff.active(frame) and buff.matches(op):
                groups[buff.name].append(buff)

        total = 0.0
        for items in groups.values():
            if any(item.stacking == "max" for item in items):
                total += max(item.value for item in items)
            else:
                total += sum(item.value for item in items)
        return total

    def atk_pct(self, op: "Operator", frame: int) -> float:
        return self._value(op, "atk_pct", frame)

    def attack_speed(self, op: "Operator", frame: int) -> float:
        return self._value(op, "attack_speed", frame)

    def damage_dealt_pct(self, op: "Operator", frame: int) -> float:
        return self._value(op, "damage_dealt_pct", frame)


@dataclass
class PendingHit:
    source_id: str
    skill_id: str
    land_frame: int
    atk: float
    atk_multiplier: float
    flat_add: float
    damage_type: str
    p_def: float
    p_res: float
    f_def: float
    f_res: float
    damage_dealt_bonus: float
    target_ids: list[int]


@dataclass
class DamageEvent:
    frame: int
    time: float
    source_id: str
    skill_id: str
    target_id: int
    atk: float
    basic: float
    damage: float
    absorbed: float
    damage_type: str = "arts"


@dataclass
class Drone:
    """Goldenglow's floating unit state.

    pity_stack: 1..40. The game rolls p = 1.5% * stack; at 40 the next
    attack is guaranteed, then the stack resets to 1.
    ramp: consecutive same-target hits. The trait multiplier is
    20% + 15% * ramp, capped at 110%. It is NOT reset by self-destruct.
    """
    index: int
    next_frame: int
    pity_stack: int = 1
    ramp: int = 0
    target_id: int | None = None


# ---------------------------------------------------------------------------
# enemies
# ---------------------------------------------------------------------------

class Enemy:
    def __init__(
        self,
        index: int,
        cfg: dict[str, Any],
        *,
        stationary_x: float = 1.0,
        stationary: bool = True,
    ) -> None:
        self.index = index
        self.defense = float(cfg.get("def", 0))
        self.base_res = float(cfg.get("res", 0))
        self.max_hp = float(cfg.get("hp", 100000))
        self.hp = self.max_hp
        self.shield = float(cfg.get("shield", 0))
        self.damage_reduction_pct = float(cfg.get("damage_reduction_pct", 0))
        self.physical_damage_reduction_pct = float(cfg.get("physical_damage_reduction_pct", 0))
        self.dodge_pct = float(cfg.get("dodge_pct", 0))
        self.hit_radius = float(cfg.get("hit_radius", 0.1))
        self.move_speed = 0.0 if stationary else float(cfg.get("move_speed", 0.5))
        self.move_multiplier = float(cfg.get("movement", {}).get("move_multiplier", 0.5))

        path = cfg.get("path", {})
        self.y = float(path.get("y", 0.0))
        self.x = float(stationary_x) if stationary else float(path.get("start_x", -5.0))
        self.start_x = self.x
        self.end_x = float(path.get("end_x", 5.0))
        self.alive = True
        self.in_range_by: dict[str, bool] = {}

        # Blocking / path-encounter state (used by summons; off by default).
        self.blocker_summon_id: str | None = None
        self.is_blocked = False
        self.was_blocked = False
        self.forced_blocked = False
        self.enemy_type = str(cfg.get("enemy_type", "ground"))
        self.weight = int(cfg.get("weight", 1))
        self.float_immune = bool(cfg.get("float_immune", False))
        self.floating_until = -1
        self.is_air = self.enemy_type == "air"
        self.cold_until = -1
        self.freeze_until = -1
        self.sleep_until = -1
        self.can_be_blocked = bool(cfg.get("can_be_blocked", True))
        self.immune_to_sleep = bool(cfg.get("immune_to_sleep", False))
        self.def_flat_debuffs: list[tuple[float, int, str]] = []

        # Enemy attack model (boss hits summons/operators; off by default).
        self.attack_damage = float(cfg.get("attack_damage", 0.0))
        self.attack_interval_frames = int(round(float(cfg.get("attack_interval", 0.0)) * FPS))
        self.attack_range = float(cfg.get("attack_range", 0.0))
        self.attack_type = str(cfg.get("attack_type", "melee"))
        self.attack_damage_type = str(cfg.get("attack_damage_type", "physical"))
        self.next_attack_frame = 0

        # Element damage: EP starts at max and is depleted to 0.
        self.element_max = float(cfg.get("element_max", 1000))
        self.element_value = self.element_max
        self.element_burst_duration = int(round(float(cfg.get("element_burst_duration", 15)) * FPS))
        self.element_dot_per_sec = float(cfg.get("element_dot_per_sec", 800))
        self.element_burst_until = 0
        self.next_element_dot = 0
        self.element_burst_count = 0

        # target-side timed effects
        self.res_flat: list[tuple[float, int, str]] = []
        self.res_pct: list[tuple[float, int, str]] = []
        self.vulnerabilities: dict[str, list[tuple[float, int]]] = defaultdict(list)
        self.flat_arts_taken: list[tuple[float, int, str]] = []
        self.slows: list[tuple[float, int, str]] = []
        self.stop_until = -1
        self.bind_until = -1

    @property
    def position(self) -> tuple[float, float]:
        return self.x, self.y

    def add_res_debuff(self, value: float, duration_frames: int, frame: int, name: str) -> None:
        if value < 0:
            self.res_flat.append((value, frame + duration_frames, name))
        else:
            self.res_pct.append((value, frame + duration_frames, name))

    def add_def_debuff(self, value: float, duration_frames: int, frame: int, name: str) -> None:
        self.def_flat_debuffs.append((value, frame + duration_frames, name))

    def effective_def(self, frame: int) -> float:
        flat = 0.0
        groups: dict[str, list[float]] = defaultdict(list)
        for value, end, name in self.def_flat_debuffs:
            if frame < end:
                groups[name].append(value)
        for values in groups.values():
            flat += max(values)
        return max(0.0, self.defense - flat)

    def add_vulnerability(self, name: str, value: float, duration_frames: int, frame: int) -> None:        self.vulnerabilities[name].append((value, frame + duration_frames))

    def add_flat_arts_taken(self, value: float, duration_frames: int, frame: int, name: str) -> None:
        self.flat_arts_taken.append((value, frame + duration_frames, name))

    def is_elemental_burst(self, frame: int) -> bool:
        return frame < self.element_burst_until

    def add_elemental_damage(self, amount: float, frame: int) -> bool:
        """Reduce remaining EP; return True when this hit triggers a burst."""
        if amount <= 0 or not self.alive:
            return False
        if self.is_elemental_burst(frame):
            return False
        self.element_value = max(0.0, self.element_value - amount)
        if self.element_value > 0:
            return False
        self.element_value = 0.0
        self.element_burst_until = frame + self.element_burst_duration
        self.next_element_dot = frame + FPS
        self.element_burst_count += 1
        return True

    def end_elemental_burst_if_due(self, frame: int) -> bool:
        if self.element_burst_until and frame >= self.element_burst_until:
            self.element_burst_until = 0
            self.next_element_dot = 0
            self.element_value = self.element_max
            return True
        return False

    def elemental_vulnerability_multiplier(self, frame: int) -> float:
        # Reserved for future 元素脆弱 sources; default is neutral.
        return 1.0

    def current_res(self, frame: int) -> float:
        res = self.base_res
        flat_groups: dict[str, list[float]] = defaultdict(list)
        for value, end, name in self.res_flat:
            if frame < end:
                flat_groups[name].append(value)
        # same-name debuffs refresh/take the strongest; they do not stack
        res += sum(max(values) for values in flat_groups.values())

        pct_groups: dict[str, list[float]] = defaultdict(list)
        for value, end, name in self.res_pct:
            if frame < end:
                pct_groups[name].append(value)
        for values in pct_groups.values():
            res *= max(0.0, 1.0 - max(values) / 100.0)
        return clamp(res, 0.0, 100.0)

    def flat_arts_taken_at(self, frame: int) -> float:
        groups: dict[str, list[float]] = defaultdict(list)
        for value, end, name in self.flat_arts_taken:
            if frame < end:
                groups[name].append(value)
        return sum(max(vals) for vals in groups.values())

    def vulnerability_multiplier(self, frame: int) -> float:
        groups: dict[str, list[float]] = defaultdict(list)
        for name, entries in self.vulnerabilities.items():
            for value, end in entries:
                if frame < end:
                    groups[name].append(value)
        multiplier = 1.0
        for values in groups.values():
            multiplier *= 1.0 + max(values) / 100.0
        return multiplier

    def move_one_frame(self, frame: int) -> None:
        if not self.alive or self.move_speed <= 0:
            return
        if self.is_blocked or frame < self.sleep_until:
            return
        if frame < self.bind_until:
            return
        slow_factor = 1.0
        for value, end, _ in self.slows:
            if frame < end:
                slow_factor *= max(0.0, 1.0 - value / 100.0)
        stop_factor = 0.2 if frame < self.stop_until else 1.0
        speed_attr = max(0.1, self.move_speed * slow_factor * stop_factor)
        speed = speed_attr * self.move_multiplier
        step = speed * DT
        if self.end_x >= self.start_x:
            self.x = min(self.end_x, self.x + step)
        else:
            self.x = max(self.end_x, self.x - step)


@dataclass
class Summon:
    """A generic summoned unit that can block, take damage and attack.

    Used by the path-encounter model (M1). Deathmau5 servants will reuse it.
    """

    summon_id: str
    owner_id: str
    kind: str
    x: float
    atk: float
    defense: float
    res: float
    max_hp: float
    block_capacity: int = 1
    attack_interval_frames: int = 54
    attack_radius: float = 1.0
    hp: float = 0.0
    next_attack_frame: int = 0
    upgrade_level: int = 0
    alive: bool = True
    spawned_at: int = 0
    skill_sp: float = 0.0
    skill_active_until: int = 0
    blocked_enemy_ids: list[int] = field(default_factory=list)
    hits: int = 0
    talent_hp_threshold: float = 50.0
    talent_atk_multiplier: float = 1.0

    def __post_init__(self) -> None:
        if self.hp <= 0:
            self.hp = self.max_hp


def range_contains(op: "Operator", enemy: Enemy, frame: int) -> bool:
    rng = op.range_data_for(frame)
    if not rng:
        return True
    if rng.get("type") == "global":
        return True
    if rng.get("type") == "circle":
        radius = float(rng.get("radius", 1.0)) + enemy.hit_radius
        return math.hypot(enemy.x - op.x, enemy.y - op.y) <= radius
    if rng.get("type") == "tiles":
        for tile in rng.get("tiles", []):
            tx, ty = float(tile[0]), float(tile[1])
            if abs(enemy.x - tx) <= 0.5 + enemy.hit_radius and abs(enemy.y - ty) <= 0.5 + enemy.hit_radius:
                return True
        return False
    return True


# ---------------------------------------------------------------------------
# operator
# ---------------------------------------------------------------------------

class Operator:
    def __init__(
        self,
        op_data: dict[str, Any],
        build: Build,
        skill_id: str | None = "s3",
        *,
        skill_start_seconds: float = 0.0,
        total_frames: int = 600,
        cast_frames: Iterable[int] = (),
        deploy_frame: int = 0,
        warm_start: bool = False,
        x: float = 0.0,
        y: float = 0.0,
        rng: random.Random | None = None,
        auto_cast: bool = False,
    ) -> None:
        self.data = op_data
        self.id = op_data["id"]
        self.name = op_data["name"]
        self.build = build
        self.stats = compute_stats(op_data, build)
        # Random deployment talents (e.g. Farsight's 占卜) are rolled once
        # per simulation run so the Monte-Carlo spread reflects the roll.
        for talent in op_data.get("talents", []):
            options = talent.get("effects", {}).get("random_options")
            module_level = self.stats.get("module_level") or {}
            if options and ("talent_random_atk_pct" in module_level):
                options = [
                    {"atk_pct": float(module_level["talent_random_atk_pct"])},
                    {"attack_speed": float(module_level.get("talent_random_as", 0))},
                    {"hp_pct": 25.0},
                ]
            if options and rng is not None:
                choice = rng.choice(options)
                if choice.get("atk_pct"):
                    self.stats["panel_atk"] *= 1.0 + float(choice["atk_pct"]) / 100.0
                if choice.get("attack_speed"):
                    self.stats["attack_speed"] += float(choice["attack_speed"])
                if choice.get("hp_pct"):
                    self.stats["hp"] *= 1.0 + float(choice["hp_pct"]) / 100.0
                break
        # Goldenglow's talent 2 is a flat spell-penetration source; module Y
        # can override it (18/20, pot6 21/23), so take max rather than add.
        if any(t.get("name") == "精准导流" for t in op_data.get("talents", [])):
            talent_pen = self.talent_value("精准导流", "res_ignore_flat")
            self.stats["res_ignore_flat"] = max(float(self.stats.get("res_ignore_flat", 0.0)), float(talent_pen))
        self.x = x
        self.y = y
        self.skill_id = skill_id
        self.skill = self._find_skill(skill_id) if skill_id else None
        self.final_total_frames = total_frames
        self.skill_start_frame: int | None = None
        self.skill_end_frame: int | None = None
        self.skill_cast_count = 0
        self.skill_cast_results: list[dict[str, Any]] = []
        self.skill_intervals: list[tuple[int, int]] = []
        self._was_skill_active = False
        self.sp_max = float(self.skill.get("sp_cost", 0.0)) if self.skill else 0.0
        self.initial_sp = float(self.skill.get("initial_sp", 0.0)) if self.skill else 0.0
        initial_bonus = 0.0
        for talent in op_data.get("talents", []):
            eff = talent.get("effects", {})
            initial_bonus = float(eff.get("initial_sp_bonus", 0.0))
            if initial_bonus:
                module_level = self.stats.get("module_level") or {}
                initial_bonus = float(module_level.get(
                    "talent_initial_sp", initial_bonus
                ))
                break
        self.sp_current = (
            self.sp_max if warm_start else min(self.sp_max, self.initial_sp + initial_bonus)
        )
        self.sp_recovery = str(self.skill.get("sp_recovery", "auto")) if self.skill else "auto"
        if self.sp_recovery == "mana" and self.skill:
            self.mana_max = self.sp_max
            self.mana_min = float(self.skill.get("mana_min", 2.0))
            self.mana_current = min(self.mana_max, self.sp_current)
        self.auto_cast = bool(auto_cast)
        self.sp_regen_per_sec = float(self.skill.get("sp_regen_per_sec", 1.0)) if self.skill else 0.0
        self.sp_trigger = str(self.skill.get("sp_trigger", "manual")) if self.skill else "manual"
        self.deploy_frame = int(deploy_frame)
        self.warm_start = bool(warm_start)
        self.deployed = bool(warm_start or self.deploy_frame <= 0)
        self.requested_casts = sorted({int(f) for f in cast_frames})
        if self.skill and self.sp_trigger == "manual" and not self.requested_casts:
            # CLI/legacy fallback: cast once as soon as SP is ready.
            ready_seconds = max(
                0.0,
                (self.sp_max - self.sp_current) / max(self.sp_regen_per_sec, 1e-9),
            )
            self.requested_casts = [round_half_up(ready_seconds * FPS)]
        self.range_data = self._range_data()
        self.last_start = -10**9
        self.pending_hits: list[PendingHit] = []
        self.attack_count = 0
        self.hits_by_skill: Counter[str] = Counter()
        self.talent_procs = 0
        self.drone_hits = 0
        self.self_destructs = 0
        self.drones: list[Drone] = []
        if self.id == "goldenglow":
            # Goldenglow always has one base drone; skill drones are additive.
            normal_anim = self.data.get("attack_animations", {}).get("normal", {})
            self.drones.append(Drone(
                index=0,
                next_frame=self.deploy_frame + int(normal_anim.get("hit_delay_frames", 0)),
            ))
        self.drones_initialized = False
        self.periodic = bool(
            self.skill
            and self.skill.get("tick_interval_frames")
            and "atk_multiplier_start" in self.skill
        )
        self.next_periodic_frame: int | None = None
        self.sim: "Simulator | None" = None
        self.dm_initialized = False
        self.attack_charge_sp = 0
        self.next_attack_charges = 0
        self.stun_until = 0
        self.extra_sp_flat_procs = 0
        self.extra_sp_random_procs = 0
        self.extra_sp_total = 0.0
        self.shell_target_id: int | None = None
        self.shell_pct = 0.0
        self.first_hit_targets: set[int] = set()
        self.support_tools: list[dict[str, Any]] = []
        self.repeater_active = True
        self.random_hit_pct = 100.0

    def _find_skill(self, skill_id: str) -> dict[str, Any]:
        for skill in self.data.get("skills", []):
            if skill.get("id") == skill_id:
                return skill
        raise ValueError(f"skill {skill_id!r} not found for {self.name}")

    def _range_data(self) -> dict[str, Any]:
        if not self.skill:
            return self.data["ranges"]["normal"]
        ref = self.skill.get("range_ref", "normal")
        return self.data["ranges"].get(ref, self.data["ranges"]["normal"])

    def range_data_for(self, frame: int) -> dict[str, Any]:
        if self.skill and self.skill_active(frame):
            return self._range_data()
        return self.data["ranges"]["normal"]

    def skill_active(self, frame: int) -> bool:
        return (
            bool(self.skill)
            and self.skill_start_frame is not None
            and self.skill_end_frame is not None
            and self.skill_start_frame <= frame < self.skill_end_frame
        )

    def talent_value(self, name: str, key: str) -> float:
        talent = next((t for t in self.data.get("talents", []) if t.get("name") == name), None)
        if not talent:
            return 0.0
        value = talent.get("base_effects", {}).get(key, talent.get("effects", {}).get(key, 0.0))
        for scaling in talent.get("potential_scaling", []):
            if int(self.build.potential) >= int(scaling.get("min_potential", 999)) and key in scaling:
                value = scaling[key]
        module_level = self.stats.get("module_level")
        if module_level:
            if key == "atk_pct" and "talent_atk_pct" in module_level:
                if int(self.build.potential) >= 6 and "talent_atk_pct_pot6" in module_level:
                    value = module_level["talent_atk_pct_pot6"]
                else:
                    value = module_level["talent_atk_pct"]
            if key == "proc_chance" and "proc_chance" in module_level:
                value = module_level["proc_chance"]
            if key == "extra_hit_multiplier" and "extra_hit_multiplier" in module_level:
                value = module_level["extra_hit_multiplier"]
            if key == "extra_hit_multiplier" and "extra_multiplier" in module_level:
                if int(self.build.potential) >= 6 and "extra_multiplier_pot6" in module_level:
                    value = module_level["extra_multiplier_pot6"]
                else:
                    value = module_level["extra_multiplier"]
            if key == "element_multiplier" and "element_multiplier" in module_level:
                value = module_level["element_multiplier"]
            if key == "self_destruct_multiplier" and "self_destruct_multiplier" in module_level:
                if int(self.build.potential) >= 3 and "self_destruct_multiplier_pot3" in module_level:
                    value = module_level["self_destruct_multiplier_pot3"]
                else:
                    value = module_level["self_destruct_multiplier"]
            if key == "res_ignore_flat" and "res_ignore_flat" in module_level:
                if int(self.build.potential) >= 6 and "res_ignore_flat_pot6" in module_level:
                    value = module_level["res_ignore_flat_pot6"]
                else:
                    value = module_level["res_ignore_flat"]
        return float(value)

    def element_damage_pct(self) -> float:
        module_level = self.stats.get("module_level") or {}
        return float(module_level.get("element_damage_pct", 0.0))

    def element_multiplier(self) -> float:
        module_level = self.stats.get("module_level") or {}
        return float(module_level.get("element_multiplier", 0.0))

    def current_atk(self, frame: int, buff_book: BuffBook) -> float:
        atk_pct = buff_book.atk_pct(self, frame)
        if self.skill_active(frame) and self.skill:
            if "atk_buff_pct" in self.skill:
                module_level = self.stats.get("module_level") or {}
                buff = float(module_level.get(
                    "talent_skill_atk_pct", self.skill.get("atk_buff_pct", 0)
                ))
                atk_pct += buff
            elif self.skill_cast_count > 1:
                # e.g. Eyjafjalla S1: first cast only gives AS, later casts also give ATK%
                atk_pct += float(self.skill.get("atk_buff_pct_subsequent", 0))
        for talent in self.data.get("talents", []):
            eff = talent.get("effects", {})
            module_level = self.stats.get("module_level") or {}
            per = float(module_level.get(
                "talent_per_enemy_atk_pct", eff.get("per_enemy_atk_pct", 0.0)
            ))
            if per and self.sim is not None:
                count = sum(
                    1 for enemy in self.sim.enemies
                    if enemy.alive and enemy.in_range_by.get(self.id, False)
                )
                max_stacks = float(module_level.get(
                    "talent_max_stacks", eff.get("max_stacks", 5)
                ))
                atk_pct += min(max_stacks, count) * per
        for talent in self.data.get("talents", []):
            eff = talent.get("effects", {})
            delayed = float(eff.get("delayed_atk_pct", 0.0))
            module_level = self.stats.get("module_level") or {}
            delayed = float(module_level.get("talent_delayed_atk_pct", delayed))
            delay_s = float(module_level.get(
                "talent_delay_seconds", eff.get("delay_seconds", 20.0)
            ))
            if delayed and frame - self.deploy_frame >= round_half_up(delay_s * FPS):
                atk_pct += delayed
                break
        for talent in self.data.get("talents", []):
            eff = talent.get("effects", {})
            repeater_pct = float(eff.get("repeater_atk_pct", 0.0))
            module_level = self.stats.get("module_level") or {}
            repeater_pct = float(module_level.get("talent_atk_pct", repeater_pct))
            if repeater_pct and self.repeater_active:
                atk_pct += repeater_pct
                break
        for talent in self.data.get("talents", []):
            eff = talent.get("effects", {})
            support_pct = float(eff.get("support_atk_pct", 0.0))
            if support_pct:
                module_level = self.stats.get("module_level") or {}
                support_pct = float(module_level.get("talent_atk_pct", support_pct))
                if any(
                    tool.get("enabled", True)
                    and int(tool.get("start", 0)) <= frame < int(tool.get("end", 0))
                    and tool.get("cover_boss", True)
                    for tool in self.support_tools
                ):
                    atk_pct += support_pct
                break
        return self.stats["panel_atk"] * (1.0 + atk_pct / 100.0)

    def interval_frames(self, frame: int, buff_book: BuffBook) -> tuple[int, float]:
        active = self.skill_active(frame)
        skill = self.skill if active else None
        if skill and skill.get("attack_interval_override"):
            seconds = float(skill["attack_interval_override"])
        else:
            base = self.stats["base_interval"] + (float(skill.get("interval_delta", 0)) if skill else 0.0)
            attack_speed = self.stats["attack_speed"] + buff_book.attack_speed(self, frame)
            if skill:
                attack_speed += float(skill.get("attack_speed", 0))
            attack_speed = clamp(attack_speed, 20.0, 600.0)
            seconds = base / (attack_speed / 100.0)
        return max(1, round_half_up(seconds * FPS)), seconds

    def hit_delay_frames(self, frame: int) -> int:
        key = self.skill_id if self.skill_active(frame) and self.skill_id else "normal"
        anim = self.data.get("attack_animations", {}).get(key) or self.data.get("attack_animations", {}).get("normal", {})
        if self.skill_active(frame) and self.skill and self.skill.get("stop_attacking"):
            return int(anim.get("self_attack_hit_delay_frames", anim.get("hit_delay_frames", 0)))
        return int(anim.get("hit_delay_frames", 0))

    def init_drones(self, frame: int, enemies: list[Enemy]) -> None:
        if not self.deployed or self.id != "goldenglow":
            return
        desired = 1
        if self.skill and self.skill_active(frame):
            desired = max(1, int(self.skill.get("drones_total", 1)))
        alive = [enemy.index for enemy in enemies if enemy.alive]
        if len(self.drones) < desired:
            # A new skill releases its extra drones immediately; keep the
            # existing base drone but align it to the lock-on frame.
            for drone in self.drones:
                drone.next_frame = min(drone.next_frame, frame)
            while len(self.drones) < desired:
                index = len(self.drones)
                self.drones.append(Drone(
                    index=index,
                    next_frame=frame,
                    target_id=alive[index % len(alive)] if alive else None,
                ))
        elif len(self.drones) > desired:
            # Skill-end removes the extra units; the base drone remains.
            self.drones = self.drones[:desired]

    def regen_sp(self, frame: int) -> None:
        if not self.skill or not self.deployed or self.sp_recovery != "auto":
            return
        if self.skill_active(frame):
            return
        module_level = self.stats.get("module_level") or {}
        if frame > 0 and frame % round_half_up(6.0 * FPS) == 0:
            for talent in self.data.get("talents", []):
                extra = float(talent.get("effects", {}).get("extra_sp_per_6s", 0.0))
                if extra:
                    self.sp_current = min(self.sp_max, self.sp_current + extra)
                    self.extra_sp_flat_procs += 1
                    self.extra_sp_total += extra
                    break
            chance = float(module_level.get("extra_sp_chance", 0.0))
            if chance > 0:
                rng = getattr(self.sim, "rng", None) if self.sim else None
                if rng is not None and rng.random() < chance:
                    bonus = float(module_level.get("extra_sp_bonus", 5))
                    self.sp_current = min(self.sp_max, self.sp_current + bonus)
                    self.extra_sp_random_procs += 1
                    self.extra_sp_total += bonus
        for talent in self.data.get("talents", []):
            eff = talent.get("effects", {})
            idle_rate = float(module_level.get(
                "talent_sp_regen", eff.get("idle_sp_regen_per_sec", 0.0)
            ))
            if idle_rate and frame - self.last_start >= round_half_up(4.0 * FPS):
                self.sp_current = min(self.sp_max, self.sp_current + idle_rate / FPS)
                break
        self.sp_current = min(
            self.sp_max,
            self.sp_current + self.sp_regen_per_sec / FPS,
        )

    def record_cast(self, frame: int, status: str, sp_before: float, reason: str) -> None:
        self.skill_cast_results.append({
            "frame": frame,
            "time": frame / FPS,
            "status": status,
            "reason": reason,
            "sp_before": sp_before,
            "sp_after": self.sp_current,
        })

    def cast_skill(
        self,
        frame: int,
        enemies: list[Enemy],
        buff_book: BuffBook,
        reason: str = "manual",
    ) -> bool:
        if not self.skill:
            return False
        sp_before = self.sp_current
        if self.skill_active(frame):
            self.record_cast(frame, "fail_active", sp_before, reason)
            return False
        if self.sp_current + 1e-7 < self.sp_max:
            self.record_cast(frame, "fail_sp", sp_before, reason)
            return False

        # A cast during normal-attack windup cancels that pending normal hit.
        # Hits whose land_frame <= frame are already at the OnAttack frame and
        # still count this frame.
        self.pending_hits = [
            hit for hit in self.pending_hits
            if not (hit.skill_id == "normal" and hit.land_frame > frame)
        ]

        self.sp_current = max(0.0, self.sp_current - self.sp_max)
        self.skill_cast_count += 1
        self.skill_start_frame = frame
        duration = self.skill.get("duration")
        if duration:
            self.skill_end_frame = frame + round_half_up(float(duration) * FPS)
        elif self.skill.get("instant"):
            self.skill_end_frame = frame + 1
        else:
            self.skill_end_frame = self.final_total_frames

        self.skill_intervals.append((frame, self.skill_end_frame or frame + 1))
        self._was_skill_active = True
        stop_s = float(self.skill.get("initial_stop_seconds", 0.0)) if self.skill else 0.0
        if stop_s > 0:
            self.stun_until = max(self.stun_until, frame + round_half_up(stop_s * FPS))
        float_s = float(self.skill.get("float_seconds", 0.0)) if self.skill else 0.0
        if float_s > 0:
            targets = [
                e for e in enemies
                if e.alive and e.in_range_by.get(self.id, False)
                and e.enemy_type == "ground" and not e.float_immune
            ][: int(self.skill.get("targets", 1))]
            for enemy in targets:
                duration = float_s
                if enemy.weight > 3:
                    duration *= 0.5
                enemy.floating_until = frame + round_half_up(duration * FPS)
                enemy.is_air = True
                if self.sim is not None:
                    self.sim.float_regions.append((frame, enemy.floating_until, enemy.weight))
                self.skill_end_frame = min(
                    self.skill_end_frame or self.final_total_frames,
                    enemy.floating_until,
                )
        if self.periodic:
            self.next_periodic_frame = frame + round_half_up(
                float(self.skill.get("first_tick_offset_seconds", 0.0)) * FPS
            )
        else:
            self.next_periodic_frame = None

        # Start the first skill attack immediately; its damage still lands at
        # the skill-specific OnAttack frame. Deathmau5 skills manage their own
        # damage (S1 resummon AoE, S2 periodic ticks) and must not fire the
        # generic first attack.
        if not self.periodic and self.id != "deathmau5" and self.can_attack(frame, enemies):
            self.start_attack(frame, enemies, buff_book)
        else:
            self.last_start = frame

        self.record_cast(frame, "ok", sp_before, reason)
        if self.id == "deathmau5":
            self._deathmau5_cast_effects(frame, enemies, buff_book)
        return True

    def _deathmau5_cast_effects(self, frame: int, enemies: list[Enemy], buff_book: BuffBook) -> None:
        if self.skill_id == "s1" and self.sim is not None:
            self.sim.resummon_deathmau5(self, frame)
        elif self.skill_id == "s2" and self.skill and self.skill.get("deathmau5_sleep"):
            targets = [
                enemy for enemy in enemies
                if enemy.alive and enemy.in_range_by.get(self.id, False)
                and not enemy.immune_to_sleep
            ][: int(self.skill.get("targets", 2))]
            for enemy in targets:
                enemy.sleep_until = frame + round_half_up(float(self.skill.get("duration", 12)) * FPS)

    def cast_mana_skill(self, frame: int) -> None:
        if not self.skill or self.mana_current + 1e-9 < self.mana_min:
            return
        cost = float(self.skill.get("mana_cast_cost", 0.0))
        delay = float(self.skill.get("cast_delay_seconds", 0.0))
        if self.mana_current + 1e-9 < cost:
            return
        self.mana_current = max(0.0, self.mana_current - cost)
        self.skill_start_frame = frame + round_half_up(delay * FPS)
        if self.skill.get("instant"):
            targets = [
                e.index for e in (self.sim.enemies if self.sim else [])
                if e.alive and e.in_range_by.get(self.id, False)
            ][: int(self.skill.get("targets", 1))]
            if targets:
                extra = int(self.mana_current // 8.0)
                count = 1 + extra
                self.mana_current = max(0.0, self.mana_current - extra * 8.0)
                for i in range(count):
                    self.pending_hits.append(PendingHit(
                        source_id=self.id, skill_id="s3_blast",
                        land_frame=self.skill_start_frame + round(i * 0.45 * FPS),
                        atk=self.current_atk(frame, self.sim.buff_book) if self.sim else 0.0,
                        atk_multiplier=float(self.skill.get("atk_multiplier", 1.0)),
                        flat_add=0.0, damage_type="arts",
                        p_def=0.0, p_res=0.0, f_def=0.0, f_res=0.0,
                        damage_dealt_bonus=0.0, target_ids=targets,
                    ))
            self.skill_end_frame = self.skill_start_frame
            self.skill_intervals.append((self.skill_start_frame, self.skill_end_frame))
            self._was_skill_active = False
            return
        self.skill_end_frame = self.final_total_frames
        self.skill_intervals.append((self.skill_start_frame, self.skill_end_frame))
        self._was_skill_active = delay <= 0

    def process_casts(self, frame: int, enemies: list[Enemy], buff_book: BuffBook) -> None:
        if not self.skill or not self.deployed:
            return
        if self.sp_recovery == "mana":
            if frame in self.requested_casts and not self.skill_active(frame):
                self.cast_mana_skill(frame)
            return
        if self.sp_recovery == "attack":
            return
        if self.skill.get("engine_pending"):
            return
        if self.auto_cast and not self.skill_active(frame) and self.sp_current + 1e-7 >= self.sp_max:
            self.cast_skill(frame, enemies, buff_book, reason="auto")
            return
        if self.skill.get("next_attack"):
            if self.sp_current + 1e-7 >= self.sp_max:
                self.sp_current = max(0.0, self.sp_current - self.sp_max)
                self.next_attack_charges = min(
                    int(self.skill.get("max_charges", 1)),
                    self.next_attack_charges + 1,
                )
                self.record_cast(frame, "ok", self.sp_current, "next_attack")
            return
        if self.sp_trigger == "auto":
            if not self.skill_active(frame) and self.sp_current + 1e-7 >= self.sp_max:
                self.cast_skill(frame, enemies, buff_book, reason="auto")
        elif frame in self.requested_casts:
            self.cast_skill(frame, enemies, buff_book, reason="manual")

    def target_valid(self, enemy: "Enemy", frame: int) -> bool:
        if not enemy.alive:
            return False
        target_type = "both"
        if self.skill_active(frame) and self.skill:
            target_type = str(self.skill.get("target_type", "both"))
        if target_type == "ground_only" and enemy.enemy_type == "air":
            return False
        if target_type == "air_only" and not enemy.is_air:
            return False
        max_hp_pct = float((self.skill or {}).get("target_max_hp_pct", 0.0)) if self.skill_active(frame) and self.skill else 0.0
        if max_hp_pct and enemy.hp / enemy.max_hp * 100.0 > max_hp_pct:
            return False
        return True

    def can_attack(self, frame: int, enemies: list[Enemy]) -> bool:
        if not self.deployed:
            return False
        if frame < self.stun_until:
            return False
        if self.periodic and self.skill_active(frame):
            return False
        if self.skill_active(frame) and self.skill and self.skill.get("stop_attacking"):
            return False
        return any(self.target_valid(enemy, frame) and enemy.in_range_by.get(self.id, False) for enemy in enemies)

    def fire_periodic(self, frame: int, enemies: list[Enemy], buff_book: BuffBook) -> None:
        if not self.periodic or not self.skill or not self.skill_active(frame):
            return
        targets = [
            enemy.index for enemy in enemies
            if self.target_valid(enemy, frame) and enemy.in_range_by.get(self.id, False)
        ][: int(self.skill.get("targets", 1))]
        if not targets:
            return
        elapsed = max(0.0, (frame - self.skill_start_frame) / FPS)
        ramp_seconds = max(0.001, float(self.skill.get("ramp_seconds", 5.0)))
        t = min(1.0, elapsed / ramp_seconds)
        start = float(self.skill.get("atk_multiplier_start", 0.75))
        end = float(self.skill.get("atk_multiplier_max", 2.25))
        multiplier = lerp(start, end, t)
        self.pending_hits.append(PendingHit(
            source_id=self.id,
            skill_id=f"{self.skill_id}_tick",
            land_frame=frame,
            atk=self.current_atk(frame, buff_book),
            atk_multiplier=multiplier,
            flat_add=0.0,
            damage_type=str(self.skill.get("damage_type", "arts")),
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=float(self.stats.get("res_ignore_flat", 0.0)),
            damage_dealt_bonus=buff_book.damage_dealt_pct(self, frame),
            target_ids=targets,
        ))
        self.attack_count += 1

    def start_attack(self, frame: int, enemies: list[Enemy], buff_book: BuffBook) -> None:
        active = self.skill_active(frame)
        skill = self.skill if active else None
        target_count = int(skill.get("targets", 1)) if skill else 1
        target_ids = [
            enemy.index for enemy in enemies
            if self.target_valid(enemy, frame) and enemy.in_range_by.get(self.id, False)
        ][:target_count]

        atk = self.current_atk(frame, buff_book)
        if skill and self.id == "kalt" and skill.get("id") == "s2":
            if self.random_hit_pct < 100.0 and self.sim is not None:
                if self.sim.rng.random() * 100.0 >= self.random_hit_pct:
                    self.attack_count += 1
                    self.last_start = frame
                    return
        if active and self.skill_id == "s2" and skill and skill.get("main_hits"):
            # Eyjafjalla S2: two 185% hits on the main target, one 185% splash
            # hit on other enemies. The RES debuff is applied by resolve_hit
            # on the s2_main hit before both main hits are resolved.
            main_id = target_ids[0] if target_ids else None
            if main_id is None:
                return
            land = frame + self.hit_delay_frames(frame)
            for mult in skill["main_hits"]:
                self.pending_hits.append(PendingHit(
                    source_id=self.id, skill_id="s2_main", land_frame=land,
                    atk=atk, atk_multiplier=float(mult), flat_add=0.0,
                    damage_type="arts", p_def=0.0, p_res=0.0,
                    f_def=0.0, f_res=float(self.stats.get("res_ignore_flat", 0.0)),
                    damage_dealt_bonus=buff_book.damage_dealt_pct(self, frame),
                    target_ids=[main_id],
                ))
            for other in target_ids[1:]:
                self.pending_hits.append(PendingHit(
                    source_id=self.id, skill_id="s2_splash", land_frame=land,
                    atk=atk, atk_multiplier=float(skill.get("splash_multiplier", 1.85)),
                    flat_add=0.0, damage_type="arts", p_def=0.0, p_res=0.0,
                    f_def=0.0, f_res=float(self.stats.get("res_ignore_flat", 0.0)),
                    damage_dealt_bonus=buff_book.damage_dealt_pct(self, frame),
                    target_ids=[other],
                ))
            self.attack_count += 1
            self.last_start = frame
            return

        snapshot = PendingHit(
            source_id=self.id,
            skill_id=self.skill_id if active and self.skill_id else "normal",
            land_frame=frame + self.hit_delay_frames(frame),
            atk=atk,
            atk_multiplier=float(skill.get("atk_multiplier", 1.0)) if skill else 1.0,
            flat_add=float(skill.get("flat_add", 0.0)) if skill else 0.0,
            damage_type=str(skill.get("damage_type", "arts")) if skill else "arts",
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=float(self.stats.get("res_ignore_flat", 0.0)),
            damage_dealt_bonus=buff_book.damage_dealt_pct(self, frame),
            target_ids=target_ids,
        )
        # Tomimi-style random per-attack effects (stun / damage / splash).
        if skill and skill.get("random_effects") and self.sim is not None:
            choice = self.sim.rng.choice(skill["random_effects"])
            if "atk_multiplier" in choice:
                snapshot.atk_multiplier = float(choice["atk_multiplier"])

        # Attack-recovery "next attack" skills (e.g. Steward S1): every full
        # charge empowers the next normal attack; no extra attack is created.
        if self.next_attack_charges > 0 and self.skill:
            snapshot.skill_id = self.skill_id or "s1"
            snapshot.atk_multiplier = float(self.skill.get("atk_multiplier", 1.0))
            snapshot.flat_add = float(self.skill.get("flat_add", 0.0))
            self.next_attack_charges -= 1
        elif (
            self.sp_recovery == "attack"
            and self.skill
            and self.sp_trigger == "auto"
            and self.attack_charge_sp >= self.sp_max
        ):
            snapshot.skill_id = self.skill_id or "s1"
            snapshot.atk_multiplier = float(self.skill.get("atk_multiplier", 1.0))
            snapshot.flat_add = float(self.skill.get("flat_add", 0.0))
            self.attack_charge_sp = 0
        elif self.sp_recovery == "attack":
            self.attack_charge_sp = min(self.sp_max, self.attack_charge_sp + 1)
        self.pending_hits.append(snapshot)
        self.attack_count += 1
        self.last_start = frame
        if self.sp_recovery == "mana" and self.skill_active(frame):
            self.mana_current = max(
                0.0,
                self.mana_current - float(self.skill.get("mana_per_attack", 2.0)),
            )
            if self.mana_current + 1e-9 < self.mana_min:
                self.skill_end_frame = frame + 1


# ---------------------------------------------------------------------------
# simulator
# ---------------------------------------------------------------------------

class Simulator:
    def __init__(
        self,
        operators: list[Operator],
        enemies: list[Enemy],
        *,
        duration_seconds: float = 20.0,
        buffs: Iterable[Buff] = (),
        expected_dodge: bool = True,
        rng: random.Random | None = None,
        force_proc: str | None = None,
        record_history: bool = True,
        record_events: bool = True,
        summons: list[Summon] | None = None,
    ) -> None:
        self.operators = operators
        for op in self.operators:
            op.sim = self
        self.enemies = enemies
        self.summons = list(summons) if summons else []
        self.burn_effects: list[dict[str, Any]] = []
        self.block_windows: list[tuple[int, int]] = []
        self.float_regions: list[tuple[int, int, int]] = []
        self.cold_regions: list[tuple[int, int]] = []
        self.deathmau5_specs: dict[str, list[dict[str, Any]]] = {}
        for s in self.summons:
            self.deathmau5_specs.setdefault(s.owner_id, []).append(
                {"kind": s.kind, "x": s.x, "level": s.upgrade_level}
            )
        self.summon_deaths: list[tuple[int, str]] = []
        self.block_timeline: list[tuple[int, int, str]] = []
        self.total_frames = round_half_up(duration_seconds * FPS)
        self.expected_dodge = expected_dodge
        self.rng = rng or random.Random(0)
        self.force_proc = force_proc  # None | "always" | "never"
        self.record_history = record_history
        self.record_events = record_events
        self.buff_book = BuffBook(list(buffs) + self._collect_auras())
        self.history: list[tuple[int, float, float, float, float]] = []
        self.events: list[DamageEvent] = []
        self.cumulative = 0.0
        self.damage_this_frame = 0.0

    def roll(self, probability: float) -> bool:
        if self.force_proc == "always":
            return True
        if self.force_proc == "never":
            return False
        return self.rng.random() < probability

    def tick_elemental(self, enemy: Enemy, frame: int) -> None:
        if enemy.element_burst_until <= 0:
            return
        while (
            enemy.next_element_dot
            and enemy.next_element_dot <= frame
            and enemy.next_element_dot <= enemy.element_burst_until
        ):
            if enemy.alive:
                raw = enemy.element_dot_per_sec * enemy.elemental_vulnerability_multiplier(frame)
                absorbed = min(enemy.shield, raw)
                enemy.shield -= absorbed
                hp_damage = max(0.0, raw - absorbed)
                enemy.hp -= hp_damage
                if enemy.hp <= 0:
                    enemy.hp = 0
                    enemy.alive = False
                self.damage_this_frame += hp_damage
                if self.record_events:
                    self.events.append(DamageEvent(
                        frame=frame,
                        time=frame / FPS,
                        source_id="elemental_burst",
                        skill_id="elemental_burst",
                        target_id=enemy.index,
                        atk=0.0,
                        basic=raw,
                        damage=hp_damage,
                        absorbed=absorbed,
                        damage_type="elemental",
                    ))
            enemy.next_element_dot += FPS
        if frame >= enemy.element_burst_until:
            enemy.end_elemental_burst_if_due(frame)

    def _collect_auras(self) -> list[Buff]:
        buffs: list[Buff] = []
        for op in self.operators:
            for talent in op.data.get("talents", []):
                if talent.get("name") == "炎息":
                    value = op.talent_value("炎息", "atk_pct")
                    buffs.append(Buff(
                        source=op.id,
                        target="all_allies",
                        stat="atk_pct",
                        value=value,
                        name="炎息",
                        start_frame=0,
                        end_frame=self.total_frames,
                        stacking="max",
                        class_filter="术师",
                    ))
        return buffs

    def run(self) -> dict[str, Any]:
        for frame in range(self.total_frames):
            self.damage_this_frame = 0.0

            # elemental burst ticks + enemy movement + blocking + per-operator range
            for enemy in self.enemies:
                self.tick_elemental(enemy, frame)
                enemy.move_one_frame(frame)
                if enemy.floating_until >= 0 and frame >= enemy.floating_until:
                    enemy.floating_until = -1
                    enemy.is_air = enemy.enemy_type == "air"
            self.update_blocking(frame)
            for enemy in self.enemies:
                if enemy.floating_until >= 0 and frame < enemy.floating_until:
                    enemy.is_blocked = False
                enemy.forced_blocked = (
                    any(a <= frame < b for a, b in self.block_windows)
                    and not (frame < enemy.sleep_until)
                    and not (enemy.floating_until >= 0 and frame < enemy.floating_until)
                )
            for enemy in self.enemies:
                enemy.in_range_by = {
                    op.id: range_contains(op, enemy, frame)
                    for op in self.operators
                }
            # Talent auras that shred RES while the operator is on field.
            for op in self.operators:
                if not op.deployed:
                    continue
                for talent in op.data.get("talents", []):
                    eff = talent.get("effects", {})
                    fragile = eff.get("fragile_arts_blocked_pct")
                    module_level = op.stats.get("module_level") or {}
                    fragile = module_level.get("talent_fragile_arts_pct", fragile)
                    if fragile:
                        for enemy in self.enemies:
                            if enemy.alive and (enemy.is_blocked or enemy.forced_blocked):
                                enemy.add_vulnerability(
                                    str(talent.get("name", "fragile")),
                                    float(fragile), 2, frame,
                                )
                    pct = eff.get("res_aura_pct")
                    module_level = op.stats.get("module_level") or {}
                    pct = module_level.get("talent_res_aura_pct", pct)
                    if not pct:
                        continue
                    for enemy in self.enemies:
                        if enemy.alive and enemy.in_range_by.get(op.id, False):
                            enemy.add_res_debuff(
                                float(pct), 2, frame, str(talent.get("name", "res_aura"))
                            )
            self.process_enemy_attacks(frame)
            self.process_summon_attacks(frame)

            # operators: deployment, skill end, SP regen, cast attempts, then attacks
            for op in self.operators:
                if not op.deployed:
                    if frame < op.deploy_frame:
                        continue
                    op.deployed = True
                    if not op.warm_start:
                        op.sp_current = op.initial_sp

                if op.id == "deathmau5" and op.deployed and not op.dm_initialized:
                    op.dm_initialized = True
                    if op.skill_id == "s1":
                        for s in self.summons:
                            if s.owner_id == op.id:
                                self.deathmau5_spawn_aoe(op, s, frame)

                if op._was_skill_active and not op.skill_active(frame):
                    op.last_start = max(
                        op.last_start,
                        op.skill_end_frame if op.skill_end_frame is not None else frame,
                    )
                    stun_s = float((op.skill or {}).get("post_skill_stun_seconds", 0.0))
                    if stun_s > 0:
                        op.stun_until = frame + round_half_up(stun_s * FPS)
                    burst = float((op.skill or {}).get("end_burst_multiplier", 0.0))
                    if burst > 0:
                        targets = [
                            e.index for e in self.enemies
                            if e.alive and e.in_range_by.get(op.id, False)
                            and not (
                                (op.skill or {}).get("target_type") == "ground_only"
                                and e.is_air
                            )
                        ][: int((op.skill or {}).get("end_burst_targets", 99))]
                        if targets:
                            op.pending_hits.append(PendingHit(
                                source_id=op.id,
                                skill_id=f"{op.skill_id}_burst",
                                land_frame=frame,
                                atk=op.current_atk(frame, self.buff_book),
                                atk_multiplier=burst,
                                flat_add=0.0,
                                damage_type=str((op.skill or {}).get("damage_type", "arts")),
                                p_def=0.0, p_res=0.0, f_def=0.0, f_res=0.0,
                                damage_dealt_bonus=0.0, target_ids=targets,
                            ))
                    op._was_skill_active = False

                op.regen_sp(frame)
                op.process_casts(frame, self.enemies, self.buff_book)

                if op.periodic and op.skill_active(frame) and op.next_periodic_frame is not None:
                    while op.next_periodic_frame <= frame and op.skill_active(frame):
                        op.fire_periodic(frame, self.enemies, self.buff_book)
                        op.next_periodic_frame += int(op.skill.get("tick_interval_frames", 15))
                        if op.next_periodic_frame is None:
                            break

                if op.id == "goldenglow":
                    op.init_drones(frame, self.enemies)
                    self.process_drones(op, frame)

                due = [hit for hit in op.pending_hits if hit.land_frame <= frame]
                if due:
                    op.pending_hits = [hit for hit in op.pending_hits if hit.land_frame > frame]
                    for hit in due:
                        self.resolve_hit(hit, frame, op)

                interval, _ = op.interval_frames(frame, self.buff_book)
                if op.can_attack(frame, self.enemies) and frame >= op.last_start + interval:
                    op.start_attack(frame, self.enemies, self.buff_book)

            self.process_burns(frame)
            self.cumulative += self.damage_this_frame
            if self.record_history:
                if len(self.history) >= FPS:
                    dps = (self.cumulative - self.history[-FPS][2]) / 1.0
                else:
                    dps = 0.0
                self.history.append((frame, frame / FPS, self.cumulative, self.damage_this_frame, dps))

        return self.summary()

    def update_blocking(self, frame: int) -> None:
        """Assign one enemy per summon block slot; unblock on death."""
        summon_by_id = {s.summon_id: s for s in self.summons}
        # Clean stale assignments.
        for enemy in self.enemies:
            if not enemy.alive:
                for summon in self.summons:
                    if enemy.index in summon.blocked_enemy_ids:
                        summon.blocked_enemy_ids.remove(enemy.index)
                enemy.is_blocked = False
                enemy.blocker_summon_id = None
                continue
            if enemy.is_blocked:
                blocker = summon_by_id.get(enemy.blocker_summon_id or "")
                if blocker is None or not blocker.alive or enemy.index not in blocker.blocked_enemy_ids:
                    enemy.is_blocked = False
                    enemy.blocker_summon_id = None
            if enemy.sleep_until > frame and enemy.is_blocked:
                blocker = summon_by_id.get(enemy.blocker_summon_id or "")
                if blocker is not None and enemy.index in blocker.blocked_enemy_ids:
                    blocker.blocked_enemy_ids.remove(enemy.index)
                enemy.is_blocked = False
                enemy.blocker_summon_id = None
            if not enemy.is_blocked and enemy.can_be_blocked and frame >= enemy.sleep_until:
                for summon in self.summons:
                    if not summon.alive:
                        continue
                    if len(summon.blocked_enemy_ids) >= summon.block_capacity:
                        continue
                    if abs(enemy.x - summon.x) <= 0.5 + enemy.hit_radius:
                        enemy.is_blocked = True
                        enemy.blocker_summon_id = summon.summon_id
                        summon.blocked_enemy_ids.append(enemy.index)
                        break
        for enemy in self.enemies:
            if enemy.is_blocked != enemy.was_blocked:
                self.block_timeline.append((
                    frame,
                    enemy.index,
                    "block" if enemy.is_blocked else "unblock",
                ))
                enemy.was_blocked = enemy.is_blocked

    def process_enemy_attacks(self, frame: int) -> None:
        for enemy in self.enemies:
            if not enemy.alive or enemy.attack_damage <= 0:
                continue
            if enemy.next_attack_frame > frame:
                continue
            target: Summon | None = None
            if enemy.attack_type == "melee":
                for summon in self.summons:
                    if summon.alive and enemy.blocker_summon_id == summon.summon_id:
                        target = summon
                        break
            else:
                in_range = [
                    s for s in self.summons
                    if s.alive and abs(enemy.x - s.x) <= enemy.attack_range + enemy.hit_radius
                ]
                if in_range:
                    target = min(in_range, key=lambda s: abs(enemy.x - s.x))
            enemy.next_attack_frame = frame + max(1, enemy.attack_interval_frames)
            if target is None:
                continue
            raw = enemy.attack_damage
            if enemy.attack_damage_type == "physical":
                damage = max(0.05 * raw, raw - target.defense)
            elif enemy.attack_damage_type == "arts":
                eff_res = max(0.0, min(100.0, target.res))
                damage = max(0.05 * raw, raw * (100.0 - eff_res) / 100.0)
            else:
                damage = raw
            target.hp = max(0.0, target.hp - damage)
            if target.hp <= 0:
                target.alive = False
                self.summon_deaths.append((frame, target.summon_id))
                for enemy_ in self.enemies:
                    if enemy_.blocker_summon_id == target.summon_id:
                        enemy_.is_blocked = False
                        enemy_.blocker_summon_id = None

    def resolve_summon_hit(self, summon: Summon, enemy: Enemy, frame: int, skill_id: str) -> None:
        multiplier = 1.0
        if enemy.hp / enemy.max_hp * 100.0 < summon.talent_hp_threshold:
            multiplier = summon.talent_atk_multiplier
        hit = PendingHit(
            source_id=summon.summon_id,
            skill_id=skill_id,
            land_frame=frame,
            atk=summon.atk,
            atk_multiplier=multiplier,
            flat_add=0.0,
            damage_type="arts",
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=0.0,
            damage_dealt_bonus=0.0,
            target_ids=[enemy.index],
        )
        damage, absorbed, basic = self.compute_damage(hit, enemy, frame)
        enemy.hp -= damage
        if enemy.hp <= 0:
            enemy.hp = 0
            enemy.alive = False
        self.damage_this_frame += damage
        summon.hits += 1
        if self.record_events:
            self.events.append(DamageEvent(
                frame=frame,
                time=frame / FPS,
                source_id=summon.summon_id,
                skill_id=skill_id,
                target_id=enemy.index,
                atk=summon.atk,
                basic=basic,
                damage=damage,
                absorbed=absorbed,
                damage_type="arts",
            ))

    def process_summon_attacks(self, frame: int) -> None:
        for summon in self.summons:
            if not summon.alive or frame < summon.next_attack_frame:
                continue
            blocked = [e for e in self.enemies if e.alive and e.index in summon.blocked_enemy_ids]
            candidates = [
                e for e in self.enemies
                if e.alive and abs(e.x - summon.x) <= summon.attack_radius + e.hit_radius
            ]
            if blocked and any(e.index in summon.blocked_enemy_ids for e in blocked):
                target = blocked[0]
            elif candidates:
                target = min(candidates, key=lambda e: abs(e.x - summon.x))
            else:
                summon.next_attack_frame = frame + max(1, summon.attack_interval_frames)
                continue
            summon.next_attack_frame = frame + max(1, summon.attack_interval_frames)
            self.resolve_summon_hit(summon, target, frame, "summon")

    def deathmau5_spawn_aoe(self, op: Operator, summon: Summon, frame: int) -> None:
        targets = [
            enemy for enemy in self.enemies
            if enemy.alive and abs(enemy.x - summon.x) <= 1.5 + enemy.hit_radius
        ]
        if not targets:
            return
        multiplier = 4.5
        if op.skill and op.skill.get("deathmau5_s1_aoe_multiplier"):
            multiplier = float(op.skill["deathmau5_s1_aoe_multiplier"])
        hit = PendingHit(
            source_id=op.id,
            skill_id="s1_spawn",
            land_frame=frame,
            atk=op.current_atk(frame, self.buff_book),
            atk_multiplier=multiplier,
            flat_add=0.0,
            damage_type="arts",
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=float(op.stats.get("res_ignore_flat", 0.0)),
            damage_dealt_bonus=self.buff_book.damage_dealt_pct(op, frame),
            target_ids=[enemy.index for enemy in targets],
        )
        self.resolve_hit(hit, frame, op, allow_talent=True)

    def resummon_deathmau5(self, op: Operator, frame: int) -> None:
        self.summons = [s for s in self.summons if s.owner_id != op.id]
        specs = self.deathmau5_specs.get(op.id, [])
        if not specs:
            specs = [{"kind": "normal", "x": 1.0, "level": 0}]
        for i, spec in enumerate(specs):
            stats = deathmau5_summon_stats(str(spec["kind"]), int(spec.get("level", 0)))
            threshold = float(op.talent_value("回光黯淡", "hp_threshold_pct") or 50.0)
            talent_mult = float(op.talent_value("回光黯淡", "atk_multiplier") or 1.0)
            summon = Summon(
                summon_id=f"dm_{spec['kind']}_{i}",
                owner_id=op.id,
                kind=str(spec["kind"]),
                x=float(spec.get("x", 1.0)),
                atk=stats["atk"],
                defense=stats["defense"],
                res=stats["res"],
                max_hp=stats["max_hp"],
                block_capacity=int(stats["block"]),
                attack_interval_frames=int(stats["interval_frames"]),
                attack_radius=float(stats["attack_radius"]),
                upgrade_level=int(spec.get("level", 0)),
                spawned_at=frame,
                next_attack_frame=frame,
                talent_hp_threshold=threshold,
                talent_atk_multiplier=talent_mult,
            )
            self.summons.append(summon)
            if op.skill_id == "s1":
                self.deathmau5_spawn_aoe(op, summon, frame)

    def process_drones(self, op: Operator, frame: int) -> None:
        if op.id != "goldenglow" or not op.drones:
            return
        interval, _ = op.interval_frames(frame, self.buff_book)
        for drone in op.drones:
            if frame < drone.next_frame:
                continue
            self.drone_attack(op, drone, frame)
            drone.next_frame += max(1, interval)

    def drone_attack(self, op: Operator, drone: Drone, frame: int) -> None:
        candidates = [
            enemy for enemy in self.enemies
            if enemy.alive and enemy.in_range_by.get(op.id, False)
        ]
        if not candidates:
            return
        target = next((enemy for enemy in candidates if enemy.index == drone.target_id), candidates[0])
        if target.index != drone.target_id:
            drone.ramp = 0
            drone.target_id = target.index

        mechanics = op.data.get("drone_mechanics", {})
        module_level = op.stats.get("module_level") or {}
        initial = float(module_level.get(
            "drone_initial_multiplier", mechanics.get("initial_multiplier", 0.20)
        ))
        delta = float(mechanics.get("per_same_target_hit", 0.15))
        cap = float(module_level.get(
            "drone_max_multiplier", mechanics.get("max_multiplier", 1.10)
        ))
        cap_hits = int(mechanics.get("cap_hits", 7))
        multiplier = min(cap, initial + delta * drone.ramp)
        drone.ramp = min(cap_hits, drone.ramp + 1)

        atk = op.current_atk(frame, self.buff_book)
        normal_hit = PendingHit(
            source_id=op.id,
            skill_id="drone",
            land_frame=frame,
            atk=atk,
            atk_multiplier=multiplier,
            flat_add=0.0,
            damage_type="arts",
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=float(op.stats.get("res_ignore_flat", 0.0)),
            damage_dealt_bonus=self.buff_book.damage_dealt_pct(op, frame),
            target_ids=[target.index],
        )
        # Talent 1 only rolls while a skill is active.
        if not op.skill_active(frame):
            self.resolve_hit(normal_hit, frame, op)
            op.drone_hits += 1
            return

        # Pity: p = 1.5% * stack; at stack 40 the next attack is guaranteed.
        if drone.pity_stack >= 40:
            proc = True
        else:
            proc = self.roll(min(1.0, 0.015 * drone.pity_stack))
        if not proc:
            self.resolve_hit(normal_hit, frame, op)
            op.drone_hits += 1
            drone.pity_stack = min(40, drone.pity_stack + 1)
            return

        # Self-destruct replaces this attack's normal hit; it does not reset
        # the trait ramp (community frame-test behavior).
        sd_atk = op.current_atk(frame, self.buff_book)
        sd_mult = op.talent_value("信标的愤怒", "self_destruct_multiplier")
        sd_targets = [
            enemy for enemy in self.enemies
            if enemy.alive and math.hypot(enemy.x - target.x, enemy.y - target.y) <= 1.1
        ]
        if not sd_targets:
            sd_targets = [target]
        sd_hit = PendingHit(
            source_id=op.id,
            skill_id="self_destruct",
            land_frame=frame,
            atk=sd_atk,
            atk_multiplier=sd_mult,
            flat_add=0.0,
            damage_type="arts",
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=float(op.stats.get("res_ignore_flat", 0.0)),
            damage_dealt_bonus=self.buff_book.damage_dealt_pct(op, frame),
            target_ids=[enemy.index for enemy in sd_targets],
        )
        self.resolve_hit(sd_hit, frame, op)
        op.self_destructs += 1
        drone.pity_stack = 1
        for enemy in sd_targets:
            enemy.stop_until = max(enemy.stop_until, frame + round_half_up(0.5 * FPS))

    def process_burns(self, frame: int) -> None:
        active: list[dict[str, Any]] = []
        for burn in self.burn_effects:
            if frame >= burn["end_frame"] or not burn["enemy"].alive:
                continue
            while burn["next_frame"] <= frame and burn["next_frame"] < burn["end_frame"]:
                src = next((o for o in self.operators if o.id == burn["source"]), None)
                if src is None or not burn["enemy"].alive:
                    break
                hit = PendingHit(
                    source_id=src.id,
                    skill_id="s2_burn",
                    land_frame=frame,
                    atk=burn["per_tick"],
                    atk_multiplier=1.0,
                    flat_add=0.0,
                    damage_type="arts",
                    p_def=0.0,
                    p_res=0.0,
                    f_def=0.0,
                    f_res=0.0,
                    damage_dealt_bonus=0.0,
                    target_ids=[burn["enemy"].index],
                )
                self.resolve_hit(hit, frame, src, allow_talent=False)
                burn["next_frame"] += FPS
            if frame < burn["end_frame"] and burn["enemy"].alive:
                active.append(burn)
        self.burn_effects = active

    def resolve_hit(self, hit: PendingHit, frame: int, source: Operator, allow_talent: bool = True) -> None:
        targets = [self.enemies[i] for i in hit.target_ids if 0 <= i < len(self.enemies) and self.enemies[i].alive]
        for enemy in targets:
            for talent in source.data.get("talents", []):
                eff = talent.get("effects", {})
                air_pct = eff.get("fragile_air_pct")
                module_level = source.stats.get("module_level") or {}
                air_pct = module_level.get("fragile_air_pct", air_pct)
                if air_pct and enemy.is_air:
                    enemy.add_vulnerability(
                        str(talent.get("name", "fragile_air")),
                        float(air_pct), 2, frame,
                    )
            # Eyjafjalla S2: main target gets -25% RES for 6s before the hit.
            if source.id == "eyjafjalla" and hit.skill_id == "s2_main":
                enemy.add_res_debuff(25.0, round_half_up(6.0 * FPS), frame, "点燃")
            # Logos talent 2 is deterministic and applies to the current hit.
            if source.id == "logos" and hit.damage_type == "arts":
                enemy.add_res_debuff(-10.0, round_half_up(5.0 * FPS), frame, "剜魂具辞")
                enemy.add_flat_arts_taken(
                    source.talent_value("剜魂具辞", "flat_arts_damage_taken"),
                    round_half_up(5.0 * FPS),
                    frame,
                    "剜魂具辞",
                )
            # Deathmau5 second talent + X module blocked-target multiplier.
            if source.id == "deathmau5":
                hp_pct = enemy.hp / enemy.max_hp * 100.0
                threshold = source.talent_value("回光黯淡", "hp_threshold_pct") or 50.0
                talent_mult = source.talent_value("回光黯淡", "atk_multiplier") or 1.0
                if hp_pct < threshold:
                    hit.atk_multiplier *= talent_mult
                module_level = source.stats.get("module_level") or {}
                blocked_mult = module_level.get("blocked_target_atk_multiplier")
                if blocked_mult and (enemy.blocker_summon_id or enemy.forced_blocked):
                    blocker = next(
                        (s for s in self.summons
                         if s.summon_id == enemy.blocker_summon_id and s.owner_id == "deathmau5"),
                        None,
                    )
                    if blocker is not None or enemy.forced_blocked:
                        hit.atk_multiplier *= float(blocked_mult)
            # First-hit-per-enemy bonuses (Aroma).
            if hit.skill_id != "talent_shell":
                for talent in source.data.get("talents", []):
                    eff = talent.get("effects", {})
                    if "first_hit_bonus_pct" not in eff:
                        continue
                    module_level = source.stats.get("module_level") or {}
                    bonus = float(module_level.get(
                        "first_hit_bonus_pct", eff["first_hit_bonus_pct"]
                    ))
                    if enemy.index not in source.first_hit_targets:
                        source.first_hit_targets.add(enemy.index)
                        hit.atk_multiplier *= 1.0 + bonus / 100.0
                        float_s = float(eff.get("first_hit_float_seconds", 0.0))
                        if float_s > 0 and enemy.enemy_type == "ground" and not enemy.float_immune:
                            enemy.floating_until = frame + round_half_up(float_s * FPS)
                            enemy.is_air = True
                            skill_data = next(
                                (s for s in source.data.get("skills", [])
                                 if s.get("id") == source.skill_id), {}
                            )
                            landing = float(skill_data.get("float_landing_multiplier", 0.0))
                            if landing > 0:
                                landing_targets = int(skill_data.get("landing_targets", 1))
                                target_ids = [
                                    e.index for e in self.enemies
                                    if e.alive and e.in_range_by.get(source.id, False)
                                ][:landing_targets]
                                source.pending_hits.append(PendingHit(
                                    source_id=source.id,
                                    skill_id=f"{source.skill_id}_landing",
                                    land_frame=enemy.floating_until,
                                    atk=source.current_atk(frame, self.buff_book),
                                    atk_multiplier=landing,
                                    flat_add=0.0, damage_type="arts",
                                    p_def=0.0, p_res=0.0, f_def=0.0, f_res=0.0,
                                    damage_dealt_bonus=0.0, target_ids=target_ids or [enemy.index],
                                ))
                    break

            # Execute-style talent: bonus damage below a HP threshold.
            for talent in source.data.get("talents", []):
                eff = talent.get("effects", {})
                threshold = float(eff.get("execute_below_pct", 0.0))
                bonus = float(eff.get("execute_bonus_pct", 0.0))
                module_level = source.stats.get("module_level") or {}
                threshold = float(module_level.get("execute_below_pct", threshold))
                bonus = float(module_level.get("execute_bonus_pct", bonus))
                if threshold and bonus and enemy.hp / enemy.max_hp * 100.0 < threshold:
                    hit.atk_multiplier *= 1.0 + bonus / 100.0
                    break
            # Xielv S2: each attack triggers one soundburst per active tool.
            if source.id == "xielv" and hit.skill_id == "s2":
                skill_data = next(
                    (s for s in source.data.get("skills", []) if s.get("id") == "s2"), {}
                )
                burst_mult = float(skill_data.get("soundburst_multiplier", 0.25))
                for tool in source.support_tools:
                    if not tool.get("enabled", True) or not tool.get("cover_boss", True):
                        continue
                    if int(tool.get("start", 0)) <= frame < int(tool.get("end", 0)):
                        source.pending_hits.append(PendingHit(
                            source_id=source.id, skill_id="s2_soundburst",
                            land_frame=frame, atk=hit.atk,
                            atk_multiplier=burst_mult, flat_add=0.0,
                            damage_type="arts", p_def=0.0, p_res=0.0,
                            f_def=0.0, f_res=0.0, damage_dealt_bonus=0.0,
                            target_ids=[enemy.index],
                        ))
            # Aphrisa S3: attacks passing a repeater deal extra 30% ATK.
            if source.id == "aphrisa" and hit.skill_id == "s3" and source.repeater_active:
                skill_data = next(
                    (s for s in source.data.get("skills", []) if s.get("id") == "s3"), {}
                )
                extra_mult = float(skill_data.get("repeater_extra_multiplier", 0.3))
                source.pending_hits.append(PendingHit(
                    source_id=source.id, skill_id="s3_repeater",
                    land_frame=frame, atk=hit.atk,
                    atk_multiplier=extra_mult, flat_add=0.0,
                    damage_type="arts", p_def=0.0, p_res=0.0,
                    f_def=0.0, f_res=0.0, damage_dealt_bonus=0.0,
                    target_ids=[enemy.index],
                ))
            # Kalt S2 applies 1s cold; a second application freezes.
            if source.id == "kalt" and hit.skill_id == "s2" and enemy.alive:
                if frame < enemy.cold_until:
                    enemy.freeze_until = frame + FPS
                    enemy.cold_until = -1
                    if source.sim is not None:
                        source.sim.cold_regions.append((frame, enemy.freeze_until))
                else:
                    enemy.cold_until = frame + FPS
                    if source.sim is not None:
                        source.sim.cold_regions.append((frame, enemy.cold_until))
            damage, absorbed, basic = self.compute_damage(hit, enemy, frame)
            enemy.hp -= damage
            if enemy.hp <= 0:
                enemy.hp = 0
                enemy.alive = False
            self.damage_this_frame += damage
            source.hits_by_skill[hit.skill_id] += 1
            if self.record_events:
                self.events.append(DamageEvent(
                    frame=frame,
                    time=frame / FPS,
                    source_id=hit.source_id,
                    skill_id=hit.skill_id,
                    target_id=enemy.index,
                    atk=hit.atk,
                    basic=basic,
                    damage=damage,
                    absorbed=absorbed,
                    damage_type=hit.damage_type,
                ))

            # Generic talent-based RES debuff (e.g. Nightingale/Ifrit-style
            # "attacks reduce RES" talents). Applied after the current hit.
            if allow_talent and source.data:
                for talent in source.data.get("talents", []):
                    eff = talent.get("effects", {})
                    if "res_debuff_pct" in eff:
                        module_level = source.stats.get("module_level") or {}
                        value = float(module_level.get(
                            "talent_res_debuff_pct", eff["res_debuff_pct"]
                        ))
                        enemy.add_res_debuff(
                            value,
                            round_half_up(float(eff.get("res_debuff_seconds", 1.0)) * FPS),
                            frame,
                            str(talent.get("name", "res_debuff")),
                        )
                for sk in source.data.get("skills", []):
                    if sk.get("id") == hit.skill_id and "res_debuff_pct" in sk:
                        enemy.add_res_debuff(
                            float(sk["res_debuff_pct"]),
                            round_half_up(float(sk.get("res_debuff_seconds", 1.0)) * FPS),
                            frame,
                            str(sk.get("name", "skill_res_debuff")),
                        )
                    if sk.get("id") == hit.skill_id and "def_debuff_flat" in sk:
                        enemy.add_def_debuff(
                            float(sk["def_debuff_flat"]),
                            round_half_up(float(sk.get("def_debuff_seconds", 3.0)) * FPS),
                            frame,
                            str(sk.get("name", "skill_def_debuff")),
                        )
                    if sk.get("id") == hit.skill_id and "burn_pct" in sk:
                        self.burn_effects.append({
                            "source": source.id,
                            "enemy": enemy,
                            "per_tick": source.current_atk(frame, self.buff_book)
                                        * float(sk["burn_pct"]) / 100.0,
                            "next_frame": frame + FPS,
                            "end_frame": frame + round_half_up(float(sk.get("burn_seconds", 3.0)) * FPS) + 1,
                        })

            # Ceobe talent "剥壳": extra arts damage based on target DEF.
            if hit.skill_id != "talent_shell":
                for talent in source.data.get("talents", []):
                    if "def_scaling_arts_pct" not in talent.get("effects", {}):
                        continue
                    module_level = source.stats.get("module_level") or {}
                    base_pct = float(module_level.get(
                        "shell_pct", talent["effects"]["def_scaling_arts_pct"]
                    ))
                    max_pct = float(module_level.get("shell_max_pct", base_pct))
                    if source.shell_target_id == enemy.index:
                        source.shell_pct = min(max_pct, source.shell_pct + 5.0)
                    else:
                        source.shell_target_id = enemy.index
                        source.shell_pct = base_pct
                    extra = enemy.effective_def(frame) * source.shell_pct / 100.0
                    if extra > 0 and enemy.alive:
                        source.pending_hits.append(PendingHit(
                            source_id=source.id, skill_id="talent_shell",
                            land_frame=frame + 1, atk=extra,
                            atk_multiplier=1.0, flat_add=0.0,
                            damage_type="arts", p_def=0.0, p_res=0.0,
                            f_def=0.0, f_res=0.0, damage_dealt_bonus=0.0,
                            target_ids=[enemy.index],
                        ))
                    break

            # Logos Δ trait: spell damage applies necrosis EP equal to 8% of
            # the damage dealt. EP is locked during an active burst.
            if source.id == "logos" and hit.damage_type == "arts":
                ep_amount = (damage + absorbed) * source.element_damage_pct()
                if ep_amount > 0:
                    enemy.add_elemental_damage(ep_amount, frame)

            if allow_talent and source.id == "logos" and hit.damage_type == "arts":
                self.maybe_logos_extra(source, enemy, frame)

            # Ifrit Δ module: simplified burn-burst elemental follow-up.
            # We treat an active S2 burn as the burn-burst window.
            if source.id == "ifrit" and hit.skill_id == "s2":
                module_level = source.stats.get("module_level") or {}
                pct = float(module_level.get("burn_element_pct", 0.0))
                burning = any(
                    b["enemy"] is enemy and frame < b["end_frame"]
                    for b in self.burn_effects
                )
                if pct > 0 and burning and enemy.alive:
                    source.pending_hits.append(PendingHit(
                        source_id=source.id, skill_id="s2_element",
                        land_frame=frame + 1,
                        atk=source.current_atk(frame, self.buff_book),
                        atk_multiplier=pct / 100.0,
                        flat_add=0.0, damage_type="elemental",
                        p_def=0.0, p_res=0.0, f_def=0.0, f_res=0.0,
                        damage_dealt_bonus=0.0, target_ids=[enemy.index],
                    ))

    def maybe_logos_extra(self, source: Operator, primary: Enemy, frame: int) -> None:
        probability = source.talent_value("语汇演化", "proc_chance")
        if not self.roll(probability):
            return
        candidates = [
            enemy for enemy in self.enemies
            if enemy.alive and enemy.in_range_by.get(source.id, False)
        ]
        if not candidates:
            return
        if self.force_proc == "always":
            target = primary if primary.alive else candidates[0]
        else:
            target = self.rng.choice(candidates)

        extra_hit = PendingHit(
            source_id=source.id,
            skill_id="talent1",
            land_frame=frame,
            atk=source.current_atk(frame, self.buff_book),
            atk_multiplier=source.talent_value("语汇演化", "extra_hit_multiplier"),
            flat_add=0.0,
            damage_type="arts",
            p_def=0.0,
            p_res=0.0,
            f_def=0.0,
            f_res=float(source.stats.get("res_ignore_flat", 0.0)),
            damage_dealt_bonus=self.buff_book.damage_dealt_pct(source, frame),
            target_ids=[target.index],
        )
        source.talent_procs += 1
        target.stop_until = max(target.stop_until, frame + round_half_up(0.8 * FPS))
        # The extra hit is a separate projectile, but spine_events does not
        # expose its travel time; model it on the same hit frame and do not
        # allow it to recursively trigger another talent check.
        self.resolve_hit(extra_hit, frame, source, allow_talent=False)

        # Δ module: if the extra-hit target is in necrosis burst, add the
        # listed elemental damage (40%/60% ATK at module stages 2/3).
        elem_mult = source.element_multiplier()
        if elem_mult > 0 and target.alive and target.is_elemental_burst(frame):
            self.resolve_hit(PendingHit(
                source_id=source.id,
                skill_id="talent_element",
                land_frame=frame,
                atk=source.current_atk(frame, self.buff_book),
                atk_multiplier=elem_mult,
                flat_add=0.0,
                damage_type="elemental",
                p_def=0.0, p_res=0.0, f_def=0.0, f_res=0.0,
                damage_dealt_bonus=self.buff_book.damage_dealt_pct(source, frame),
                target_ids=[target.index],
            ), frame, source, allow_talent=False)

    def compute_damage(self, hit: PendingHit, enemy: Enemy, frame: int) -> tuple[float, float, float]:
        basic = hit.atk * hit.atk_multiplier + hit.flat_add
        if hit.damage_type == "arts":
            basic += enemy.flat_arts_taken_at(frame)

        if hit.damage_type == "physical":
            eff_def = max(0.0, (1.0 - hit.p_def / 100.0) * (enemy.effective_def(frame) - hit.f_def))
            damage = max(0.05 * basic, basic - eff_def)
        elif hit.damage_type == "arts":
            eff_res = clamp((1.0 - hit.p_res / 100.0) * (enemy.current_res(frame) - hit.f_res), 0.0, 100.0)
            damage = max(0.05 * basic, basic * (100.0 - eff_res) / 100.0)
        elif hit.damage_type == "elemental":
            # Elemental damage bypasses DEF/RES; separate from true damage
            # because it has its own vulnerability channel.
            damage = basic
            damage *= enemy.elemental_vulnerability_multiplier(frame)
        else:
            damage = basic

        if hit.damage_type != "elemental":
            damage *= enemy.vulnerability_multiplier(frame)
        damage *= 1.0 + hit.damage_dealt_bonus / 100.0
        damage *= max(0.0, 1.0 - enemy.damage_reduction_pct / 100.0)
        if hit.damage_type == "physical":
            damage *= max(0.0, 1.0 - enemy.physical_damage_reduction_pct / 100.0)

        if self.expected_dodge and hit.damage_type != "elemental":
            damage *= max(0.0, 1.0 - enemy.dodge_pct / 100.0)
        elif self.expected_dodge:
            # For a future seeded RNG mode; expected_dodge=False plus rng is not
            # wired into the CLI yet, but keep the branch explicit.
            damage *= 1.0

        absorbed = min(enemy.shield, damage)
        enemy.shield -= absorbed
        hp_damage = max(0.0, damage - absorbed)
        return hp_damage, absorbed, basic

    def summary(self) -> dict[str, Any]:
        hits_by_skill: Counter[str] = Counter()
        for op in self.operators:
            hits_by_skill.update(op.hits_by_skill)
        damage_by_type: dict[str, float] = defaultdict(float)
        elemental_burst_damage = 0.0
        for event in self.events:
            damage_by_type[event.damage_type] += event.damage
            if event.skill_id == "elemental_burst":
                elemental_burst_damage += event.damage
        first = self.events[0] if self.events else None
        last = self.events[-1] if self.events else None
        return {
            "frames": self.total_frames,
            "duration": self.total_frames / FPS,
            "operators": [
                {
                    "id": op.id,
                    "name": op.name,
                    "name_en": op.data.get("name_en", op.id),
                    "build": {
                        "elite": op.build.elite,
                        "level": op.build.level,
                        "potential": op.build.potential,
                        "trust_percent": op.build.trust_percent,
                        "module": op.build.module,
                    },
                    "stats": {
                        "panel_atk": op.stats["panel_atk"],
                        "base_atk": op.stats["base_atk"],
                        "potential_atk": op.stats["potential_atk"],
                        "trust_atk": op.stats["trust_atk"],
                        "module_atk": op.stats["module_atk"],
                        "base_interval": op.stats["base_interval"],
                    },
                    "attack_starts": op.attack_count,
                    "hits_by_skill": dict(op.hits_by_skill),
                    "talent_procs": op.talent_procs,
                    "drone_hits": op.drone_hits,
                    "self_destructs": op.self_destructs,
                    "extra_sp_flat_procs": op.extra_sp_flat_procs,
                    "extra_sp_random_procs": op.extra_sp_random_procs,
                    "extra_sp_total": op.extra_sp_total,
                }
                for op in self.operators
            ],
            "enemy_count": len(self.enemies),
            "casts": list(self.operators[0].skill_cast_results) if self.operators else [],
            "skill_intervals": list(self.operators[0].skill_intervals) if self.operators else [],
            "damage_frames": [event.frame for event in self.events],
            "event_damage_total": sum(event.damage for event in self.events),
            "damage_by_type": dict(damage_by_type),
            "elemental_burst_damage": elemental_burst_damage,
            "total_damage": self.cumulative,
            "dps": self.cumulative / (self.total_frames / FPS) if self.total_frames else 0.0,
            "first_hit": None if first is None else {
                "frame": first.frame,
                "time": first.time,
                "atk": first.atk,
                "damage": first.damage,
                "skill_id": first.skill_id,
            },
            "last_hit": None if last is None else {
                "frame": last.frame,
                "time": last.time,
                "damage": last.damage,
                "skill_id": last.skill_id,
            },
            "hits_by_skill": dict(hits_by_skill),
            "summon_hits": {s.summon_id: s.hits for s in self.summons},
            "summon_deaths": list(self.summon_deaths),
            "summon_final_state": {
                s.summon_id: {"alive": s.alive, "hp": round(s.hp, 3)}
                for s in self.summons
            },
            "block_timeline": list(self.block_timeline),
            "float_regions": list(self.float_regions),
            "cold_regions": list(self.cold_regions),
        }


# ---------------------------------------------------------------------------
# plotting (Pillow fallback; no matplotlib dependency)
# ---------------------------------------------------------------------------

def plot_history(history: list[tuple[int, float, float, float, float]], path: str, title: str, skill_end: float | None = None) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception as exc:  # pragma: no cover
        print(f"[plot] Pillow unavailable: {exc}", file=sys.stderr)
        return False

    if not history:
        return False
    width, height = 1200, 800
    margin_l, margin_r, margin_t, margin_b = 80, 40, 70, 50
    plot_w = width - margin_l - margin_r
    plot_h = 280
    top_y = margin_t
    bottom_y = margin_t + plot_h + 100

    max_t = max(item[1] for item in history) or 1.0
    max_damage = max(item[2] for item in history) or 1.0
    max_dps = max(item[4] for item in history) or 1.0

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()

    def x_of(t: float) -> float:
        return margin_l + (t / max_t) * plot_w

    def y_of(value: float, max_value: float, y0: float, h: float) -> float:
        return y0 + h - (value / max_value) * h

    # grid and axes for cumulative
    for i in range(6):
        value = max_damage * i / 5
        y = y_of(value, max_damage, top_y, plot_h)
        draw.line((margin_l, y, width - margin_r, y), fill=(225, 225, 225))
        draw.text((12, y - 5), f"{value:,.0f}", fill=(80, 80, 80), font=font)
    for i in range(6):
        t = max_t * i / 5
        x = x_of(t)
        draw.line((x, top_y, x, top_y + plot_h), fill=(235, 235, 235))
        draw.text((x - 10, top_y + plot_h + 8), f"{t:.1f}", fill=(80, 80, 80), font=font)

    draw.line((margin_l, top_y, margin_l, top_y + plot_h), fill=(0, 0, 0))
    draw.line((margin_l, top_y + plot_h, width - margin_r, top_y + plot_h), fill=(0, 0, 0))
    draw.text((margin_l, 30), title, fill=(0, 0, 0), font=font)
    draw.text((margin_l, top_y + plot_h + 28), "Time (s)", fill=(0, 0, 0), font=font)
    draw.text((margin_l, top_y - 18), "Cumulative damage", fill=(0, 0, 0), font=font)

    points = [(x_of(t), y_of(cum, max_damage, top_y, plot_h)) for _, t, cum, _, _ in history]
    if len(points) >= 2:
        draw.line(points, fill=(30, 100, 220), width=2)

    # DPS panel
    for i in range(6):
        value = max_dps * i / 5
        y = y_of(value, max_dps, bottom_y, plot_h)
        draw.line((margin_l, y, width - margin_r, y), fill=(235, 235, 235))
        draw.text((12, y - 5), f"{value:,.0f}", fill=(80, 80, 80), font=font)
    for i in range(6):
        t = max_t * i / 5
        x = x_of(t)
        draw.line((x, bottom_y, x, bottom_y + plot_h), fill=(235, 235, 235))
    draw.line((margin_l, bottom_y, margin_l, bottom_y + plot_h), fill=(0, 0, 0))
    draw.line((margin_l, bottom_y + plot_h, width - margin_r, bottom_y + plot_h), fill=(0, 0, 0))
    draw.text((margin_l, bottom_y - 18), "DPS (1s rolling window)", fill=(0, 0, 0), font=font)

    dps_points = [(x_of(t), y_of(dps, max_dps, bottom_y, plot_h)) for _, t, _, _, dps in history]
    if len(dps_points) >= 2:
        draw.line(dps_points, fill=(230, 130, 30), width=2)

    if skill_end is not None and skill_end < max_t:
        x = x_of(skill_end)
        draw.line((x, top_y, x, bottom_y + plot_h), fill=(150, 150, 150), width=1)
        draw.text((x + 3, top_y + 4), "skill end", fill=(120, 120, 120), font=font)

    image.save(path)
    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_operator(data: dict[str, Any], args: argparse.Namespace, rng: random.Random | None = None) -> Operator:
    op_data = next((op for op in data["operators"] if op["id"] == args.operator or op["name"] == args.operator), None)
    if op_data is None:
        raise SystemExit(f"operator {args.operator!r} not found")
    build = Build(
        elite=args.elite,
        level=args.level,
        potential=args.potential,
        trust_percent=args.trust,
        module=args.module,
    )
    op = Operator(
        op_data,
        build,
        skill_id=None if args.skill == "none" else args.skill,
        skill_start_seconds=args.skill_start,
        total_frames=round_half_up(args.duration * FPS),
        cast_frames=getattr(args, "cast_frames", []),
        deploy_frame=int(getattr(args, "deploy_frame", 0)),
        warm_start=bool(getattr(args, "warm_start", False)),
        rng=rng,
        auto_cast=bool(getattr(args, "auto_cast", False)),
    )
    op.support_tools = list(getattr(args, "xielv_tools", []) or [])
    op.repeater_active = bool(getattr(args, "aphrisa_repeater", True))
    op.random_hit_pct = float(getattr(args, "random_hit_pct", 100.0))
    return op


def deathmau5_summon_stats(kind: str, level: int) -> dict[str, float]:
    """Servant stats from PRTS. Normal: 0/1; special: 0..6."""
    base_atk, base_hp, base_def = 308.0, 1850.0, 255.0
    level = int(level)
    if kind == "normal":
        level = min(1, max(0, level))
        return {
            "atk": base_atk * (1.0 + 1.0 * level),
            "max_hp": base_hp * (1.0 + 1.0 * level),
            "defense": base_def * (1.0 + 0.4 * level),
            "res": 10.0,
            "block": 1 + level,
            "interval_frames": 54,
            "attack_radius": 1.0,
        }
    level = min(6, max(0, level))
    return {
        "atk": base_atk * (3.0 + 0.8 * level),
        "max_hp": base_hp * (3.0 + 0.8 * level),
        "defense": base_def * (2.0 + 0.4 * level),
        "res": 20.0,
        "block": 2 + (1 if level >= 3 else 0) + (1 if level >= 6 else 0),
        "interval_frames": 75,
        "attack_radius": 1.0 + (1 if level >= 3 else 0) + (1 if level >= 6 else 0),
    }


def build_deathmau5_summons(operator: "Operator", args: argparse.Namespace) -> list[Summon]:
    skill = getattr(args, "skill", "s3")
    normal_count = int(getattr(args, "dm_normal_count", None) or (2 if skill == "s3" else 3))
    special_count = int(getattr(args, "dm_special_count", None) or (1 if skill == "s3" else 0))
    normal_level = int(getattr(args, "dm_normal_level", 0))
    special_level = int(getattr(args, "dm_special_level", 0))
    threshold = float(operator.talent_value("回光黯淡", "hp_threshold_pct") or 50.0)
    talent_mult = float(operator.talent_value("回光黯淡", "atk_multiplier") or 1.0)
    # Stationary boss sits at x=1.0; servants share the tile for M2.
    x = 1.0
    summons: list[Summon] = []
    for i in range(normal_count):
        stats = deathmau5_summon_stats("normal", normal_level)
        summons.append(Summon(
            summon_id=f"dm_normal_{i}",
            owner_id="deathmau5",
            kind="normal",
            x=x,
            atk=stats["atk"],
            defense=stats["defense"],
            res=stats["res"],
            max_hp=stats["max_hp"],
            block_capacity=int(stats["block"]),
            attack_interval_frames=int(stats["interval_frames"]),
            attack_radius=float(stats["attack_radius"]),
            upgrade_level=normal_level,
            talent_hp_threshold=threshold,
            talent_atk_multiplier=talent_mult,
        ))
    for i in range(special_count):
        stats = deathmau5_summon_stats("special", special_level)
        summons.append(Summon(
            summon_id="dm_special_0",
            owner_id="deathmau5",
            kind="special",
            x=x,
            atk=stats["atk"],
            defense=stats["defense"],
            res=stats["res"],
            max_hp=stats["max_hp"],
            block_capacity=int(stats["block"]),
            attack_interval_frames=int(stats["interval_frames"]),
            attack_radius=float(stats["attack_radius"]),
            upgrade_level=special_level,
            talent_hp_threshold=threshold,
            talent_atk_multiplier=talent_mult,
        ))
    return summons


def run_deathmau5_v2(data: dict[str, Any], args: argparse.Namespace, runs: int = 1) -> dict[str, Any]:
    """Parametric Deathmau5 calculator (v2).

    Deterministic timeline model; no RNG, no path simulation.
    Returns the same shape as Simulator-based run_simulation.
    """
    import numpy as np  # already imported at module top, kept local for clarity

    operator = build_operator(data, args)
    enemies = build_enemies(data, args)
    enemy = enemies[0]
    frames = round_half_up(args.duration * FPS)
    times = np.array([f / FPS for f in range(frames)], dtype=float)

    body_atk = float(operator.stats["panel_atk"])
    res = float(enemy.current_res(0))
    res_ignore = float(operator.stats.get("res_ignore_flat", 0.0))
    eff_res = max(0.0, min(100.0, res - res_ignore))
    arts_mult = (100.0 - eff_res) / 100.0
    threshold = float(operator.talent_value("回光黯淡", "hp_threshold_pct") or 50.0)
    talent_mult = float(operator.talent_value("回光黯淡", "atk_multiplier") or 1.0)
    module_level = operator.stats.get("module_level") or {}
    blocked_mult = float(module_level.get("blocked_target_atk_multiplier", 1.0))
    kill_buff = float(module_level.get("on_kill_atk_buff_pct", 0.0))
    boss_hp = float(enemy.max_hp)

    def parse_intervals(text: str) -> list[tuple[int, int]]:
        intervals: list[tuple[int, int]] = []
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
                f = int(float(part))
                intervals.append((f, frames))
        return intervals or [(0, frames)]

    block_intervals = parse_intervals(getattr(args, "dm_block_intervals", "") or "")
    special_level = int(getattr(args, "dm_special_level", 0) or 0)
    special_sp = float(getattr(args, "dm_special_sp", 15) or 15)
    s1_bursts = int(getattr(args, "dm_s1_bursts", 3) or 3)
    minion_hp = float(getattr(args, "dm_minion_hp", 0.0) or 0.0)
    minion_spawn = int(round(float(getattr(args, "dm_minion_spawn", 0.0) or 0.0) * FPS))
    servant_hits = int(getattr(args, "dm_servant_hits", 0) or 0)
    boss_interval = float(getattr(args, "dm_boss_attack_interval", 2.0) or 2.0)

    skill_id = getattr(args, "skill", "s3")
    special_stats = deathmau5_summon_stats("special", special_level)
    special_atk = special_stats["atk"]
    special_interval = special_stats["interval_frames"]
    # special skill: 怨火缠身 120% atk per second, 8s duration, 15 SP auto.
    special_skill_active = 8 * FPS
    special_skill_recharge = 15 * FPS
    first_skill_frame = round((15.0 - special_sp) * FPS)

    def is_blocked(frame: int) -> bool:
        for a, b in block_intervals:
            if a <= frame < b:
                return True
        return False

    def death_frame_from_hits() -> int:
        if servant_hits <= 0:
            return frames
        # first blocked frame is the servant's engage time.
        engage = next((a for a, _ in block_intervals), 0)
        return engage + servant_hits * round(boss_interval * FPS)

    special_death = death_frame_from_hits()

    # Minion dies when its HP is exhausted by special skill + body S3 damage.
    # Body S3 AoE is 800% once at cast; keep it simple: only special skill hits
    # the minion for the kill timeline, plus a configurable body S3 splash.
    minion_death = frames
    if minion_hp > 0 and skill_id == "s3":
        # special skill DPS per frame: 1.2 * special_atk / 30 (once active)
        special_dps_per_frame = 1.2 * special_atk / FPS
        # body S3 AoE 800% is treated as an instant minion hit at first cast.
        first_cast = round(((operator.skill.get("sp_cost", 16) - operator.skill.get("initial_sp", 5)) / 1.0) * FPS) if operator.skill else 0
        s3_aoe = 8.0 * body_atk * arts_mult
        remaining = minion_hp - s3_aoe if first_cast >= minion_spawn else minion_hp
        if remaining > 0:
            active_from = max(minion_spawn, first_skill_frame)
            t = active_from
            acc = 0.0
            while t < frames:
                # 8s active / 15s cycle
                cycle = t % (special_skill_recharge)
                if cycle < special_skill_active:
                    acc += special_dps_per_frame
                if acc >= remaining:
                    minion_death = t
                    break
                t += 1
        else:
            minion_death = first_cast
    kill_buff_start = minion_death if minion_death < frames else -1
    kill_buff_end = kill_buff_start + round(10.0 * FPS) if kill_buff_start >= 0 else -1

    def atk_at(frame: int, base: float) -> float:
        mult = 1.0
        if is_blocked(frame):
            mult *= blocked_mult
        if kill_buff > 0 and kill_buff_start <= frame < kill_buff_end:
            mult *= 1.0 + kill_buff / 100.0
        return base * mult

    def boss_ratio(frame: int, cum: float) -> float:
        return max(0.0, (boss_hp - cum) / boss_hp * 100.0)

    body_hits = np.zeros(frames, dtype=float)
    special_hits = np.zeros(frames, dtype=float)
    special_skill_hits = np.zeros(frames, dtype=float)
    s1_burst_hits = np.zeros(frames, dtype=float)
    s3_aoe_hits = np.zeros(frames, dtype=float)

    # Body normal attacks.
    interval = round(float(operator.data["attributes"]["base_attack_interval"]) * FPS)
    hit_delay = int(operator.data.get("attack_animations", {}).get("normal", {}).get("hit_delay_frames", 20))
    next_body = operator.deploy_frame + hit_delay if not operator.warm_start else hit_delay
    cum = 0.0
    while next_body < frames:
        ratio = boss_ratio(next_body, cum)
        mult = talent_mult if ratio < threshold else 1.0
        atk = atk_at(next_body, body_atk)
        dmg = max(0.05 * atk * mult, atk * mult * arts_mult)
        body_hits[next_body] += dmg
        cum += dmg
        next_body += interval

    # S1 bursts.
    if skill_id == "s1":
        cost = float(operator.skill.get("sp_cost", 13))
        initial = float(operator.skill.get("initial_sp", 8))
        cast_frame = round(((cost - initial) / 1.0) * FPS)
        pre_delay = int(operator.data.get("attack_animations", {}).get("s1", {}).get("hit_delay_frames", 13))
        burst_frame = cast_frame + pre_delay
        for _ in range(max(0, s1_bursts)):
            if burst_frame >= frames:
                break
            ratio = boss_ratio(burst_frame, cum)
            mult = talent_mult if ratio < threshold else 1.0
            atk = atk_at(burst_frame, body_atk)
            dmg = max(0.05 * atk * 4.5 * mult, atk * 4.5 * mult * arts_mult)
            s1_burst_hits[burst_frame] += dmg
            cum += dmg

    # S3: body 800% AoE on cast + special servant + special skill.
    if skill_id == "s3":
        cost = float(operator.skill.get("sp_cost", 16))
        initial = float(operator.skill.get("initial_sp", 5))
        cast_frame = round(((cost - initial) / 1.0) * FPS)
        ratio = boss_ratio(cast_frame, cum)
        mult = talent_mult if ratio < threshold else 1.0
        atk = atk_at(cast_frame, body_atk)
        dmg = max(0.05 * atk * 8.0 * mult, atk * 8.0 * mult * arts_mult)
        s3_aoe_hits[cast_frame] += dmg
        cum += dmg
        # Special servant attacks.
        next_special = special_interval
        while next_special < special_death and next_special < frames:
            ratio = boss_ratio(next_special, cum)
            mult = talent_mult if ratio < threshold else 1.0
            dmg = max(0.05 * special_atk * mult, special_atk * mult * arts_mult)
            special_hits[next_special] += dmg
            cum += dmg
            next_special += special_interval
        # Special skill ticks (one second per tick).
        t = max(0, first_skill_frame)
        while t < special_death and t < frames:
            cycle = t % special_skill_recharge
            if cycle < special_skill_active:
                ratio = boss_ratio(t, cum)
                mult = talent_mult if ratio < threshold else 1.0
                dmg = max(0.05 * special_atk * 1.2 * mult, special_atk * 1.2 * mult * arts_mult)
                special_skill_hits[t] += dmg
                cum += dmg
            t += FPS

    body_curve = np.cumsum(body_hits)
    special_curve = np.cumsum(special_hits)
    special_skill_curve = np.cumsum(special_skill_hits)
    s1_curve = np.cumsum(s1_burst_hits)
    s3_curve = np.cumsum(s3_aoe_hits)
    total_curve = body_curve + special_curve + special_skill_curve + s1_curve + s3_curve

    matrix_total = np.tile(total_curve, (runs, 1)).T
    matrix_single = np.tile(total_curve, (runs, 1)).T
    matrix_elemental = np.zeros((frames, runs), dtype=float)
    matrix_total_by_type = {
        "physical": np.zeros((frames, runs), dtype=float),
        "arts": matrix_total.copy(),
        "true": np.zeros((frames, runs), dtype=float),
        "elemental": np.zeros((frames, runs), dtype=float),
    }
    matrix_single_by_type = matrix_total_by_type
    totals = np.full(runs, float(total_curve[-1]))
    elemental_totals = np.zeros(runs, dtype=float)
    matrix_body = np.tile(body_curve, (runs, 1)).T
    matrix_special = np.tile(special_curve, (runs, 1)).T
    matrix_special_skill = np.tile(special_skill_curve, (runs, 1)).T
    matrix_s1 = np.tile(s1_curve, (runs, 1)).T
    matrix_s3 = np.tile(s3_curve, (runs, 1)).T

    hit_frames = sorted({
        f for f in range(frames)
        if body_hits[f] + special_hits[f] + special_skill_hits[f] + s1_burst_hits[f] + s3_aoe_hits[f] > 0
    })
    return {
        "times": times,
        "matrix_total": matrix_total,
        "matrix_single": matrix_single,
        "matrix_elemental": matrix_elemental,
        "matrix_total_by_type": matrix_total_by_type,
        "matrix_single_by_type": matrix_single_by_type,
        "matrix_body": matrix_body,
        "matrix_special": matrix_special,
        "matrix_special_skill": matrix_special_skill,
        "matrix_s1": matrix_s1,
        "matrix_s3": matrix_s3,
        "totals": totals,
        "elemental_totals": elemental_totals,
        "type_totals": {"physical": np.zeros(runs), "arts": totals.copy(), "true": np.zeros(runs), "elemental": np.zeros(runs)},
        "damage_by_type": {"arts": float(total_curve[-1])},
        "runs": runs,
        "operator": "deathmau5",
        "skill": skill_id,
        "duration": args.duration,
        "casts": [],
        "skill_intervals": [],
        "damage_frames": hit_frames,
    }


def build_enemies(data: dict[str, Any], args: argparse.Namespace) -> list[Enemy]:
    cfg = dict(data.get("enemy_template", {}))
    cfg["def"] = args.defense
    cfg["res"] = args.res
    cfg["hp"] = args.hp
    cfg["move_speed"] = args.move_speed
    cfg["damage_reduction_pct"] = args.damage_reduction
    cfg["physical_damage_reduction_pct"] = args.physical_reduction
    cfg["shield"] = args.shield
    cfg["dodge_pct"] = args.dodge
    cfg["enemy_type"] = getattr(args, "enemy_type", "ground")
    cfg["weight"] = getattr(args, "enemy_weight", 1)
    cfg["float_immune"] = getattr(args, "float_immune", False)
    return [
        Enemy(i, cfg, stationary_x=1.0, stationary=not args.moving)
        for i in range(max(1, args.dummies))
    ]


def make_extra_buffs(args: argparse.Namespace, total_frames: int) -> list[Buff]:
    extra_buffs: list[Buff] = []
    if args.buff_atk:
        extra_buffs.append(Buff(
            source="external_ally", target="all_allies", stat="atk_pct",
            value=args.buff_atk, name="友方加攻", start_frame=0,
            end_frame=total_frames, stacking="add",
        ))
    if args.buff_as:
        extra_buffs.append(Buff(
            source="external_ally", target="all_allies", stat="attack_speed",
            value=args.buff_as, name="友方攻速", start_frame=0,
            end_frame=total_frames, stacking="add",
        ))
    if args.damage_dealt:
        extra_buffs.append(Buff(
            source="external_ally", target="all_allies", stat="damage_dealt_pct",
            value=args.damage_dealt, name="友方增伤", start_frame=0,
            end_frame=total_frames, stacking="add",
        ))
    return extra_buffs


def apply_fragile(enemies: list[Enemy], args: argparse.Namespace, total_frames: int) -> None:
    if args.fragile:
        for enemy in enemies:
            enemy.add_vulnerability("脆弱", args.fragile, total_frames, 0)


def print_report(summary: dict[str, Any], events: list[DamageEvent], verbose: bool = False) -> None:
    print("=== Arknights frame simulator ===")
    for op in summary["operators"]:
        st = op["stats"]
        print(f"{op.get('name_en', op['name'])} [{op['id']}] build={op['build']}")
        print(
            "  panel_atk={:.2f} (base={:.2f} + pot={:.2f} + trust={:.2f} + module={:.2f}), interval={:.2f}s".format(
                st["panel_atk"], st["base_atk"], st["potential_atk"], st["trust_atk"], st["module_atk"], st["base_interval"]
            )
        )
        print(
            f"  attack_starts={op['attack_starts']}, hits_by_skill={op['hits_by_skill']}, "
            f"talent_procs={op.get('talent_procs', 0)}, drone_hits={op.get('drone_hits', 0)}, "
            f"self_destructs={op.get('self_destructs', 0)}"
        )
    print(f"enemy_count={summary['enemy_count']}, frames={summary['frames']}, duration={summary['duration']:.2f}s")
    if summary["first_hit"]:
        fh = summary["first_hit"]
        print(f"first hit: frame={fh['frame']} ({fh['time']:.4f}s), atk={fh['atk']:.2f}, damage={fh['damage']:.2f}, skill={fh['skill_id']}")
    if summary["last_hit"]:
        lh = summary["last_hit"]
        print(f"last hit:  frame={lh['frame']} ({lh['time']:.4f}s), damage={lh['damage']:.2f}, skill={lh['skill_id']}")
    print(f"hits_by_skill={summary['hits_by_skill']}")
    print(f"total_damage={summary['total_damage']:.3f}")
    print(f"event_damage_sum={summary.get('event_damage_total', 0.0):.3f}")
    print(f"damage_by_type={summary.get('damage_by_type', {})}")
    print(f"elemental_burst_damage={summary.get('elemental_burst_damage', 0.0):.3f}")
    print(f"average_dps={summary['dps']:.3f}")
    if verbose:
        print("--- events ---")
        for event in events:
            print(
                f"f={event.frame:4d} t={event.time:7.4f} {event.skill_id:6s} "
                f"atk={event.atk:8.2f} basic={event.basic:8.2f} dmg={event.damage:8.2f} shield={event.absorbed:7.2f}"
            )


def self_test(summary: dict[str, Any]) -> None:
    assert summary["first_hit"] is not None
    assert summary["first_hit"]["frame"] == 20, summary["first_hit"]
    assert abs(summary["first_hit"]["atk"] - 1874.52) < 0.01, summary["first_hit"]
    assert summary["hits_by_skill"].get("s3") == 30, summary["hits_by_skill"]
    assert summary["hits_by_skill"].get("normal") == 2, summary["hits_by_skill"]
    expected = 30 * 1312.164 + 2 * 618.744
    assert abs(summary["total_damage"] - expected) < 0.01, (summary["total_damage"], expected)
    print(f"self-test OK: expected total {expected:.3f}, got {summary['total_damage']:.3f}")


def percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    p = clamp(p, 0.0, 1.0)
    pos = (len(sorted_values) - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_values[lo]
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def simulate_once(
    data: dict[str, Any],
    args: argparse.Namespace,
    *,
    rng: random.Random | None = None,
    force_proc: str | None = None,
    record_history: bool = False,
) -> tuple[Simulator, dict[str, Any]]:
    operator = build_operator(data, args, rng=rng)
    enemies = build_enemies(data, args)
    summons = build_deathmau5_summons(operator, args) if operator.id == "deathmau5" else None
    total_frames = round_half_up(args.duration * FPS)
    buffs = make_extra_buffs(args, total_frames)
    apply_fragile(enemies, args, total_frames)
    sim = Simulator(
        [operator],
        enemies,
        duration_seconds=args.duration,
        buffs=buffs,
        rng=rng,
        force_proc=force_proc,
        record_history=record_history,
        record_events=record_history,
        summons=summons,
    )
    sim.block_windows = parse_block_windows(getattr(args, "block_windows", ""))
    return sim, sim.run()


def run_distribution(
    data: dict[str, Any],
    args: argparse.Namespace,
    *,
    runs: int = 10000,
    seed: int = 20261129,
) -> dict[str, Any]:
    values: list[float] = []
    proc_runs: list[int] = []
    self_destruct_runs: list[int] = []
    for i in range(runs):
        sim, summary = simulate_once(
            data, args, rng=random.Random(seed + i), force_proc=None, record_history=False
        )
        values.append(float(summary["total_damage"]))
        op = summary["operators"][0]
        proc_runs.append(int(op.get("talent_procs", 0)))
        self_destruct_runs.append(int(op.get("self_destructs", 0)))

    values_sorted = sorted(values)
    _, max_summary = simulate_once(
        data, args, rng=random.Random(seed), force_proc="always", record_history=False
    )
    _, min_summary = simulate_once(
        data, args, rng=random.Random(seed), force_proc="never", record_history=False
    )

    threshold = float(getattr(args, "threshold", 50.0))
    top_p = 1.0 - threshold / 100.0
    return {
        "operator": args.operator,
        "skill": args.skill,
        "runs": runs,
        "seed": seed,
        "duration": args.duration,
        "dummies": args.dummies,
        "mean": sum(values) / len(values),
        "sample_min": min(values),
        "sample_max": max(values),
        "theoretical_max": float(max_summary["total_damage"]),
        "guaranteed_min": float(min_summary["total_damage"]),
        "std": (sum((v - sum(values) / len(values)) ** 2 for v in values) / len(values)) ** 0.5,
        "avg_procs": sum(proc_runs) / len(proc_runs),
        "avg_self_destructs": sum(self_destruct_runs) / len(self_destruct_runs),
        "percentiles": {
            "p0.1": percentile(values_sorted, 0.001),
            "p1": percentile(values_sorted, 0.01),
            "p50": percentile(values_sorted, 0.50),
            "p99": percentile(values_sorted, 0.99),
            "top0.1": percentile(values_sorted, 0.999),
            "top1": percentile(values_sorted, 0.99),
            "top99": percentile(values_sorted, 0.01),
        },
        "threshold": threshold,
        "threshold_damage": percentile(values_sorted, top_p),
    }


def print_distribution(result: dict[str, Any]) -> None:
    op = result["operator"]
    print(f"=== Monte Carlo: {op} / {result['skill']} / {result['dummies']} dummy(s) ===")
    print(
        f"runs={result['runs']} seed={result['seed']} duration={result['duration']:.1f}s "
        f"avg_procs={result['avg_procs']:.2f} avg_self_destructs={result['avg_self_destructs']:.2f}"
    )
    print(f"mean={result['mean']:.3f}  std={result['std']:.3f}")
    print(
        "sample_min={:.3f}  guaranteed_min={:.3f}  theoretical_max={:.3f}  sample_max={:.3f}".format(
            result["sample_min"], result["guaranteed_min"], result["theoretical_max"], result["sample_max"]
        )
    )
    p = result["percentiles"]
    print(
        "top-tail: 0.1%={:.3f}  1%={:.3f}  50%={:.3f}  99%={:.3f}".format(
            p["top0.1"], p["top1"], p["p50"], p["top99"]
        )
    )
    print(
        "standard: P0.1={:.3f}  P1={:.3f}  P50={:.3f}  P99={:.3f}".format(
            p["p0.1"], p["p1"], p["p50"], p["p99"]
        )
    )
    print(
        f"target threshold={result['threshold']:.1f}% -> "
        f"top {result['threshold']:.1f}% damage={result['threshold_damage']:.3f}"
    )


def print_comparison(rows: list[dict[str, Any]]) -> None:
    print("\n=== Probability comparison (30s, 1 dummy, HP=1e9 so damage is not capped) ===")
    header = (
        "operator | theoretical_max | mean | sample_min | guaranteed_min | "
        "top0.1% | top1% | p50 | top99%"
    )
    print(header)
    print("-" * len(header))
    for r in rows:
        p = r["percentiles"]
        print(
            "{:9s} | {:15.1f} | {:8.1f} | {:10.1f} | {:14.1f} | {:7.1f} | {:6.1f} | {:6.1f} | {:7.1f}".format(
                r["operator"],
                r["theoretical_max"],
                r["mean"],
                r["sample_min"],
                r["guaranteed_min"],
                p["top0.1"],
                p["top1"],
                p["p50"],
                p["top99"],
            )
        )


def run_comparison(data: dict[str, Any], args: argparse.Namespace) -> int:
    # Fair comparison: both at 30 s, same enemy, one stationary dummy.
    base = argparse.Namespace(**vars(args))
    base.duration = 30.0
    base.dummies = 1
    base.hp = 1_000_000_000.0   # do not let the dummy die and cap the distribution
    base.threshold = args.threshold

    rows: list[dict[str, Any]] = []
    for operator, skill in (("eyjafjalla", "s3"), ("goldenglow", "s3")):
        case = argparse.Namespace(**vars(base))
        case.operator = operator
        case.skill = skill
        result = run_distribution(data, case, runs=args.runs, seed=args.seed)
        rows.append(result)
        print_distribution(result)
    print_comparison(rows)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="30fps Arknights frame-by-frame damage simulator")
    parser.add_argument("--operator", default="eyjafjalla")
    parser.add_argument("--skill", default="s3", help="s1/s2/s3 or none")
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--skill-start", type=float, default=0.0)
    parser.add_argument("--dummies", type=int, default=1)
    parser.add_argument("--elite", type=int, default=2)
    parser.add_argument("--level", type=int, default=90)
    parser.add_argument("--potential", type=int, default=6)
    parser.add_argument("--trust", type=float, default=100.0)
    parser.add_argument("--module", default="none")
    parser.add_argument("--def", dest="defense", type=float, default=500.0)
    parser.add_argument("--res", type=float, default=30.0)
    parser.add_argument("--hp", type=float, default=100000.0)
    parser.add_argument("--move-speed", type=float, default=0.5)
    parser.add_argument("--damage-reduction", type=float, default=0.0, help="all-type percentage reduction, 0-100")
    parser.add_argument("--physical-reduction", type=float, default=0.0, help="physical-only percentage reduction, 0-100")
    parser.add_argument("--shield", type=float, default=0.0)
    parser.add_argument("--dodge", type=float, default=0.0, help="dodge percent, 0-100; expected mode by default")
    parser.add_argument("--buff-atk", type=float, default=0.0, help="external ally ATK%% buff for the main operator")
    parser.add_argument("--buff-as", type=float, default=0.0, help="external ally attack-speed buff")
    parser.add_argument("--damage-dealt", type=float, default=0.0, help="external 'damage dealt' buff, percent")
    parser.add_argument("--fragile", type=float, default=0.0, help="target vulnerability/fragile, percent")
    parser.add_argument("--moving", action="store_true", help="let dummies walk along the template line")
    parser.add_argument("--plot", default="test_eyjafjalla.png")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--monte-carlo", action="store_true", help="run Monte Carlo distribution")
    parser.add_argument("--compare", action="store_true", help="compare Eyjafjalla (deterministic) vs Goldenglow (pity/RNG)")
    parser.add_argument("--runs", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=20261129)
    parser.add_argument("--threshold", type=float, default=50.0, help="top-tail probability threshold in percent, 0.1-99.9")
    parser.add_argument("--dm-normal-count", type=int, default=None, help="Deathmau5 initial normal servants")
    parser.add_argument("--dm-special-count", type=int, default=None, help="Deathmau5 initial special servants")
    parser.add_argument("--dm-normal-level", type=int, default=0, help="Deathmau5 normal servant level (0/1)")
    parser.add_argument("--dm-special-level", type=int, default=0, help="Deathmau5 special servant level (0..6)")
    parser.add_argument("--dm-special-sp", type=float, default=15.0, help="Deathmau5 special servant initial SP (0..15)")
    parser.add_argument("--dm-s1-bursts", type=int, default=3, help="Deathmau5 S1 explosion count")
    parser.add_argument("--dm-block-intervals", type=str, default="", help="Deathmau5 block intervals 'a-b,c-d' in seconds")
    parser.add_argument("--block-windows", type=str, default="", help="enemy blocked windows, e.g. '8s-12s23f,13s12f-20s2f'")
    parser.add_argument("--enemy-type", choices=["ground", "air"], default="ground")
    parser.add_argument("--enemy-weight", type=int, default=1)
    parser.add_argument("--float-immune", action="store_true")
    parser.add_argument("--float-windows", type=str, default="")
    parser.add_argument("--aphrisa-repeater", action="store_true", default=True)
    parser.add_argument("--no-aphrisa-repeater", dest="aphrisa_repeater", action="store_false")
    parser.add_argument("--random-hit-pct", type=float, default=100.0)
    parser.add_argument("--dm-minion-hp", type=float, default=0.0, help="Deathmau5 kill minion HP")
    parser.add_argument("--dm-minion-spawn", type=float, default=0.0, help="Deathmau5 kill minion spawn time (s)")
    parser.add_argument("--dm-servant-hits", type=int, default=0, help="Deathmau5 servant hits before death")
    parser.add_argument("--dm-boss-attack-interval", type=float, default=2.0, help="Boss attack interval (s)")
    parser.add_argument("--cast", default="", help="manual skill cast times in seconds, e.g. '25, 120' or '25s0f, 120s15f'")
    parser.add_argument("--deploy-time", type=float, default=0.0, help="cold-start deployment time in seconds")
    parser.add_argument("--warm-start", action="store_true", help="already deployed 120s; initial SP is full")
    parser.add_argument("--auto-cast", action="store_true", help="cast automatically whenever SP is full")
    args = parser.parse_args(argv)
    args.cast_frames = parse_cast_frames(args.cast)
    args.deploy_frame = round_half_up(args.deploy_time * FPS)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    data = load_data()

    if args.compare:
        return run_comparison(data, args)

    if args.monte_carlo:
        result = run_distribution(data, args, runs=args.runs, seed=args.seed)
        print_distribution(result)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.skill != "s3":
        print(
            "[note] Detailed probability models are implemented for the S3 cases "
            "(Logos extra-hit/debuff and Goldenglow drones). S1/S2 use the generic path.",
            file=sys.stderr,
        )

    if args.self_test:
        # Deterministic Eyjafjalla S3 warm-start case the assertions were
        # written for: cast at 0s, 20s window.
        args.operator = "eyjafjalla"
        args.skill = "s3"
        args.duration = 20.0
        args.warm_start = True
        args.cast_frames = [0]

    sim, summary = simulate_once(data, args, rng=random.Random(args.seed), record_history=True)
    operator = sim.operators[0]
    print_report(summary, sim.events, verbose=args.verbose)

    if args.self_test and operator.id == "eyjafjalla" and args.skill == "s3":
        self_test(summary)

    if args.plot and args.plot.lower() != "none":
        ok = plot_history(
            sim.history,
            args.plot,
            f"{operator.data.get('name_en', operator.id)} / {operator.skill_id or 'normal'} / {args.dummies} dummy(s)",
            skill_end=operator.skill_end_frame / FPS if operator.skill_id else None,
        )
        if ok:
            print(f"plot saved: {args.plot}")

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
