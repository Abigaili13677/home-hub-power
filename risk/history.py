"""基于真实停电覆盖区间与回路分组经历的风险统计。"""
from __future__ import annotations

from datetime import datetime

from .engine import (
    UP, DOWN, POSSIBLE, SWITCH_DATE,
    Node, Outage,
    group_incidents, summarize,
    simulate_scenario, minutes_between,
)


def _incident_horizon(events: list[Outage]):
    starts = [e.start for e in events]
    ends = [e.end for e in events if e.end is not None]
    censored = any(e.censored for e in events)
    left = min(starts)
    if not ends:
        return left, None, censored
    return left, max(ends), censored


def _zone_members(nodes: dict[str, Node]) -> dict[str, list[str]]:
    zones: dict[str, list[str]] = {}
    for n in nodes.values():
        if n.kind == "terminal":
            zones.setdefault(n.zone, []).append(n.id)
    return zones


def analyze_history(nodes, links, outages, meters, wiring):
    incidents = group_incidents(outages)
    zones = _zone_members(nodes)
    terminals = [n.id for n in nodes.values() if n.kind == "terminal"]
    complete_rows, censored_rows = [], []

    for incident, events in incidents.items():
        left, right, censored = _incident_horizon(events)
        feeders = sorted({e.feeder for e in events})
        causes = sorted({e.cause for e in events})
        evidences = sorted({e.evidence for e in events})
        row = {
            "incident": incident, "feeders": feeders, "causes": causes,
            "evidences": evidences, "start": left, "end": right,
            "post_switch": left.date() >= SWITCH_DATE,
        }
        if right is None:
            censored_rows.append(row)
            continue

        feeder_down = {
            e.feeder: (e.start, e.end) for e in events
        }
        result = simulate_scenario(
            incident, (left, right), feeder_down, nodes, links, [], {}, {}
        )
        row["terminal_down"] = dict(result.terminal_down)
        row["terminal_possible"] = dict(result.terminal_possible)
        row["zone_full_loss"] = dict(result.zone_full_loss)
        row["zone_possible_loss"] = dict(result.zone_possible_loss)
        # 片区两两同时全失的分钟数（在同一时间片内两个片区均无在线终端）
        pair_loss: dict[tuple[str, str], int] = {}
        zone_names = list(zones)
        for i, za in enumerate(zone_names):
            for zb in zone_names[i + 1:]:
                total = 0
                for seg in result.segments:
                    sa = all(seg.terminal_states[t] == DOWN for t in zones[za])
                    sb = all(seg.terminal_states[t] == DOWN for t in zones[zb])
                    if sa and sb:
                        total += minutes_between(seg.start, seg.end)
                pair_loss[(za, zb)] = total
        row["pair_loss"] = pair_loss
        if censored:
            # 区间内有已恢复的完整事件 + 右删失事件：统计值是下界
            row["bounded_below"] = True
            censored_rows.append(row)
        else:
            complete_rows.append(row)

    # ---- 终端可联络时长分布（用“失联分钟”刻画，完整事件经验分布）----
    terminal_dist: dict[str, dict] = {}
    for t in terminals:
        vals = [r["terminal_down"][t] for r in complete_rows]
        possible_vals = [r["terminal_possible"][t] for r in complete_rows]
        terminal_dist[t] = {
            "down_minutes": summarize(vals),
            "possible_minutes_observed": summarize([v for v in possible_vals if v > 0]),
            "incidents_down": sum(1 for v in vals if v > 0),
            "incidents_total": len(complete_rows),
        }

    # ---- 片区共因：同时失去联络的频次与分钟分布 ----
    pair_risk = {}
    zone_names = list(zones)
    for i, za in enumerate(zone_names):
        for zb in zone_names[i + 1:]:
            minutes_vals = [r["pair_loss"][(za, zb)] for r in complete_rows]
            pair_risk[(za, zb)] = {
                "joint_incidents": sum(1 for v in minutes_vals if v > 0),
                "incidents_total": len(complete_rows),
                "joint_minutes": summarize(minutes_vals),
            }
    zone_single = {
        z: summarize([r["zone_full_loss"][z] for r in complete_rows]) for z in zone_names
    }

    # ---- 回路分组的停电经历（仅完整事件，按起因拆分）----
    feeder_stats = {}
    for feeder in sorted({n.feeder for n in nodes.values()}):
        per_cause: dict[str, list[int]] = {}
        for events in incidents.values():
            for e in events:
                if e.feeder != feeder or e.censored:
                    continue
                dur = minutes_between(e.start, e.end)
                per_cause.setdefault(e.cause, []).append(dur)
        feeder_stats[feeder] = {cause: summarize(vals) for cause, vals in per_cause.items()}

    # ---- 拓扑分组 ----
    pre = [r for r in complete_rows if not r["post_switch"]]
    post = [r for r in complete_rows if r["post_switch"]]

    return {
        "complete": complete_rows,
        "censored": censored_rows,
        "terminal_dist": terminal_dist,
        "pair_risk": pair_risk,
        "zone_single": zone_single,
        "feeder_stats": feeder_stats,
        "zones": zones,
        "pre_switch_n": len(pre),
        "post_switch_n": len(post),
        "post_switch_incidents": [r["incident"] for r in post],
    }
