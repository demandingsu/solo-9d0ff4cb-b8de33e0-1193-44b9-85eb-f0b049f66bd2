"""布面数据模型：按需生成格子 + 稀疏改格 + 浮线（连续同值段）计算。

坐标约定
========
* 整块布面大小为 ``height`` 行 × ``width`` 列，行号 r、列号 c 均从 0 开始。
* 基础纹样 ``pattern`` 是 ph × pw 的 0/1 矩阵，按 ``rep_h × rep_w`` 平铺：
  基础格值 = pattern[r % ph][c % pw]。
* 单格翻转以稀疏字典保存：
    row_edits[r] = {c: 值}   覆盖该行第 c 列
    col_edits[c] = {r: 值}   覆盖第 c 列第 r 行（与 row_edits 内容一致，索引方向不同）
  布面永不整体物化：任何位置的当前值都由“基础纹样 + 稀疏覆盖”即时计算。

浮线段
======
逐行/逐列把连续同值格算作一段，并按实际布边 [0, n) 截断。
段用三元组 ``(start, end, value)`` 表示，end 为开区间末端，长度 = end - start。
长度 > 长度上限 max_float 的段称为“超限段”。

性能
====
周期一维序列的同值段边界用“周期内变更点二分 + 跨周期 ±m 回绕”求解，
单次边界查询 O(log m)；窗口查询只扫描窗口内（≤ 30 格）涉及的编辑点与
基础区间，再把命中段扩展到布边截断后的整段，复杂度与布幅长度无关，
故 100000 × 100000（10^10 格）的布面也不全量物化、不整线枚举。
"""

from bisect import bisect_left, bisect_right

MAX_SIDE = 100_000          # 布幅每边最多十万格
MAX_PATTERN_SIDE = 1_000    # 录入纹样本身的尺寸上限
MAX_VIEW = 30               # 网页窗口单边最多 30 格


class FabricError(ValueError):
    """参数或状态错误。"""


