"""居家服务联络点的共因停电与备电投放分析引擎。

口径要点（与 docs/data.md 及业务约定一致）：
- 关联故障只按 outages.incident（经确认的共同故障）认定，跨 incident 为独立故障。
- 链路按事件发生时刻的 links 有效区间取用；certainty == "?" 的边只可算“可能”。
- 停电 end 缺失（evidence=partial）为右删失，恢复时间不得臆造。
- 终端有电但上行路径断开仍不可用；无法确定路径的时段保留“可能可用”范围。
- 同一电池对多个已接线节点同时供电，耗电按总负载一次性计算，禁止重复计续航。
- move_minutes>0 的电池在调拨途中不在任一端可用；只有 wiring 表内的节点可接入。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# A2 在 2026-06-20 由 R1 切换到 R2，R2->G2 的疑似边同日出现。
SWITCH_DATE = date(2026, 6, 20)
UP, POSSIBLE, DOWN = "up", "possible", "down"


# ---------------------------------------------------------------- 数据装载
def _parse_dt(text: str) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def load_tables(directory: Path = DATA) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {}
    for path in sorted(directory.glob("*.json")):
        with path.open(encoding="utf-8") as source:
            payload = json.load(source)
        tables[path.stem] = payload["rows"]
    return tables


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    feeder: str
    watts: int
    zone: str
    priority: int


@dataclass(frozen=True)
class Link:
    id: str
    origin: str
    target: str
    since: date
    until: date | None
    certainty: str

    def active(self, day: date) -> bool:
        return self.since <= day and (self.until is None or day < self.until)


@dataclass(frozen=True)
class Outage:
    id: str
    incident: str
    feeder: str
    start: datetime
    end: datetime | None
    cause: str
    evidence: str

    @property
    def censored(self) -> bool:
        return self.end is None


@dataclass(frozen=True)
class Meter:
    battery: str
    zone: str
    wh: int
    time: datetime
    state: str


@dataclass(frozen=True)
class Wiring:
    battery: str
    node: str
    max_watts: int
    move_minutes: int


def build_models(tables: dict[str, list[dict]]):
    nodes = {
        r["id"]: Node(r["id"], r["kind"], r["feeder"], int(r["watts"]), r["zone"], int(r["priority"]))
        for r in tables["nodes"]
    }
    links = [
        Link(
            r["id"], r["origin"], r["target"],
            date.fromisoformat(r["since"]),
            date.fromisoformat(r["until"]) if r["until"] else None,
            r["certainty"],
        )
        for r in tables["links"]
    ]
    outages = [
        Outage(
            r["id"], r["incident"], r["feeder"], _parse_dt(r["start"]),
            _parse_dt(r["end"]), r["cause"], r["evidence"],
        )
        for r in tables["outages"]
    ]
    meters = [
        Meter(r["battery"], r["zone"], int(r["wh"]), _parse_dt(r["time"]), r["state"])
        for r in tables["battery_tests"]
    ]
    wiring = [
        Wiring(r["battery"], r["node"], int(r["max_watts"]), int(r["move_minutes"]))
        for r in tables["wiring"]
    ]
    return nodes, links, outages, meters, wiring


# ---------------------------------------------------------------- 拓扑与可达性
def active_links(links: list[Link], day: date) -> list[Link]:
    return [lk for lk in links if lk.active(day)]


def _successors(links: list[Link]) -> dict[str, list[tuple[str, str]]]:
    graph: dict[str, list[tuple[str, str]]] = {}
    for lk in links:
        graph.setdefault(lk.origin, []).append((lk.target, lk.certainty))
    return graph


def chains_for(origin: str, links: list[Link], nodes: dict[str, Node]) -> list[list[str]]:
    """返回 origin 到任一 gateway 的全部简单路径（边方向为终端->上游）。"""
    graph = _successors(links)
    results: list[list[str]] = []

    def walk(node: str, path: list[str], seen: set[str]) -> None:
        if nodes[node].kind == "gateway":
            results.append(path.copy())
            return
        for nxt, _certainty in graph.get(node, ()):
            if nxt in seen:
                continue
            path.append(nxt)
            walk(nxt, path, seen | {nxt})
            path.pop()

    walk(origin, [origin], {origin})
    return results


def chain_state(origin: str, links: list[Link], nodes: dict[str, Node],
                powered: set[str]) -> str:
    """给定通电节点集合，判定一个联络终端的三值状态。

    up：存在一条边全部 yes 且节点全部通电的到网关路径；
    possible：无确定路径，但存在一条通电且只含 "?" 边的可能路径；
    down：其余（含本端失电、上行断开）。
    """
    chains = chains_for(origin, links, nodes)
    if not chains:
        return DOWN
    maybe = False
    for chain in chains:
        if any(node not in powered for node in chain):
            continue
        edge_chain = list(zip(chain, chain[1:]))
        certainties = {
            lk.certainty
            for lk in links
            if (lk.origin, lk.target) in edge_chain
        }
        if all(c == "yes" for c in certainties):
            return UP
        maybe = True
    return POSSIBLE if maybe else DOWN


# ---------------------------------------------------------------- 停电事件
def group_incidents(outages: list[Outage]) -> dict[str, list[Outage]]:
    incidents: dict[str, list[Outage]] = {}
    for ev in outages:
        incidents.setdefault(ev.incident, []).append(ev)
    for events in incidents.values():
        events.sort(key=lambda e: e.start)
    return dict(sorted(incidents.items()))


# ---------------------------------------------------------------- 区间/百分位工具


def minutes_between(start: datetime, end: datetime) -> int:
    """两段时刻之间的分钟数；数据为整分钟，耗尽点可能带秒，用四舍五入避免截断误差。"""
    return round((end - start).total_seconds() / 60)


def overlap(a: tuple[datetime, datetime], b: tuple[datetime, datetime]) -> int:
    lo = max(a[0], b[0])
    hi = min(a[1], b[1])
    return max(0, minutes_between(lo, hi))


def minutes(intervals: list[tuple[datetime, datetime]]) -> int:
    return sum(minutes_between(start, end) for start, end in intervals)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = p / 100 * (len(ordered) - 1)
    low = int(rank)
    frac = rank - low
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] * (1 - frac) + ordered[high] * frac


def summarize(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0}
    return {
        "n": float(len(values)),
        "min": min(values),
        "p50": percentile(values, 50),
        "p90": percentile(values, 90),
        "max": max(values),
        "mean": round(sum(values) / len(values), 2),
    }


# ---------------------------------------------------------------- 备电模型
@dataclass
class BatteryOption:
    battery: str
    wh: int
    basis: str  # verified-latest / verified-stale / suspect-only / none
    meter_time: datetime | None
    zone: str | None


def wiring_maps(wiring: list[Wiring]) -> dict[str, dict[str, Wiring]]:
    maps: dict[str, dict[str, Wiring]] = {}
    for w in wiring:
        maps.setdefault(w.battery, {})[w.node] = w
    return maps


@dataclass
class Plan:
    id: str
    battery: str
    nodes: list[str]
    state: str
    starts: datetime | None
    ends: datetime | None

    def attachment(self, node: str, wiring_map: dict[str, Wiring],
                   outage_start: datetime) -> datetime | None:
        """电池对该节点开始供电的时刻；无法接线返回 None。"""
        w = wiring_map.get(node)
        if w is None:
            return None
        base = self.starts if self.starts is not None else outage_start
        # move_minutes 为调拨耗时，途中不可用
        ready = max(outage_start, base)
        from datetime import timedelta
        return ready + timedelta(minutes=w.move_minutes)


def parse_plans(tables: dict[str, list[dict]]) -> list[Plan]:
    plans = []
    for r in tables["dispatch"]:
        plans.append(Plan(
            r["id"], r["battery"], [x for x in r["nodes"].split(",") if x],
            r["state"], _parse_dt(r["starts"]), _parse_dt(r["ends"]),
        ))
    return plans


def plan_watts(plan: Plan, nodes: dict[str, Node], wiring_map: dict[str, Wiring]):
    """返回（同时总负载 W, 是否全部可接线, 不可接线节点, 超过的接线额定）。"""
    total = 0
    not_attachable: list[str] = []
    over_rated: list[str] = []
    for node_id in plan.nodes:
        w = wiring_map.get(node_id)
        if w is None:
            not_attachable.append(node_id)
            continue
        total += nodes[node_id].watts
        if nodes[node_id].watts > w.max_watts:
            over_rated.append(node_id)
    return total, not not_attachable, not_attachable, over_rated


def plan_cap_limit(plan: Plan, wiring_map: dict[str, Wiring]) -> int | None:
    limits = [w.max_watts for w in wiring_map.values()]
    return min(limits) if limits else None


def runtime_minutes(wh: int, watts: int) -> float:
    return round(wh / watts * 60, 1) if watts > 0 else float("inf")


# ---------------------------------------------------------------- 场景逐分钟模拟
@dataclass
class Segment:
    start: datetime
    end: datetime
    terminal_states: dict[str, str]


@dataclass
class ScenarioResult:
    scenario_id: str
    horizon: tuple[datetime, datetime]
    segments: list[Segment]
    terminal_down: dict[str, int]
    terminal_possible: dict[str, int]
    zone_full_loss: dict[str, int]
    zone_possible_loss: dict[str, int]
    battery_death: dict[str, datetime | None]
    battery_energy_used: dict[str, float]
    infeasible: list[str]
    notes: list[str] = field(default_factory=list)


def _timeline(horizon, grid_feeders_down, plans, nodes, wiring_mapping):
    boundaries = {horizon[0], horizon[1]}
    for start, end in grid_feeders_down.values():
        boundaries.add(max(horizon[0], start))
        if end is not None:
            boundaries.add(min(horizon[1], end))
    for plan in plans:
        for node_id in plan.nodes:
            attach = plan.attachment(node_id, wiring_mapping.get(plan.battery, {}), horizon[0])
            if attach is not None:
                boundaries.add(max(horizon[0], min(horizon[1], attach)))
        if plan.ends is not None:
            boundaries.add(min(horizon[1], max(horizon[0], plan.ends)))
    return sorted(b for b in boundaries if horizon[0] <= b <= horizon[1])


def simulate_scenario(scenario_id: str, horizon: tuple[datetime, datetime],
                      feeder_down: dict[str, tuple[datetime, datetime | None]],
                      nodes: dict[str, Node], links: list[Link],
                      plans: list[Plan], capacities: dict[str, BatteryOption],
                      wiring_mapping: dict[str, dict[str, Wiring]]) -> ScenarioResult:
    """在同一场停电覆盖下模拟整条链路与共同耗电。

    feeder_down：该场景内各回路的停电区间（右端 None 表示删失，按场景右端截断）。
    plans：拟投入的电池安排（含 state，由调用方决定哪些允许生效）。
    """
    notes: list[str] = []
    infeasible: list[str] = []
    day = horizon[0].date()
    live_links = active_links(links, day)
    terminals = [n for n in nodes.values() if n.kind == "terminal"]
    zones = sorted({n.zone for n in terminals})

    # 校验：可接线性与同一电池同时负载上限
    active: list[Plan] = []
    for plan in plans:
        wmap = wiring_mapping.get(plan.battery, {})
        total, attachable, bad, over = plan_watts(plan, nodes, wmap)
        if bad:
            infeasible.append(f"{plan.id}: 节点 {','.join(bad)} 无 {plan.battery} 布线，无法接入")
            continue
        if over:
            infeasible.append(f"{plan.id}: 节点 {','.join(over)} 单节点负载超过接线额定")
            continue
        limit = plan_cap_limit(plan, wmap)
        if limit is not None and total > limit:
            infeasible.append(
                f"{plan.id}: {plan.battery} 同时负载 {total}W 超过共享上限 {limit}W，安排不可同时成立"
            )
            continue
        active.append(plan)

    boundaries = _timeline(horizon, feeder_down, active, nodes, wiring_mapping)
    # 电池电量在每个固定时间片内按共同负载扣减；耗尽时刻在片内切分，不改写边界表
    remaining_wh: dict[str, float] = {p.battery: capacities[p.battery].wh for p in active}
    death: dict[str, datetime | None] = {p.battery: None for p in active}
    energy_used: dict[str, float] = {p.battery: 0.0 for p in active}

    segments: list[Segment] = []
    for idx in range(len(boundaries) - 1):
        seg_start, seg_end = boundaries[idx], boundaries[idx + 1]
        if seg_start == seg_end:
            continue
        cursor = seg_start
        while cursor < seg_end:
            seg_minutes = minutes_between(cursor, seg_end)
            mid = cursor

            grid_powered = {
                n.id: feeder_down.get(n.feeder) is None
                or not (feeder_down[n.feeder][0] <= mid and
                        (feeder_down[n.feeder][1] is None or mid < feeder_down[n.feeder][1]))
                for n in nodes.values()
            }
            battery_powered: dict[str, set[str]] = {p.battery: set() for p in active}
            load_watts: dict[str, int] = {p.battery: 0 for p in active}
            for p in active:
                if death[p.battery] is not None:
                    continue
                if p.ends is not None and p.ends <= mid:
                    continue
                wmap = wiring_mapping.get(p.battery, {})
                for node_id in p.nodes:
                    attach = p.attachment(node_id, wmap, horizon[0])
                    if attach is None or attach > mid:
                        continue  # 调拨途中，不在任一端可用
                    if grid_powered[node_id]:
                        continue  # 市电正常时备电不放电
                    battery_powered[p.battery].add(node_id)
                    load_watts[p.battery] += nodes[node_id].watts

            # 求本段内最早耗尽的电池，确定片内切分点
            next_death = None
            for battery, watts in load_watts.items():
                if watts <= 0:
                    continue
                survive_min = remaining_wh[battery] / watts * 60
                moment = cursor + _timedelta(minutes=survive_min)
                if moment < seg_end and (next_death is None or moment < next_death[0]):
                    next_death = (moment, battery)

            if next_death is None:
                piece_end = seg_end
            else:
                piece_end, dead_battery = next_death
            piece_minutes = minutes_between(cursor, piece_end)

            for battery, watts in load_watts.items():
                used = watts * piece_minutes / 60
                remaining_wh[battery] -= used
                energy_used[battery] += used
            if next_death is not None:
                death[dead_battery] = piece_end
                remaining_wh[dead_battery] = 0.0

            powered = {nid for nid, ok in grid_powered.items() if ok}
            for covered in battery_powered.values():
                powered |= covered
            states = {t.id: chain_state(t.id, live_links, nodes, powered) for t in terminals}
            segments.append(Segment(cursor, piece_end, states))
            cursor = piece_end

    terminal_down = {t.id: 0 for t in terminals}
    terminal_possible = {t.id: 0 for t in terminals}
    for seg in segments:
        length = minutes_between(seg.start, seg.end)
        for t in terminals:
            state = seg.terminal_states[t.id]
            if state == DOWN:
                terminal_down[t.id] += length
            elif state == POSSIBLE:
                terminal_possible[t.id] += length

    by_zone: dict[str, list[str]] = {z: [] for z in zones}
    for t in terminals:
        by_zone[t.zone].append(t.id)
    zone_full, zone_possible = {}, {}
    for zone, members in by_zone.items():
        full = possible = 0
        for seg in segments:
            length = minutes_between(seg.start, seg.end)
            states = [seg.terminal_states[m] for m in members]
            if all(s == DOWN for s in states):
                full += length
            elif not any(s == UP for s in states):
                possible += length
        zone_full[zone] = full
        zone_possible[zone] = possible

    for p in active:
        cap = capacities[p.battery]
        if cap.basis != "verified-latest":
            notes.append(f"{p.id} 使用的 {p.battery} 电量依据为 {cap.basis}，续航不能按确定值承诺")

    return ScenarioResult(
        scenario_id, horizon, segments, terminal_down, terminal_possible,
        zone_full, zone_possible, death,
        {b: round(v, 2) for b, v in energy_used.items()}, infeasible, notes,
    )


def _timedelta(**kwargs):
    from datetime import timedelta
    return timedelta(**kwargs)
