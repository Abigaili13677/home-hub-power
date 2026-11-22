"""分析引擎的业务口径测试。"""
import sys
import unittest
from datetime import datetime, timedelta, date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from risk.engine import (
    UP, DOWN, POSSIBLE, SWITCH_DATE,
    load_tables, build_models, active_links, chain_state, chains_for, group_incidents,
    parse_plans, wiring_maps, simulate_scenario, summarize, overlap, minutes_between,
)
from risk.backup import capacity_policy, evaluate_plans, evaluate_drills
from risk.history import analyze_history


class FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tables = load_tables()
        cls.nodes, cls.links, cls.outages, cls.meters, cls.wiring = build_models(cls.tables)
        cls.wmap = wiring_maps(cls.wiring)
        cls.caps, cls.cap_notes = capacity_policy(cls.meters)
        cls.plans = parse_plans(cls.tables)


class TopologyTest(FixtureTest):
    def test_switch_changes_a2_uplink_by_time(self):
        old = active_links(self.links, date(2026, 6, 19))
        new = active_links(self.links, SWITCH_DATE)
        self.assertIn("X2", {l.id for l in old})
        self.assertNotIn("X2", {l.id for l in new})
        self.assertIn("X3", {l.id for l in new})
        # 切换前 A2 经 R1；切换后经 R2
        self.assertEqual(chains_for("A2", old, self.nodes), [["A2", "R1", "G1"]])
        self.assertEqual(
            sorted(chains_for("A2", new, self.nodes)),
            sorted([["A2", "R2", "G1"], ["A2", "R2", "G2"]]),
        )

    def test_terminal_down_when_uplink_broken_but_local_powered(self):
        # L1 停电：A1 本机失电；构造 R1 失电但 A1 通电的情形 -> 仍 down
        links = active_links(self.links, date(2026, 6, 19))
        powered = set(self.nodes) - {"R1", "G1"}
        self.assertEqual(chain_state("A1", links, self.nodes, powered), DOWN)
        # 全链路通电 -> up
        self.assertEqual(chain_state("A1", links, self.nodes, set(self.nodes)), UP)

    def test_uncertain_edge_gives_possible_not_up(self):
        links = active_links(self.links, SWITCH_DATE)
        # L2+L3 停电：R2、G1、A2 均失电；只让 G2 路径通电时，A2 只能 possible
        powered = set(self.nodes) - {"A2", "R2", "G1"}
        powered.add("A2")  # 假设备电让 A2 本机通电，但 R2/G1 不通
        self.assertEqual(chain_state("A2", links, self.nodes, powered), DOWN)
        powered.add("R2")  # R2 通电后可走待证实的 G2
        self.assertEqual(chain_state("A2", links, self.nodes, powered), POSSIBLE)
        powered.add("G1")  # 确定路径恢复 -> up
        self.assertEqual(chain_state("A2", links, self.nodes, powered), UP)


class IncidentTest(FixtureTest):
    def test_incident_grouping_is_common_cause_only(self):
        groups = group_incidents(self.outages)
        # 同一 incident 下的回路视为关联；不同 incident 即便时间相邻也是独立故障
        self.assertEqual({e.feeder for e in groups["INC01"]}, {"L1", "L2", "L3"})
        self.assertTrue(all(e.incident == "INC01" for e in groups["INC01"]))

    def test_censored_incidents_excluded_from_distribution(self):
        hist = analyze_history(self.nodes, self.links, self.outages, self.meters, self.wiring)
        censored = {r["incident"] for r in hist["censored"]}
        complete = {r["incident"] for r in hist["complete"]}
        self.assertEqual(censored, {"INC00", "INC07", "INC14"})
        self.assertTrue(censored.isdisjoint(complete))
        self.assertEqual(len(complete), 17)

    def test_known_incident17_possible_window(self):
        hist = analyze_history(self.nodes, self.links, self.outages, self.meters, self.wiring)
        row = next(r for r in hist["complete"] if r["incident"] == "INC17")
        self.assertEqual(row["terminal_down"]["A2"], 90)
        self.assertEqual(row["terminal_possible"]["A2"], 60)
        self.assertEqual(row["terminal_possible"]["A1"], 0)

    def test_known_incident13_full_three_feeder_loss(self):
        hist = analyze_history(self.nodes, self.links, self.outages, self.meters, self.wiring)
        row = next(r for r in hist["complete"] if r["incident"] == "INC13")
        self.assertEqual(row["terminal_down"]["A1"], 300)
        self.assertEqual(row["terminal_down"]["A3"], 240)
        self.assertEqual(row["pair_loss"][("north", "west")], 240)


