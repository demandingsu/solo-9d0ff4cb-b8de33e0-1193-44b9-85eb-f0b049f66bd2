"""Flask 试织页：录入纹样/重复次数/浮线上限，按需查看布面并试改单格。"""

from threading import Lock

from flask import Flask, jsonify, render_template, request

from .fabric import MAX_VIEW, Fabric, FabricError


def create_app():
    app = Flask(__name__)
    state = {"fabric": None}
    lock = Lock()

    # ------------------------------------------------------------------ #
    # 序列化辅助
    # ------------------------------------------------------------------ #
    def seg_h(line, run):
        s, e, v = run
        return {
            "kind": "h",
            "row": line,
            "col_start": s,
            "col_end": e - 1,
            "start": [line, s],
            "end": [line, e - 1],
            "value": v,
            "length": e - s,
        }

    def seg_v(line, run):
        s, e, v = run
        return {
            "kind": "v",
            "col": line,
            "row_start": s,
            "row_end": e - 1,
            "start": [s, line],
            "end": [e - 1, line],
            "value": v,
            "length": e - s,
        }

    def require_fabric():
        fabric = state["fabric"]
        if fabric is None:
            raise FabricError("尚未建立布面，请先在上方录入纹样并开织")
        return fabric

    @app.errorhandler(FabricError)
    def handle_fabric_error(err):
        return jsonify({"error": str(err)}), 400

    # ------------------------------------------------------------------ #
    # 页面
    # ------------------------------------------------------------------ #
    @app.get("/")
    def index():
        return render_template("index.html", max_view=MAX_VIEW)

    # ------------------------------------------------------------------ #
    # API
    # ------------------------------------------------------------------ #
    @app.post("/api/fabric")
    def create_fabric():
        """建立一块新布面（录入纹样、横竖重复次数、浮线长度上限）。"""
        data = request.get_json(force=True, silent=True) or {}
        with lock:
            fabric = Fabric(
                data.get("pattern"),
                data.get("rep_h"),
                data.get("rep_w"),
                data.get("max_float"),
            )
            state["fabric"] = fabric
            return jsonify({"ok": True, "fabric": fabric.snapshot()})

    @app.get("/api/fabric")
    def get_fabric():
        with lock:
            fabric = require_fabric()
            return jsonify({"ok": True, "fabric": fabric.snapshot()})

    @app.get("/api/view")
    def view():
        """返回从 (r0, c0) 起最多 30×30 格的窗口，及与窗口相交的超限整段。

        超限段按整行/整列计算（含窗外格），只按“是否与窗口相交”筛选，
        因此换到别处查看时，窗外改动造成的浮线照样计入。
        """
        with lock:
            fabric = require_fabric()
            r0 = request.args.get("r0", 0, type=int)
            c0 = request.args.get("c0", 0, type=int)
            rows = request.args.get("rows", MAX_VIEW, type=int)
            cols = request.args.get("cols", MAX_VIEW, type=int)
            if rows <= 0 or cols <= 0 or rows > MAX_VIEW or cols > MAX_VIEW:
                raise FabricError(f"窗口单边需在 1..{MAX_VIEW} 格之间")
            r0 = max(0, min(r0, fabric.height - 1))
            c0 = max(0, min(c0, fabric.width - 1))
            r1 = min(fabric.height, r0 + rows)
            c1 = min(fabric.width, c0 + cols)

            cells = [
                [fabric.value_at(r, c) for c in range(c0, c1)]
                for r in range(r0, r1)
            ]
            edited = []
            for r in range(r0, r1):
                line_edits = fabric.row_edits.get(r)
                if line_edits:
                    for c in line_edits:
                        if c0 <= c < c1:
                            edited.append((r - r0, c - c0))

            horizontal, vertical = [], []
            for r in range(r0, r1):
                for run in fabric.overlimit_intersecting("h", r, c0, c1):
                    horizontal.append(seg_h(r, run))
            for c in range(c0, c1):
                for run in fabric.overlimit_intersecting("v", c, r0, r1):
                    vertical.append(seg_v(c, run))

            return jsonify({
                "ok": True,
                "window": {"r0": r0, "c0": c0, "r1": r1, "c1": c1},
                "cells": cells,
                "edited": sorted(edited),
                "segments": {"horizontal": horizontal, "vertical": vertical},
            })

    @app.post("/api/cell/flip")
    def cell_flip():
        """点格翻转：只翻转所选位置，并回报该行、该列超限段的新增与消失。"""
        data = request.get_json(force=True, silent=True) or {}
        with lock:
            fabric = require_fabric()
            action, diff_h, diff_v = fabric.flip(
                int(data["r"]), int(data["c"])
            )
            return jsonify({
                "ok": True,
                "action": action,
                "value": fabric.value_at(action["r"], action["c"]),
                "edited": (
                    action["r"] in fabric.row_edits
                    and action["c"] in fabric.row_edits[action["r"]]
                ),
                "row_diff": diff_h,
                "col_diff": diff_v,
            })

    @app.post("/api/cell/revert")
    def cell_revert():
        """撤掉单格改动：该格恢复基础纹样值，并回报行、列超限段变化。"""
        data = request.get_json(force=True, silent=True) or {}
        with lock:
            fabric = require_fabric()
            action, diff_h, diff_v = fabric.revert(
                int(data["r"]), int(data["c"])
            )
            return jsonify({
                "ok": True,
                "action": action,
                "value": fabric.value_at(action["r"], action["c"]),
                "edited": False,
                "row_diff": diff_h,
                "col_diff": diff_v,
            })

    return app
