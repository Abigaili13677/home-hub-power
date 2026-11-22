"""运行完整分析并输出 Markdown 报告与控制台摘要。

用法：python3 risk/run_analysis.py
仅依赖标准库；读取 data/ 下的合成记录，不写回原始资料。
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):  # 支持 python3 -I risk/run_analysis.py 直接运行
    _project_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(_project_root))
    from risk.engine import (
        ROOT, DOWN, UP, POSSIBLE, SWITCH_DATE,
        load_tables, build_models, active_links, chains_for,
        parse_plans, wiring_maps,
    )
    from risk.history import analyze_history
    from risk.backup import capacity_policy, evaluate_plans, evaluate_drills
else:
    from .engine import (
        ROOT, DOWN, UP, POSSIBLE, SWITCH_DATE,
        load_tables, build_models, active_links, chains_for,
        parse_plans, wiring_maps,
    )
    from .history import analyze_history
    from .backup import capacity_policy, evaluate_plans, evaluate_drills


def _fmt_dist(d: dict) -> str:
    if d.get("n", 0) == 0:
        return "无样本"
    return (f"n={int(d['n'])} min={d['min']:.0f} p50={d['p50']:.1f} "
            f"p90={d['p90']:.1f} max={d['max']:.0f} mean={d['mean']:.1f}（分钟）")


def _topology_lines(nodes, links) -> list[str]:
    lines = ["## 1. 当前真实接法（按时间区间认定）", ""]
    for day_label, day in [("切换前（2026-06-20 之前）", SWITCH_DATE.replace(day=19)),
                           ("当前拓扑（2026-06-20 起）", SWITCH_DATE)]:
        lines.append(f"### {day_label}")
        live = active_links(links, day)
        for t in sorted(n.id for n in nodes.values() if n.kind == "terminal"):
            chains = chains_for(t, live, nodes)
            rendered = []
            for chain in chains:
                marks = []
                for a, b in zip(chain, chain[1:]):
                    edge = next(e for e in live if e.origin == a and e.target == b)
                    marks.append("->?" if edge.certainty == "?" else "->")
                path = chain[0] + "".join(f" {m} {nxt}" for m, nxt in zip(marks, chain[1:]))
                rendered.append(path)
            lines.append(f"- {t}（{nodes[t].zone}，回路 {nodes[t].feeder}，"
                         f"优先级{nodes[t].priority}）：" + ("；".join(rendered) if rendered else "无已登记路径"))
        lines.append("")
    return lines


def _history_lines(nodes, hist) -> list[str]:
    lines = ["## 2. 真实停电经历与可联络时长分布", ""]
    lines.append(f"完整可统计事件 {len(hist['complete'])} 起；右删失/部分证据事件 "
                 f"{len(hist['censored'])} 起，单列且不并入分布。")
    lines.append("")
    lines.append("### 2.1 各终端失联分钟分布（完整事件，分钟）")
    lines.append("")
    lines.append("| 终端 | 片区 | 停电中失联 | 发生失联事件数 | 仅“可能可用”时段分布 |")
    lines.append("|---|---|---|---|---|")
    for t, d in hist["terminal_dist"].items():
        poss = _fmt_dist(d["possible_minutes_observed"])
        lines.append(
            f"| {t} | {nodes[t].zone} | {_fmt_dist(d['down_minutes'])} | "
            f"{d['incidents_down']}/{d['incidents_total']} | {poss} |"
        )
    lines.append("")
    lines.append("### 2.2 片区整体失联（片区内全部终端均不可用）")
    lines.append("")
    lines.append("| 片区 | 全失分钟分布 |")
    lines.append("|---|---|")
    for zone, d in hist["zone_single"].items():
        lines.append(f"| {zone} | {_fmt_dist(d)} |")
    lines.append("")
    lines.append("### 2.3 两个片区同时失去联络的共因风险")
    lines.append("")
    lines.append("| 片区对 | 同时全失事件数 | 同时全失分钟分布 |")
    lines.append("|---|---|---|")
    for (za, zb), d in hist["pair_risk"].items():
        lines.append(f"| {za}–{zb} | {d['joint_incidents']}/{d['incidents_total']} | "
                     f"{_fmt_dist(d['joint_minutes'])} |")
    lines.append("")
    lines.append("### 2.4 回路分组停电时长（按起因，仅完整事件）")
    lines.append("")
    for feeder, by_cause in hist["feeder_stats"].items():
        joined = "；".join(f"{cause}: {_fmt_dist(d)}" for cause, d in sorted(by_cause.items()))
        lines.append(f"- {feeder}：{joined}")
    lines.append("")
    lines.append("### 2.5 完整事件明细")
    lines.append("")
    lines.append("| 事件 | 涉及回路 | 起因 | 拓扑期 | 各终端失联(确定/可能) 分钟 |")
    lines.append("|---|---|---|---|---|")
    for r in hist["complete"]:
        cells = []
        for t in sorted(hist["terminal_dist"]):
            cells.append(f"{t}:{r['terminal_down'][t]}/{r['terminal_possible'][t]}")
        lines.append(
            f"| {r['incident']} | {','.join(r['feeders'])} | {','.join(r['causes'])} | "
            f"{'新' if r['post_switch'] else '旧'} | {' '.join(cells)} |"
        )
    lines.append("")
    lines.append("### 2.6 右删失与证据不全事件（恢复时间缺失，不臆造）")
    lines.append("")
    for r in hist["censored"]:
        lines.append(
            f"- {r['incident']}：回路 {','.join(r['feeders'])}，自 {r['start']:%Y-%m-%d %H:%M} 起，"
            f"证据 {','.join(r['evidences'])}，恢复时间缺失，仅能给出失联下界"
            + ("（部分回路已恢复，表内统计为下界）" if r.get("bounded_below") else "（全事件无右端，不参与分布）")
        )
    lines.append("")
    lines.append(f"新拓扑（{SWITCH_DATE} 切换后）完整事件仅 {hist['post_switch_n']} 起："
                 f"{', '.join(hist['post_switch_incidents'])}，样本少；"
                 "R2→G2 边为待证实状态，相关时段只能给可能范围。")
    lines.append("")
    return lines


def _capacity_lines(capacities, cap_notes) -> list[str]:
    lines = ["## 3. 备电电量采信与接线边界", ""]
    lines.append("| 电池 | 采信电量 Wh | 依据 | 计量时间 | 所在片区 |")
    lines.append("|---|---|---|---|---|")
    for b, opt in sorted(capacities.items()):
        t = opt.meter_time.strftime("%Y-%m-%d %H:%M") if opt.meter_time else "—"
        lines.append(f"| {b} | {opt.wh} | {opt.basis} | {t} | {opt.zone or '—'} |")
    lines.append("")
    for note in cap_notes:
        lines.append(f"- {note}")
    lines.append("- 通电认定只按已核实的市电停电区间与已签收备电安排推断；没有巡检/计量证据的节点一律不记为正常通电，"
                 "suspect 计量不能作为通电或续航依据。")
    lines.append("- 地理接近但无 wiring 接法的电池不能补缺口；move_minutes 为调拨耗时，途中两端均不可用。")
    lines.append("")
    return lines


def _plan_lines(nodes, plan_rows) -> list[str]:
    lines = ["## 4. 候选安排静态评估（共享负载只算一次）", ""]
    lines.append("| 安排 | 电池 | 节点 | 状态 | 同时负载/上限 W | 满负载续航 分钟 | 可行性 |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in plan_rows:
        p = r["plan"]
        issues = []
        if r["not_attachable"]:
            issues.append(f"无法接入:{','.join(r['not_attachable'])}")
        if r["over_rated"]:
            issues.append(f"超接线额定:{','.join(r['over_rated'])}")
        if r["overload"]:
            issues.append("超共享上限")
        if r["conflicts_with_accepted"]:
            issues.append(f"与已签收 {','.join(r['conflicts_with_accepted'])} 窗口冲突")
        verdict = "成立" if r["feasible"] else "不成立：" + "；".join(issues)
        rt = f"{r['runtime_minutes']:.1f}" if r["runtime_minutes"] is not None else "—"
        lines.append(
            f"| {p.id} | {p.battery} | {','.join(p.nodes)} | {p.state} | "
            f"{r['total_watts']}/{r['limit']} | {rt} | {verdict} |"
        )
    lines.append("")
    return lines


def _drill_lines(nodes, drill_results, plan_rows) -> list[str]:
    lines = ["## 5. 演练场景模拟与承诺核对", ""]
    infeasible = {x for r in drill_results for x in r["infeasible_plans"]}
    if infeasible:
        lines.append("模拟中被拒绝的安排：" + "；".join(sorted(infeasible)))
        lines.append("")
    for r in drill_results:
        sc = r["scenario"]
        lines.append(f"### {sc['id']}（{sc['incident']}，回路 {','.join(sc['feeders'])}，"
                     f"{sc['horizon'][0]:%H:%M}+{int((sc['horizon'][1]-sc['horizon'][0]).total_seconds()//60)}分钟，"
                     f"考核终端 {sc['node']}，最低保障 {sc['min_guaranteed']} 分钟）")
        lines.append("")
        lines.append(f"- 仅已签收安排下确定在线：{r['robust_up']} 分钟；"
                     f"含建议安排（含不确定/有利情形）：确定在线 {r['full_up']} 分钟，"
                     f"另有可能在线 {r['full_possible']} 分钟。")
        lines.append(f"- 承诺核对（只认已签收+核实电量）："
                     f"{'守得住' if r['guarantee_met_robust'] else '守不住'} "
                     f"{sc['min_guaranteed']} 分钟；建议安排下{'可达标' if r['guarantee_met_conditional'] else '仍不达标'}"
                     "（建议项不计入确定可守范围）。")
        if r["actual"] is not None:
            lines.append(f"- 演练实测在线：{r['actual']} 分钟；与估计差异："
                         f"实测−已签收估计 = {r['actual'] - r['robust_up']} 分钟。")
            if r["guarantee_met_robust"] and r["actual"] < sc["min_guaranteed"]:
                lines.append(
                    f"- 重判：纸面估计仅余 {r['robust_up'] - sc['min_guaranteed']} 分钟裕量，"
                    f"实测 {r['actual']} 分钟已低于 {sc['min_guaranteed']} 分钟承诺，"
                    "该承诺当前不能视为守得住；需按现场复测电量重算并补设备或降载，"
                    "不能把仅在有利假设下成立的备电算进确定范围。"
                )
        else:
            lines.append("- 未做演练，无实测值，模拟值仅为预估。")
        for b, death in r["robust"].battery_death.items():
            used = r["robust"].battery_energy_used[b]
            lines.append(f"- 电池 {b}：场景内耗电 {used}Wh，"
                         + (f"于 {death:%H:%M} 耗尽" if death else "场景内未耗尽"))
        if r["full_possible"] == 0 and sc["feeders"].count("L2") and sc["feeders"].count("L3"):
            lines.append("- 注：R2→G2 为待证实边，且 G2 本机在 L2 停电中也无备电，"
                         "本场景下不存在可通电的替代路径，‘可能在线’为 0 而非漏算。")
        lines.append("")
    return lines


def _recommend_lines(nodes, hist, plan_rows, drill_results, capacities) -> list[str]:
    lines = ["## 6. 重判结论与处置建议", ""]
    lines.append("### 6.1 确定可守范围（accepted 安排 + 核实电量，全链路模拟）")
    lines.append("")
    for r in drill_results:
        sc = r["scenario"]
        if r["guarantee_met_robust"] and r["actual"] is not None and r["actual"] < sc["min_guaranteed"]:
            status = f"纸面达标（{r['robust_up']} 分钟）但实测 {r['actual']} 分钟未达，需重判"
        elif r["guarantee_met_robust"]:
            status = "达标"
        else:
            status = "缺口"
        lines.append(f"- {sc['id']} / {sc['node']}：确定在线 {r['robust_up']} 分钟，"
                     f"承诺 {sc['min_guaranteed']} 分钟 → {status}")
    lines.append("")
    lines.append("### 6.2 调拨共享额度缺口与处置定性")
    lines.append("")
    lines.append("- U1 已被 DP1 签收在 A1+R1（70W，共享 106Wh），DP4 拟把同一台 U1 在重叠窗口调给 R2，"
                 "已接好的保障不能随另一片区试算移动；若三者同带则 A1+R1+R2=116W 超 90W 共享上限，"
                 "DP4 只能在 DP1 解除后另行核准，当前不成立。")
    lines.append("- U2 若同时接 R2+A4 为 61W，超 60W 共享上限（DP3 不成立）；"
                 "且 U2 最新 61Wh 为 suspect，确定承诺只能用 7/20 的 95Wh 核实值。"
                 "A4（困难家庭优先点，priority=1）在 L3 停电中无任何可守备电，属于联络保障缺口，"
                 "处置方向是改联络保障（增加合规模块/拆分负载），不是调拨地理接近但接不上的设备。")
    lines.append("- U4（east，72Wh 核实）只能接 G2 与 A3；A2 没有任何可接入的电池布线，"
                 "L2 停电下 A2 的确定保障只能靠 R2/G1 链路：R2 可由 U2 单点保障（35W），"
                 "但 A2 本机 28W 无备电端口，需补设备或新增布线。")
    lines.append("- G1 是全拓扑单一汇聚点：L3 停电时除可能的 G2 路径外全网失联，"
                 "DP2（U3 守 G1，20W）是当前杠杆最高的签收安排，应优先保留并复核其 80Wh 计量时效。")
    lines.append("")
    lines.append("### 6.3 数据与方法局限（分别列示）")
    lines.append("")
    lines.append("- 新拓扑样本：切换后完整事件仅 "
                 f"{hist['post_switch_n']} 起，分布尾部不稳定，R2 共享中继的共因效应还会随样本变化。")
    lines.append("- 事件不完整：INC00、INC07、INC14 恢复时间缺失（maintenance/partial），"
                 "maintenance 类停电时长分布因此右删失，不能当作已恢复的完整样本。")
    lines.append("- 电量不足：U2 最新计量 suspect；全部电池的最近核实计量都早于 7/30 演练日，"
                 "演练实测偏短应以现场复测电量重算，而不是沿用旧 Wh。")
    lines.append("- 路径不确定：R2→G2（X8）为待证实边，A2 在 L2+L3 叠加停电中的可能可用分钟已单列，"
                 "未并入确定在线。")
    lines.append("")
    return lines


def main() -> None:
    tables = load_tables()
    nodes, links, outages, meters, wiring = build_models(tables)
    capacities, cap_notes = capacity_policy(meters)
    wiring_mapping = wiring_maps(wiring)
    plans = parse_plans(tables)
    plan_rows = evaluate_plans(plans, nodes, wiring_mapping, capacities)
    hist = analyze_history(nodes, links, outages, meters, wiring)
    drill_results = evaluate_drills(tables, nodes, links, plans, capacities, wiring_mapping)

    report = ["# 共因停电与备电投放分析报告", ""]
    report += _topology_lines(nodes, links)
    report += _history_lines(nodes, hist)
    report += _capacity_lines(capacities, cap_notes)
    report += _plan_lines(nodes, plan_rows)
    report += _drill_lines(nodes, drill_results, plan_rows)
    report += _recommend_lines(nodes, hist, plan_rows, drill_results, capacities)

    out_path = ROOT / "docs" / "analysis_report.md"
    out_path.write_text("\n".join(report) + "\n", encoding="utf-8")

    print(f"报告已写入 {out_path.relative_to(ROOT)}")
    print(f"完整事件 {len(hist['complete'])} 起，删失事件 {len(hist['censored'])} 起")
    for r in drill_results:
        sc = r["scenario"]
        print(f"{sc['id']} {sc['node']}: 已签收确定在线 {r['robust_up']} 分钟 / "
              f"承诺 {sc['min_guaranteed']} / 实测 {r['actual']}")
    for row in plan_rows:
        if not row["feasible"]:
            print(f"安排 {row['plan'].id} 不成立")


if __name__ == "__main__":
    main()