class BatteryPolicyTest(FixtureTest):
    def test_suspect_reading_not_used_for_capacity(self):
        self.assertEqual(self.caps["U2"].wh, 95)
        self.assertEqual(self.caps["U2"].basis, "verified-latest")
        self.assertTrue(any("suspect" in n for n in self.cap_notes))

    def test_shared_load_counted_once_and_capped(self):
        rows = {r["plan"].id: r for r in
                evaluate_plans(self.plans, self.nodes, self.wmap, self.caps)}
        # DP3: R2 35W + A4 26W = 61W > 60W 上限
        self.assertTrue(rows["DP3"]["overload"])
        self.assertFalse(rows["DP3"]["feasible"])
        # DP1: 24+46=70W <= 90W，续航按总负载一次性计算
        dp1 = rows["DP1"]
        self.assertTrue(dp1["feasible"])
        self.assertAlmostEqual(dp1["runtime_minutes"], 106 / 70 * 60, places=1)

    def test_accepted_plan_blocks_proposed_reassignment(self):
        rows = {r["plan"].id: r for r in
                evaluate_plans(self.plans, self.nodes, self.wmap, self.caps)}
        self.assertIn("DP1", rows["DP4"]["conflicts_with_accepted"])
        self.assertFalse(rows["DP4"]["feasible"])


class ScenarioSimulationTest(FixtureTest):
    def _horizon(self):
        return datetime(2026, 7, 30, 9, 0), datetime(2026, 7, 30, 12, 0)

    def test_accepted_backup_holds_a1_about_91_minutes_then_dies(self):
        h = self._horizon()
        accepted = [p for p in self.plans if p.state == "accepted"]
        res = simulate_scenario("L01", h, {"L1": h, "L3": h},
                                self.nodes, self.links, accepted, self.caps, self.wmap)
        up = sum(minutes_between(s.start, s.end) for s in res.segments
                 if s.terminal_states["A1"] == UP)
        # 106Wh / 70W ≈ 90.86 分钟，四舍五入为 91 分钟在线
        self.assertEqual(up, 91)
        # 耗尽时刻在 10:30 后不久
        self.assertIsNotNone(res.battery_death["U1"])
        self.assertGreaterEqual(res.battery_death["U1"], datetime(2026, 7, 30, 10, 30))
        # U3 只带 G1(20W)，180 分钟用 60Wh，不耗尽
        self.assertIsNone(res.battery_death["U3"])

    def test_no_backup_for_a4(self):
        h = self._horizon()
        accepted = [p for p in self.plans if p.state == "accepted"]
        res = simulate_scenario("L02", h, {"L1": h, "L3": h},
                                self.nodes, self.links, accepted, self.caps, self.wmap)
        self.assertEqual(res.terminal_down["A4"], 180)

    def test_move_minutes_makes_battery_unavailable_in_transit(self):
        # U2 接到 A2 需 15 分钟调拨：构造 09:00 起 L2 停电，安排 09:00 生效
        h = (datetime(2026, 7, 30, 9, 0), datetime(2026, 7, 30, 10, 0))
        plan = next(p for p in self.plans if p.id == "DP3")
        plan.nodes = ["A2"]  # 仅保留可接线节点，规避 60W 上限问题
        res = simulate_scenario("move", h, {"L2": h}, self.nodes, self.links,
                                [plan], self.caps, self.wmap)
        # 前 15 分钟 A2 本机失电且上行 R2 也失电 -> down；之后 A2 由 U2 供电，
        # 但 R2 无电，A2 仍 down（上行断开），这里只验证调拨途中不供电
        first = res.segments[0]
        self.assertEqual(first.end - first.start, timedelta(minutes=15))
        self.assertEqual(first.terminal_states["A2"], DOWN)

    def test_unconnectable_nearby_battery_cannot_help(self):
        # U4 在 east，只能接 G2/A3；L1 停电下对 A1 无可接节点
        h = self._horizon()
        from risk.engine import Plan
        fake = Plan("PX", "U4", ["A1"], "proposed", h[0], h[1])
        res = simulate_scenario("geo", h, {"L1": h}, self.nodes, self.links,
                                [fake], self.caps, self.wmap)
        self.assertTrue(any("A1" in x for x in res.infeasible))

    def test_drill_guarantee_reconciliation(self):
        results = evaluate_drills(self.tables, self.nodes, self.links,
                                  self.plans, self.caps, self.wmap)
        by_id = {r["scenario"]["id"]: r for r in results}
        # L01 估计约 91 分钟达标，但实测 76 分钟，差异可被解释
        l01 = by_id["L01"]
        self.assertTrue(l01["guarantee_met_robust"])
        self.assertEqual(l01["actual"] - l01["robust_up"], -15)
        # L02 守不住，实测 0；L03 无演练值
        self.assertFalse(by_id["L02"]["guarantee_met_robust"])
        self.assertIsNone(by_id["L03"]["actual"])


class UtilTest(unittest.TestCase):
    def test_summarize_and_overlap(self):
        d = summarize([30, 60, 90])
        self.assertEqual(d["n"], 3)
        self.assertEqual(d["min"], 30)
        self.assertEqual(d["max"], 90)
        t0 = datetime(2026, 1, 1, 9, 0)
        self.assertEqual(overlap((t0, t0 + timedelta(minutes=60)),
                                 (t0 + timedelta(minutes=30), t0 + timedelta(minutes=90))), 30)
        self.assertEqual(overlap((t0, t0 + timedelta(minutes=10)),
                                 (t0 + timedelta(minutes=30), t0 + timedelta(minutes=40))), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
