"""HTTP API 测试：建布面、窗口查询、翻转、撤销、跨窗查询、参数校验。"""

import unittest

from app import create_app


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()

    def create(self, pattern=None, rep_h=4, rep_w=4, max_float=2):
        resp = self.client.post("/api/fabric", json={
            "pattern": pattern or [[1, 0, 0, 0], [0, 1, 0, 0],
                                   [0, 0, 1, 0], [0, 0, 0, 1]],
            "rep_h": rep_h, "rep_w": rep_w, "max_float": max_float,
        })
        self.assertEqual(resp.status_code, 200, resp.data)
        return resp.get_json()["fabric"]

    def test_full_flow_single_cell_and_cross_window(self):
        fabric = self.create()
        self.assertEqual((fabric["height"], fabric["width"]), (16, 16))

        # 初始窗口 30×30（布面只有 16×16，按布边截断）
        resp = self.client.get("/api/view?r0=0&c0=0&rows=30&cols=30")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["window"], {"r0": 0, "c0": 0, "r1": 16, "c1": 16})
        self.assertEqual(len(data["cells"]), 16)
        self.assertEqual(len(data["cells"][0]), 16)
        base_00 = data["cells"][0][0]

        # 翻转单格：只动这一格
        resp = self.client.post("/api/cell/flip", json={"r": 0, "c": 0})
        self.assertEqual(resp.status_code, 200)
        flip = resp.get_json()
        self.assertEqual(flip["action"]["from"], base_00)
        self.assertEqual(flip["action"]["to"], 1 - base_00)
        self.assertTrue(flip["edited"])
        self.assertIn("row_diff", flip)
        self.assertIn("col_diff", flip)
        self.assertEqual(flip["row_diff"]["line"], 0)
        self.assertEqual(flip["col_diff"]["line"], 0)

        # 再查窗口，该格值已变且被标记为已改动
        data = self.client.get("/api/view?r0=0&c0=0").get_json()
        self.assertEqual(data["cells"][0][0], 1 - base_00)
        self.assertIn([0, 0], data["edited"])

        # 撤掉单格改动，恢复基础值
        resp = self.client.post("/api/cell/revert", json={"r": 0, "c": 0})
        self.assertEqual(resp.status_code, 200)
        revert = resp.get_json()
        self.assertEqual(revert["action"]["to"], base_00)
        self.assertFalse(revert["edited"])
        data = self.client.get("/api/view?r0=0&c0=0").get_json()
        self.assertEqual(data["cells"][0][0], base_00)
        self.assertNotIn([0, 0], data["edited"])

    def test_segments_carry_full_coordinates_and_survive_window_jump(self):
        # 全 1 布面 20×20，上限 4：每行/列都是一条超限整段
        self.create(pattern=[[1]], rep_h=20, rep_w=20, max_float=4)
        data = self.client.get("/api/view?r0=5&c0=7&rows=6&cols=8").get_json()
        self.assertEqual(data["window"]["r0"], 5)
        h = data["segments"]["horizontal"]
        v = data["segments"]["vertical"]
        # 窗口内 6 行、8 列各一条，坐标都是整段 [0,20)
        self.assertEqual(len(h), 6)
        self.assertEqual(len(v), 8)
        for seg in h:
            self.assertEqual(seg["start"], [seg["row"], 0])
            self.assertEqual(seg["end"], [seg["row"], 19])
            self.assertEqual(seg["length"], 20)
        for seg in v:
            self.assertEqual(seg["start"], [0, seg["col"]])
            self.assertEqual(seg["end"], [19, seg["col"]])

        # 在 (0,0) 改动（不在当前窗口），跳到另一窗口查询，改动仍被计入
        self.client.post("/api/cell/flip", json={"r": 0, "c": 0})
        far = self.client.get("/api/view?r0=10&c0=10&rows=5&cols=5").get_json()
        # 行 0、列 0 不在该窗口，看不到；但行 10..14 的整段仍在
        self.assertTrue(all(s["row"] >= 10 for s in far["segments"]["horizontal"]))
        # 回到包含改动影响的窗口：行 0 的段已被截断为 [1,20)
        top = self.client.get("/api/view?r0=0&c0=10&rows=2&cols=5").get_json()
        row0 = [s for s in top["segments"]["horizontal"] if s["row"] == 0][0]
        self.assertEqual(row0["start"], [0, 1])
        self.assertEqual(row0["end"], [0, 19])

    def test_view_size_limited_to_30(self):
        self.create()
        resp = self.client.get("/api/view?r0=0&c0=0&rows=31&cols=30")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("30", resp.get_json()["error"])
        resp = self.client.get("/api/view?r0=0&c0=0&rows=0&cols=30")
        self.assertEqual(resp.status_code, 400)

    def test_jump_clamps_to_fabric_bounds(self):
        self.create(rep_h=2, rep_w=2)  # 8×8
        data = self.client.get("/api/view?r0=999&c0=-5&rows=30&cols=30").get_json()
        self.assertEqual(data["window"]["r0"], 7)
        self.assertEqual(data["window"]["c0"], 0)
        self.assertEqual(data["window"]["r1"], 8)
        self.assertEqual(data["window"]["c1"], 8)

    def test_errors_and_state_guard(self):
        # 未建布面前查询应报错
        fresh = create_app().test_client()
        self.assertEqual(fresh.get("/api/view").status_code, 400)
        # 建布面参数非法
        resp = self.client.post("/api/fabric", json={
            "pattern": [[1]], "rep_h": 100001, "rep_w": 1, "max_float": 2,
        })
        self.assertEqual(resp.status_code, 400)
        # 撤销未改动格报错
        self.create()
        resp = self.client.post("/api/cell/revert", json={"r": 1, "c": 1})
        self.assertEqual(resp.status_code, 400)
        # 越界坐标报错
        resp = self.client.post("/api/cell/flip", json={"r": 16, "c": 0})
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
