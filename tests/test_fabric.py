"""布面模型单元测试：朴素参照实现 + 随机对拍 + 边界与大布面场景。"""

import random
import time
import unittest

from app.fabric import MAX_SIDE, Fabric, FabricError


def brute_runs(seq):
    """朴素整线枚举：返回 [(start, end_exclusive, value), ...]。"""
    if not seq:
        return []
    runs = []
    start = 0
    for i in range(1, len(seq)):
        if seq[i] != seq[i - 1]:
            runs.append((start, i, seq[i - 1]))
            start = i
    runs.append((start, len(seq), seq[-1]))
    return runs


def materialize(fabric):
    """把当前布面物化成二维列表（仅测试用）。"""
    return [
        [fabric.value_at(r, c) for c in range(fabric.width)]
        for r in range(fabric.height)
    ]


def expected_row(fabric, r):
    return [fabric.value_at(r, c) for c in range(fabric.width)]


def expected_col(fabric, c):
    return [fabric.value_at(r, c) for r in range(fabric.height)]


class FabricModelTests(unittest.TestCase):
    def assertRunsMatch(self, fabric, kind, line, expect):
        got = list(fabric.iter_runs(kind, line))
        self.assertEqual(got, expect)

    def test_basic_periodic_runs(self):
        # 纹样 [1,0,0] 横向平铺 4 次 => 1 0 0 | 1 0 0 | 1 0 0 | 1 0 0
        f = Fabric([[1, 0, 0]], 1, 4, 2)
        seq = expected_row(f, 0)
        self.assertEqual(seq, [1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0])
        self.assertRunsMatch(f, "h", 0, brute_runs(seq))
        # 列方向：每列恒定
        for c, v in enumerate(seq):
            self.assertRunsMatch(f, "v", c, [(0, 1, v)])

    def test_overlimit_and_edge_truncation(self):
        # 全 1 纹样，10×10，上限 3：每行/列只有一段 [0,10)，按布边截断且超限
        f = Fabric([[1]], 10, 10, 3)
        self.assertEqual(list(f.overlimit_runs("h", 4)), [(0, 10, 1)])
        self.assertEqual(list(f.overlimit_runs("v", 7)), [(0, 10, 1)])
        # 与窗口相交：窗口在中间，返回的仍是整段坐标
        self.assertEqual(
            list(f.overlimit_intersecting("h", 4, 3, 6)), [(0, 10, 1)]
        )
        # 窗口在布边外方向也按实际布边截断
        self.assertEqual(
            list(f.overlimit_intersecting("v", 7, 0, 2)), [(0, 10, 1)]
        )
        # 不相交的窗口没有段
        self.assertEqual(list(f.overlimit_intersecting("h", 4, 10, 13)), [])
        # 恰好等于上限不算超限（长度需“大于”上限）
        f2 = Fabric([[1]], 1, 3, 3)
        self.assertEqual(list(f2.overlimit_runs("h", 0)), [])
        self.assertEqual(list(f2.overlimit_intersecting("h", 0, 0, 3)), [])

    def test_flip_merge_split_and_diff(self):
        f = Fabric([[1]], 10, 10, 3)
        action, dh, dv = f.flip(0, 5)
        self.assertEqual(action["from"], 1)
        self.assertEqual(action["to"], 0)
        # 原整段消失，拆成两段 1（长度 5）和一段 0（长度 1，不超限）
        self.assertEqual(len(dh["removed"]), 1)
        self.assertEqual(dh["removed"][0]["start"], 0)
        self.assertEqual(dh["removed"][0]["end"], 10)
        self.assertEqual({(d["start"], d["end"]) for d in dh["added"]},
                         {(0, 5), (6, 10)})
        # 第 5 列原来也是整条 1 超限；翻成 0 后剩一段 [1,10) 的 1，长度 9 仍超限
        self.assertEqual(len(dv["removed"]), 1)
        self.assertEqual([(d["start"], d["end"]) for d in dv["added"]], [(1, 10)])
        # 实际段与朴素枚举一致
        self.assertRunsMatch(f, "h", 0, brute_runs(expected_row(f, 0)))
        self.assertRunsMatch(f, "v", 5, brute_runs(expected_col(f, 5)))
        # run_at 返回包含某点的整段
        self.assertEqual(f.run_at("h", 0, 0), (0, 5, 1))
        self.assertEqual(f.run_at("h", 0, 5), (5, 6, 0))
        self.assertEqual(f.run_at("h", 0, 9), (6, 10, 1))

    def test_revert_restores_base(self):
        f = Fabric([[1, 0]], 1, 5, 2)
        f.flip(0, 1)  # 0 -> 1，和左侧的 1 连成更长的段
        self.assertTrue((1 in f.row_edits[0]))
        self.assertEqual(f.value_at(0, 1), 1)
        action, dh, _ = f.revert(0, 1)
        self.assertEqual(action["to"], 0)
        self.assertNotIn(0, f.row_edits)
        self.assertNotIn(1, f.col_edits)
        self.assertEqual(f.value_at(0, 1), 0)
        # 撤销后回到基础纹样，段枚举与未改动一致
        base = Fabric([[1, 0]], 1, 5, 2)
        self.assertEqual(list(f.iter_runs("h", 0)), list(base.iter_runs("h", 0)))
        # 撤销未改动的格应报错
        with self.assertRaises(FabricError):
            f.revert(0, 0)

    def test_flip_twice_empties_edit_store(self):
        f = Fabric([[1, 0]], 2, 2, 1)
        f.flip(1, 1)
        self.assertIn(1, f.row_edits)
        f.flip(1, 1)  # 再翻一次 => 回到基础值，等同于撤掉改动
        self.assertNotIn(1, f.row_edits)
        self.assertNotIn(1, f.col_edits)
        self.assertEqual(f.snapshot()["edits"], [])

    def test_random_fuzz_against_brute_force(self):
        rng = random.Random(20261201)
        for trial in range(40):
            ph, pw = rng.randint(1, 5), rng.randint(1, 5)
            pattern = [[rng.randint(0, 1) for _ in range(pw)] for _ in range(ph)]
            f = Fabric(pattern, rng.randint(1, 6), rng.randint(1, 6),
                       rng.randint(1, 4))
            # 随机翻若干格（允许重复翻转）
            for _ in range(rng.randint(0, f.height * f.width)):
                f.flip(rng.randrange(f.height), rng.randrange(f.width))
            grid = materialize(f)
            for r in range(f.height):
                self.assertEqual(list(f.iter_runs("h", r)), brute_runs(grid[r]))
            for c in range(f.width):
                col = [grid[r][c] for r in range(f.height)]
                self.assertEqual(list(f.iter_runs("v", c)), brute_runs(col))
            # 超限段对拍
            limit = f.max_float
            for r in range(f.height):
                expect = [x for x in brute_runs(grid[r]) if x[1] - x[0] > limit]
                self.assertEqual(list(f.overlimit_runs("h", r)), expect)
                # 随机窗口的相交查询
                lo = rng.randrange(f.width)
                hi = rng.randrange(lo, f.width) + 1
                got = list(f.overlimit_intersecting("h", r, lo, hi))
                self.assertEqual(
                    got,
                    [x for x in expect if not (x[1] <= lo or x[0] >= hi)],
                )
            for c in range(f.width):
                col = [grid[r][c] for r in range(f.height)]
                expect = [x for x in brute_runs(col) if x[1] - x[0] > limit]
                self.assertEqual(list(f.overlimit_runs("v", c)), expect)
            # run_at 对拍
            r = rng.randrange(f.height)
            for s, e, v in brute_runs(grid[r]):
                for p in (s, (s + e - 1) // 2, e - 1):
                    self.assertEqual(f.run_at("h", r, p), (s, e, v))

    def test_large_fabric_is_on_demand(self):
        # 每边十万格、10^10 个格：不得物化，窗口与改动仍要快速返回。
        # 恒定 1 纹样平铺成 100000 × 100000；把一个 0 格翻成 1 即与整条合并。
        f = Fabric([[1]], 100000, 100000, 5)
        self.assertEqual((f.height, f.width), (100000, 100000))
        f.flip(50000, 50000)  # 1 -> 0，先在整段中切出一个 0 格
        t0 = time.time()
        action, dh, dv = f.flip(50000, 50000)  # 再翻回 1，两段重新合并
        elapsed = time.time() - t0
        self.assertLess(elapsed, 2.0, f"单格翻转耗时 {elapsed:.2f}s 过长")
        # 合并后重新出现整条 [0,100000) 的超限段
        self.assertTrue(any(d["length"] > f.max_float for d in dh["added"]))
        # 远端窗口照常按需生成
        t0 = time.time()
        segs = list(f.overlimit_intersecting("h", 50000, 0, 30))
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(segs, [(0, 100000, 1)])
        # 在远离此前改动点的位置开窗，窗外改动仍计入整行/整列
        f.flip(0, 0)
        far = list(f.overlimit_intersecting("h", 0, 90000, 90030))
        self.assertEqual(far, [(1, 100000, 1)])  # 整段起点 1 在窗口之外
        near = list(f.overlimit_intersecting("h", 0, 0, 30))
        self.assertEqual(near, [(1, 100000, 1)])

    def test_max_side_limit_and_validation(self):
        with self.assertRaises(FabricError):
            Fabric([[1]], 100001, 1, 1)
        with self.assertRaises(FabricError):
            Fabric([[1]], 1, 100001, 1)
        # 恰好十万允许
        f = Fabric([[1]], 100000, 1, 1)
        self.assertEqual(f.height, MAX_SIDE)
        with self.assertRaises(FabricError):
            Fabric([[1, 0], [1]], 1, 1, 1)           # 行不齐
        with self.assertRaises(FabricError):
            Fabric([[1, 2]], 1, 1, 1)               # 非法值
        with self.assertRaises(FabricError):
            Fabric([[1]], 0, 1, 1)                  # 重复次数非正
        with self.assertRaises(FabricError):
            Fabric([[1]], 1, 1, 0)                  # 上限非正
        f = Fabric([[1]], 2, 2, 1)
        with self.assertRaises(FabricError):
            f.flip(2, 0)
        with self.assertRaises(FabricError):
            f.flip(0, -1)

    def test_cross_window_edits_still_counted(self):
        # 在窗口 A 改格，跳到不相邻的窗口 B：A 处浮线仍在整行计算中保留
        f = Fabric([[1]], 1, 100, 3)
        f.flip(0, 10)   # 行 0 被切成两段 1：[0,10) 与 [11,100)，均超限
        f.flip(0, 80)   # 再切成 [0,10)、[11,80)、[81,100)
        far = list(f.overlimit_intersecting("h", 0, 50, 60))
        starts = sorted(s for s, e, v in far)
        self.assertIn(11, starts)       # 起点 11 在窗口外的段仍计入
        # 另一个窗口看到最左段
        left = list(f.overlimit_intersecting("h", 0, 0, 5))
        self.assertEqual([s for s, e, v in left], [0])
        # 撤销窗外改动后，段重新合并
        f.revert(0, 10)
        merged = list(f.overlimit_intersecting("h", 0, 50, 60))
        self.assertEqual([(s, e) for s, e, v in merged], [(0, 80)])

    # ------------------------------------------------------------------ #
    # 密集同值改格连成长浮线后的单格试改
    # ------------------------------------------------------------------ #
    @staticmethod
    def _build_long_float(fabric, row, col_start, col_end):
        """把交错的 0/1 格改成同值，接成一条长浮线（1 为“上”）。"""
        for c in range(col_start, col_end, 2):
            while fabric.value_at(row, c) != 1:
                fabric.flip(row, c)

    def test_dense_edit_float_single_flip_is_fast_and_exact(self):
        # 100000 宽、基础交错 1/0；把 [2001, 4001) 之间的 0 改成 1，
        # 连成 [2000, 4001) 的一条 2000 格长浮线（> 上限 50）。
        f = Fabric([[1, 0]], 1, 50000, 50)
        self._build_long_float(f, 0, 2001, 4001)
        self.assertEqual(f.run_at("h", 0, 3000), (2000, 4001, 1))
        self.assertEqual(list(f.overlimit_intersecting("h", 0, 2900, 2930)),
                         [(2000, 4001, 1)])

        # 在长浮线中间再改一格：必须快速返回，且 diff 与朴素枚举一致。
        grid = materialize(f)
        before = {(s, e, v) for s, e, v in brute_runs(grid[0])
                  if e - s > f.max_float}
        t0 = time.time()
        _, dh, _ = f.flip(0, 3000)
        elapsed = time.time() - t0
        self.assertLess(elapsed, 0.5, f"长浮线中单格试改耗时 {elapsed:.3f}s 过长")
        grid = materialize(f)
        after = {(s, e, v) for s, e, v in brute_runs(grid[0])
                 if e - s > f.max_float}
        self.assertEqual({(d["start"], d["end"], d["value"]) for d in dh["added"]},
                         after - before)
        self.assertEqual({(d["start"], d["end"], d["value"]) for d in dh["removed"]},
                         before - after)
        # 一格 0 把长浮线切成两段，均超限
        self.assertEqual(sorted((d["start"], d["end"]) for d in dh["added"]),
                         [(2000, 3000), (3001, 4001)])

    def test_dense_edit_skip_does_not_scale_with_edit_count(self):
        # 在同一段浮线里，改格数从 ~500 增到 ~8000，单格试改耗时不随改格
        # 数量线性放大（端点查询直接跳过整段密集改格）。
        def timed(n_edits):
            f = Fabric([[1, 0]], 1, 50000, 20)
            for c in range(2001, 2001 + n_edits * 2, 2):
                f.flip(0, c)
            t0 = time.time()
            for c in range(2000, 2000 + 20):
                f.flip(0, c)
                f.flip(0, c)
            return time.time() - t0

        small, large = timed(250), timed(2000)
        self.assertLess(large, small * 6 + 0.5,
                        f"改格 8 倍后耗时放大过多：{small:.3f}s -> {large:.3f}s")

    def test_high_max_float_single_flip_is_fast(self):
        # 上限 50000 的两段式布面：单格试改只查邻接的 3 个段，不随上限扫描。
        f = Fabric([[1]], 100000, 100000, 50000)
        self.assertEqual(f.run_at("h", 0, 0), (0, 100000, 1))
        t0 = time.time()
        action, dh, dv = f.flip(50000, 50000)
        self.assertLess(time.time() - t0, 0.5, "高上限下单格试改过慢")
        # 100000 的整段被切成两段 50000，长度不 > 50000，故只报消失
        self.assertEqual({(d["start"], d["end"]) for d in dh["removed"]},
                         {(0, 100000)})
        self.assertEqual(dh["added"], [])
        # 撤销后接回：整段重新出现
        _, dh2, dv2 = f.revert(50000, 50000)
        self.assertEqual({(d["start"], d["end"]) for d in dh2["added"]},
                         {(0, 100000)})
        self.assertEqual(dh2["removed"], [])

    def test_dense_run_window_query_skips_edits(self):
        # 窗口落在密集改格连成的长段中：窗口查询直接跳过整段改格。
        f = Fabric([[1, 0]], 1, 50000, 20)
        for c in range(2001, 12001, 2):
            f.flip(0, c)
        self.assertEqual(f.run_at("h", 0, 7000), (2000, 12001, 1))
        t0 = time.time()
        for _ in range(200):
            got = list(f.overlimit_intersecting("h", 0, 6990, 7020))
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(got, [(2000, 12001, 1)])
        # 长段跨窗：窗口只与中段相交，仍返回整段坐标
        self.assertEqual(list(f.overlimit_intersecting("h", 0, 11990, 12010)),
                         [(2000, 12001, 1)])

    def test_dense_edit_indices_stay_sparse(self):
        # 零星改格时索引规模与改格数同阶；改格撤销后线索引收回。
        f = Fabric([[1, 0, 1]], 2, 2, 1)
        f.flip(0, 1)
        f.flip(1, 4)
        n_edits = sum(len(cols) for cols in f.row_edits.values())
        total = sum(len(ix.positions) + len(ix.special_true) + len(ix.blocked)
                    for store in f._line_idx.values() for ix in store.values())
        self.assertLessEqual(total, 8 * n_edits)  # 至多常数倍
        line_h = f._line_idx["h"].get(0)
        self.assertEqual(line_h.positions, [1])
        self.assertLess(len(line_h.special_true), 4)
        self.assertLess(len(line_h.blocked), 4)
        f.revert(0, 1)
        f.revert(1, 4)
        self.assertEqual(f._line_idx, {"h": {}, "v": {}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