class Fabric:
    def __init__(self, pattern, rep_h, rep_w, max_float):
        pattern = self._validate_pattern(pattern)
        rep_h = self._positive_int(rep_h, "rep_h")
        rep_w = self._positive_int(rep_w, "rep_w")
        max_float = self._positive_int(max_float, "max_float")
        self.pattern = pattern
        self.ph = len(pattern)
        self.pw = len(pattern[0])
        self.rep_h = rep_h
        self.rep_w = rep_w
        self.height = self.ph * rep_h
        self.width = self.pw * rep_w
        if self.height > MAX_SIDE or self.width > MAX_SIDE:
            raise FabricError(
                f"布幅每边最多 {MAX_SIDE} 格，当前为 {self.height}×{self.width}"
            )
        self.max_float = max_float

        # 稀疏改动：row_edits[r][c] = 该格当前值（已覆盖基础纹样）
        self.row_edits = {}
        self.col_edits = {}

        # 每行/列对应的“基础一维周期序列”及其周期内变更点，预处理供二分。
        self._row_change = []
        self._row_const = []
        self._row_period = []
        for r in range(self.ph):
            vals = [pattern[r][c] for c in range(self.pw)]
            const, changes = self._build_changes(vals)
            self._row_const.append(const)
            self._row_change.append(changes)
            self._row_period.append(vals)
        self._col_change = []
        self._col_const = []
        self._col_period = []
        for c in range(self.pw):
            vals = [pattern[r][c] for r in range(self.ph)]
            const, changes = self._build_changes(vals)
            self._col_const.append(const)
            self._col_change.append(changes)
            self._col_period.append(vals)

    # ------------------------------------------------------------------ #
    # 校验与基础工具
    # ------------------------------------------------------------------ #
    @staticmethod
    def _validate_pattern(pattern):
        if not isinstance(pattern, list) or not pattern:
            raise FabricError("纹样必须是非空二维数组")
        clean = []
        width = None
        for row in pattern:
            if not isinstance(row, list) or not row:
                raise FabricError("纹样每一行都必须是非空数组")
            if width is None:
                width = len(row)
            elif len(row) != width:
                raise FabricError("纹样各行长度必须一致")
            for v in row:
                if v not in (0, 1, True, False):
                    raise FabricError("纹样格值只能是 0 或 1")
                clean.append(1 if v else 0)
        ph = len(pattern)
        pw = width
        if ph > MAX_PATTERN_SIDE or pw > MAX_PATTERN_SIDE:
            raise FabricError(f"纹样单边最多 {MAX_PATTERN_SIDE} 格")
        return [clean[r * pw:(r + 1) * pw] for r in range(ph)]

    @staticmethod
    def _positive_int(v, name):
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise FabricError(f"{name} 必须是正整数")
        return v

    @staticmethod
    def _build_changes(period_vals):
        """返回 (是否恒定, 周期内变更点列表)。

        变更点 b ∈ [1, m) 表示跨过下标 b（从 b-1 到 b）时值发生变化。
        周期衔接处（vals[m-1] → vals[0]）的变化不放入列表，由边界原语
        在跨周期时按 ±m 显式回绕，从而天然按布边截断。
        """
        m = len(period_vals)
        changes = [b for b in range(1, m) if period_vals[b] != period_vals[b - 1]]
        return (not changes), changes

    def _check_cell(self, r, c):
        if not (0 <= r < self.height and 0 <= c < self.width):
            raise FabricError(f"坐标 ({r}, {c}) 超出布面范围")

    def base_value(self, r, c):
        """基础纹样在 (r, c) 处的值（不含单格改动）。"""
        return self.pattern[r % self.ph][c % self.pw]

    def value_at(self, r, c):
        """当前显示值 = 基础值，除非该格被单格改动覆盖。"""
        row = self.row_edits.get(r)
        if row is not None and c in row:
            return row[c]
        return self.base_value(r, c)

    def snapshot(self):
        return {
            "ph": self.ph,
            "pw": self.pw,
            "rep_h": self.rep_h,
            "rep_w": self.rep_w,
            "height": self.height,
            "width": self.width,
            "max_float": self.max_float,
            "edits": [
                {"r": r, "c": c, "value": v}
                for r, cols in sorted(self.row_edits.items())
                for c, v in sorted(cols.items())
            ],
        }

    # ------------------------------------------------------------------ #
    # 周期一维序列的边界原语（按需生成、绝不铺开整线）
    # ------------------------------------------------------------------ #
    @staticmethod
    def _next_boundary(m, changes, p, period):
        """包含 p 的同值段向右的第一个变更点绝对位置 b（值在 b-1→b 改变）。

        在本周期内取严格大于 head 的变更点（head 自身若为变更点，变化在
        其左缘，段从 head 才开始，不能算作本段右界）；没有则看周期衔接处：
        period[m-1] != period[0] 时衔接点就是边界（绝对 p-head+m），
        否则边界在下一周期的第一个变更点。恒定序列返回 None。
        返回值可能 >= 布面长度，由调用方按布边截断。
        """
        head = p % m
        idx = bisect_right(changes, head)
        if idx < len(changes):
            return p - head + changes[idx]
        if period[m - 1] != period[0]:
            return p - head + m
        return p - head + m + changes[0] if changes else None

    @staticmethod
    def _prev_boundary(m, changes, p, period):
        """包含 p 的同值段向左的第一个变更点绝对位置 b（值在 b-1→b 改变）。

        在本周期内取严格小于等于 head 的最后一个变更点（head 自身为变更
        点时该点就是本段左界）；没有则看周期衔接处：衔接两端值不同则
        边界在本周期起点（绝对 p-head），否则回上一周期取其最后一个
        变更点。返回值可能 <= 0（落在布面起点之前），由调用方按布边截断。
        恒定序列返回 None。
        """
        head = p % m
        idx = bisect_right(changes, head) - 1
        if idx >= 0:
            return p - head + changes[idx]
        if period[m - 1] != period[0]:
            return p - head
        return p - head - m + changes[-1] if changes else None

    def _base_meta(self, kind, line):
        if kind == "h":  # 第 line 行：沿列方向，周期为 pw
            i = line % self.ph
            return self.pw, self._row_const[i], self._row_change[i], self._row_period[i]
        # 第 line 列：沿行方向，周期为 ph
        j = line % self.pw
        return self.ph, self._col_const[j], self._col_change[j], self._col_period[j]

    def _base_value_1d(self, kind, line, p):
        if kind == "h":
            return self.base_value(line, p)
        return self.base_value(p, line)

    def _edit_map_1d(self, kind, line):
        return (self.row_edits if kind == "h" else self.col_edits).get(line, {})

    def _length_1d(self, kind, line):
        return self.width if kind == "h" else self.height

    # ------------------------------------------------------------------ #
    # 段枚举：按编辑点把一行/列切成“编辑单点 + 纯基础区间”，再逐块枚举
    # ------------------------------------------------------------------ #
    def _base_runs_in(self, kind, line, lo, hi):
        """枚举纯基础一维周期序列在 [lo, hi) 内的同值段。"""
        if lo >= hi:
            return
        m, const, changes, period = self._base_meta(kind, line)
        if const:
            yield lo, hi, self._base_value_1d(kind, line, lo)
            return
        start = lo
        while start < hi:
            q = self._next_boundary(m, changes, start, period)
            end = hi if q is None else min(hi, q)
            yield start, end, self._base_value_1d(kind, line, start)
            start = end

    def iter_runs(self, kind, line, lo=None, hi=None):
        """枚举一行/列上与 [lo, hi) 相交的同值段，按布边截断。

        默认 lo=0、hi=线长，即枚举整线。局部查询只扫描覆盖 [lo, hi)
        所需的编辑点与基础区间，段在窗口边缘被切到窗口边界
        （调用方需要整段坐标时用 :meth:`run_at` 扩展）。
        """
        n = self._length_1d(kind, line)
        lo = 0 if lo is None else max(0, lo)
        hi = n if hi is None else min(n, hi)
        if lo >= hi:
            return
        edits = self._edit_map_1d(kind, line)
        positions = sorted(edits)
        # 只取落在窗口 [lo, hi) 内的编辑点；窗外编辑点仅通过块边界间接生效。
        scan = positions[bisect_left(positions, lo):bisect_right(positions, hi - 1)]
        cur_start = cur_end = cur_val = None

        def emit(s, e, v):
            nonlocal cur_start, cur_end, cur_val
            if s >= e:
                return
            if cur_start is not None and v == cur_val and s == cur_end:
                cur_end = e  # 相邻块同值，自动并段
            else:
                if cur_start is not None:
                    yield cur_start, cur_end, cur_val
                cur_start, cur_end, cur_val = s, e, v

        prev = lo
        for p in scan:
            for s, e, v in self._base_runs_in(kind, line, prev, p):
                yield from emit(s, e, v)
            yield from emit(p, p + 1, edits[p])
            prev = p + 1
        for s, e, v in self._base_runs_in(kind, line, prev, hi):
            yield from emit(s, e, v)
        if cur_start is not None:
            yield cur_start, cur_end, cur_val

    def overlimit_runs(self, kind, line):
        """整行/整列上所有超限段（长度 > max_float）。"""
        for s, e, v in self.iter_runs(kind, line):
            if e - s > self.max_float:
                yield s, e, v

    def overlimit_intersecting(self, kind, line, lo, hi):
        """与窗口 [lo, hi) 相交的超限段，返回布边截断后的整段坐标。

        只枚举窗口局部区间上的段（单边 ≤ 30 格），再把命中的段用
        :meth:`run_at` 扩展为整段；绝不枚举整条线，复杂度与布幅长度无关。
        """
        n = self._length_1d(kind, line)
        lo = max(0, lo)
        hi = min(n, hi)
        if lo >= hi:
            return
        seen = set()
        for s, e, v in self.iter_runs(kind, line, lo, hi):
            # 局部段可能只是整段的一角，长度也被窗口截断，因此一律先取
            # 布边截断后的整段，再判断是否超限、按整段身份去重。
            full = self.run_at(kind, line, s)
            if full[1] - full[0] > self.max_float and full not in seen:
                seen.add(full)
                yield full

    def run_at(self, kind, line, p):
        """返回包含位置 p 的整段 (start, end, value)，按布边截断。

        先用单点窗口 [p, p+1) 拿到段值 v，再用一个光标沿两侧推进：
        光标落在编辑点上就看相邻编辑点，落在纯基础区间就用周期变更点
        二分求段边界，边界被相邻编辑点截断时再判断是否穿过该编辑点。
        复杂度只与该行/列编辑点数的对数及周期变更点数相关，与布幅长度无关。
        """
        n = self._length_1d(kind, line)
        if not 0 <= p < n:
            raise FabricError("位置超出范围")
        _, _, v = list(self.iter_runs(kind, line, p, p + 1))[0]
        m, const, changes, period = self._base_meta(kind, line)
        edits = self._edit_map_1d(kind, line)
        pos = sorted(edits)

        # ---- 向左推进：光标 x 是当前已并入部分的最左格 ----
        x = p
        while x > 0:
            q = x - 1  # 紧邻光标的下一格
            if q in edits:
                if edits[q] != v:
                    break
                x = q  # 同值编辑点，并入
                continue
            # q 在纯基础区间：先确认紧邻格本身与 v 同值，否则段即终止
            if self._base_value_1d(kind, line, q) != v:
                break
            # 该区间右界是 x（若 x 是编辑点）或更右的编辑点左侧
            # 用周期边界求包含 q 的基础段左缘，再按最近编辑点截断
            if const:
                anchor = 0
                edit_idx = bisect_left(pos, q) - 1
                if edit_idx >= 0:
                    anchor = pos[edit_idx] + 1
                block_lo = anchor
            else:
                b = self._prev_boundary(m, changes, q, period)
                # b 是左变更点：b > 0 时段从 b 开始；b <= 0（落在布边
                # 之前/之上）时段从布边 0 开始。再按最近编辑点截断。
                block_lo = 0 if b is None or b <= 0 else b
                edit_idx = bisect_left(pos, q) - 1
                if edit_idx >= 0:
                    block_lo = max(block_lo, pos[edit_idx] + 1)
            # block_lo..q 整块基础值都等于 v（q 已与 v 同值才会走到这里）
            x = block_lo
            if block_lo > 0 and block_lo - 1 in edits:
                qe = block_lo - 1
                if edits[qe] != v:
                    break
                x = qe  # 穿过同值编辑点，继续向左
                continue
            break  # 到布边或被异值编辑点挡住

        left = x

        # ---- 向右推进：光标 x 是当前已并入部分的最右格 ----
        x = p
        while x < n - 1:
            q = x + 1
            if q in edits:
                if edits[q] != v:
                    break
                x = q
                continue
            # q 在纯基础区间：先确认紧邻格与 v 同值，否则段即终止
            if self._base_value_1d(kind, line, q) != v:
                break
            if const:
                edit_idx = bisect_right(pos, q)
                anchor = n - 1 if edit_idx >= len(pos) else pos[edit_idx] - 1
                block_hi = anchor
            else:
                b = self._next_boundary(m, changes, q, period)
                block_hi = n - 1 if b is None else min(n - 1, b - 1)
                edit_idx = bisect_right(pos, q)
                if edit_idx < len(pos):
                    block_hi = min(block_hi, pos[edit_idx] - 1)
            x = block_hi
            if block_hi < n - 1 and block_hi + 1 in edits:
                qe = block_hi + 1
                if edits[qe] != v:
                    break
                x = qe
                continue
            break

        return left, x + 1, v

    # ------------------------------------------------------------------ #
    # 改动操作：翻转 / 撤销单格
    # ------------------------------------------------------------------ #
    def _remove_edit(self, r, c):
        del self.row_edits[r][c]
        if not self.row_edits[r]:
            del self.row_edits[r]
        del self.col_edits[c][r]
        if not self.col_edits[c]:
            del self.col_edits[c]

    def flip(self, r, c):
        """翻转 (r, c)，返回 (操作描述, 行超限段 diff, 列超限段 diff)。

        若翻转后的值恰好等于基础纹样值，则该格不再算手动改动，自动撤掉
        覆盖（与 revert 等效），保证稀疏编辑表只存真正偏离基础的格。
        每次操作都对所在行、所在列分别计算超限段的新增与消失。
        """
        self._check_cell(r, c)
        # 单格改动只可能改变包含该格的段及其紧邻段：记录改动前受影响集合
        before_h = self._affected_overlimit("h", r, c)
        before_v = self._affected_overlimit("v", c, r)
        old = self.value_at(r, c)
        new = 1 - old
        if new == self.base_value(r, c):
            if r in self.row_edits and c in self.row_edits[r]:
                self._remove_edit(r, c)
            edited = False
        else:
            self.row_edits.setdefault(r, {})[c] = new
            self.col_edits.setdefault(c, {})[r] = new
            edited = True
        # 改动后受影响集合：新的包含段 + 它两侧的相邻段（合并消失的旧段
        # 只可能出现在改动前集合里，故两个集合取并集再做集合差即可）
        after_h = self._affected_overlimit("h", r, c)
        after_v = self._affected_overlimit("v", c, r)
        action = {"type": "flip", "r": r, "c": c,
                  "from": old, "to": new, "edited": edited}
        return (action,
                self._diff(before_h, after_h, "h", r),
                self._diff(before_v, after_v, "v", c))

    def revert(self, r, c):
        """撤掉 (r, c) 的单格改动，恢复基础纹样值，并回报行、列 diff。"""
        self._check_cell(r, c)
        if r not in self.row_edits or c not in self.row_edits[r]:
            raise FabricError(f"({r}, {c}) 没有可撤销的单格改动")
        before_h = self._affected_overlimit("h", r, c)
        before_v = self._affected_overlimit("v", c, r)
        old_edited = self.row_edits[r][c]
        self._remove_edit(r, c)
        restored = self.base_value(r, c)
        after_h = self._affected_overlimit("h", r, c)
        after_v = self._affected_overlimit("v", c, r)
        action = {"type": "revert", "r": r, "c": c,
                  "from": old_edited, "to": restored, "edited": False}
        return (action,
                self._diff(before_h, after_h, "h", r),
                self._diff(before_v, after_v, "v", c))

    def _affected_overlimit(self, kind, line, p):
        """当前状态下，单格 p 的一次改动可能触及的全部超限段。

        翻转一个格最多改变该格两侧各一段同值连续区的连接关系：取以 p 为
        中心、两侧各 (max_float+2) 格的局部窗口，枚举窗口内所有段并取整段，
        任何会被本次操作新增/消失的超限段必然与该窗口相交。窗口大小只与
        浮线上限有关（与布幅长度无关），再过滤超限者去重返回。
        """
        n = self._length_1d(kind, line)
        span = self.max_float + 2
        lo = max(0, p - span)
        hi = min(n, p + span + 1)
        out = set()
        for s, e, v in self.iter_runs(kind, line, lo, hi):
            full = self.run_at(kind, line, s)
            if full[1] - full[0] > self.max_float:
                out.add(full)
        return list(out)

    @staticmethod
    def _diff(before, after, kind, line):
        """以整段坐标+取值为身份，比较一行/列上超限段的新增与消失。"""
        b = {(s, e, v) for s, e, v in before}
        a = {(s, e, v) for s, e, v in after}
        return {
            "kind": kind,
            "line": line,
            "added": [
                {"start": s, "end": e, "value": v, "length": e - s}
                for s, e, v in sorted(a - b)
            ],
            "removed": [
                {"start": s, "end": e, "value": v, "length": e - s}
                for s, e, v in sorted(b - a)
            ],
        }
