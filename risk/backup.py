"""候选备电方案评估、承诺核对与演练对账。"""
from __future__ import annotations

from datetime import datetime, timedelta

from .engine import (
    UP, DOWN, POSSIBLE,
    Node, Plan, BatteryOption, Meter, Wiring,
    parse_plans, plan_watts, plan_cap_limit,
    runtime_minutes, simulate_scenario, minutes_between,
)


def capacity_policy(meters: list[Meter]) -> tuple[dict[str, BatteryOption], list[str]]:
    """电量采信：只认 state=verified 的最后一次计量；suspect 仅作降级提示。"""
    batteries = sorted({m.battery for m in meters})
    options, notes = {}, []
    for battery in batteries:
        history = sorted((m for m in meters if m.battery == battery), key=lambda m: m.time)
        verified = [m for m in history if m.state == "verified"]
        suspects = [m for m in history if m.state != "verified"]
        if verified:
            m = verified[-1]
            opt = BatteryOption(battery, m.wh, "verified-latest", m.time, m.zone)
        elif history:
            m = history[-1]
            opt = BatteryOption(battery, m.wh, "suspect-only", m.time, m.zone)
            notes.append(f"{battery} 无经核实计量，仅有 {m.state} 记录 {m.wh}Wh，不能用于确定承诺")
            options[battery] = opt
            continue
        else:
            opt = BatteryOption(battery, 0, "none", None, None)
        options[battery] = opt
        for s in suspects:
            notes.append(
                f"{battery} 在 {s.time:%Y-%m-%d %H:%M} 有 {s.state} 计量 {s.wh}Wh"
                f"（采信值仍为 {opt.wh}Wh @ {opt.meter_time:%Y-%m-%d}），需复核"
            )
    return options, notes


def evaluate_plans(plans: list[Plan], nodes: dict[str, Node],
                   wiring_mapping: dict[str, dict[str, Wiring]],
                   capacities: dict[str, BatteryOption]) -> list[dict]:
    """逐安排做接线、共享负载与续航评估（不考虑具体停电，只看安排自身）。"""
    rows = []
    accepted_windows: dict[str, list[tuple[datetime, datetime, str]]] = {}
    for p in plans:
        if p.state == "accepted":
            accepted_windows.setdefault(p.battery, []).append((p.starts, p.ends, p.id))

    for p in plans:
        wmap = wiring_mapping.get(p.battery, {})
        total, attachable, bad, over = plan_watts(p, nodes, wmap)
        limit = plan_cap_limit(p, wmap)
        cap = capacities.get(p.battery)
        overload = limit is not None and total > limit
        runtime = runtime_minutes(cap.wh, total) if cap and total > 0 else None
        conflicts = []
        if p.state != "accepted":
            for start, end, other_id in accepted_windows.get(p.battery, []):
                if p.starts < end and start < p.ends:
                    conflicts.append(other_id)
        rows.append({
            "plan": p, "total_watts": total, "limit": limit,
            "not_attachable": bad, "over_rated": over, "overload": overload,
            "runtime_minutes": runtime, "capacity_basis": cap.basis if cap else "none",
            "conflicts_with_accepted": conflicts,
            "feasible": attachable and not over and not overload and not conflicts,
        })
    return rows


def build_drill_scenarios(tables, nodes):
    scenarios = []
    for r in tables["drills"]:
        start = datetime.fromisoformat(r["start"])
        duration = int(r["duration"])
        feeders = [x for x in r["scope"].split(",") if x]
        scenarios.append({
            "id": r["id"], "incident": r["incident"], "feeders": feeders,
            "horizon": (start, start + timedelta(minutes=duration)),
            "min_guaranteed": int(r["min_guaranteed"]),
            "actual": int(r["actual"]) if r["actual"] else None,
            "node": r["node"],
        })
    return scenarios


def _up_minutes(result, node: str) -> int:
    total = 0
    for seg in result.segments:
        if seg.terminal_states[node] == UP:
            total += minutes_between(seg.start, seg.end)
    return total


def _possible_minutes(result, node: str) -> int:
    total = 0
    for seg in result.segments:
        if seg.terminal_states[node] == POSSIBLE:
            total += minutes_between(seg.start, seg.end)
    return total


def evaluate_drills(tables, nodes, links, plans, capacities, wiring_mapping) -> list[dict]:
    """对每个演练场景分别用“已签收安排”和“含建议安排”模拟，再核对承诺。"""
    accepted = [p for p in plans if p.state == "accepted"]
    proposed = [p for p in plans if p.state != "accepted"]
    out = []
    for sc in build_drill_scenarios(tables, nodes):
        feeder_down = {f: sc["horizon"] for f in sc["feeders"]}
        robust = simulate_scenario(
            sc["id"] + "-accepted", sc["horizon"], feeder_down,
            nodes, links, accepted, capacities, wiring_mapping,
        )
        full = simulate_scenario(
            sc["id"] + "-all", sc["horizon"], feeder_down,
            nodes, links, accepted + proposed, capacities, wiring_mapping,
        )
        node = sc["node"]
        robust_up = _up_minutes(robust, node)
        full_up = _up_minutes(full, node)
        full_possible = _possible_minutes(full, node)
        guarantee = sc["min_guaranteed"]
        out.append({
            "scenario": sc,
            "robust": robust, "full": full,
            "robust_up": robust_up,
            "full_up": full_up,
            "full_possible": full_possible,
            "guarantee_met_robust": robust_up >= guarantee,
            "guarantee_met_conditional": full_up >= guarantee,
            "actual": sc["actual"],
            "infeasible_plans": sorted(set(robust.infeasible + full.infeasible)),
        })
    return out
