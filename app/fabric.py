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

值变化边界索引
==============
一条线上“当前值发生变化的边界位置” b（即 value(b-1) != value(b)）只有
两种来源：

1. 基础周期边界。纹样在周期内的变更点外加周期衔接点，构成一组周期
   偏移；任意位置上的基础边界可用除法 + 二分 O(log m) 直接求出，不必
   展开整条线。
2. 改格诱发的边界。只有改格位置 q 及其右邻 q+1 这两处可能因覆盖值而
   新增/消失边界，故与改格相邻的“特殊边界”数量与改格数成正比。

每条有改格的线维护两个稀疏有序表：``special_true``（特殊且当前值确实
变化的边界）与 ``blocked``（特殊且原本是基础边界的边界）。求段端点时
取“最近的非特殊基础边界”与“最近的 special_true”两者的较近/较远者即可，
O(log k + log m)，**不会逐格走过已连成一段的大量改格**，也与 max_float
无关。单格改动只核对包含该格及其左右邻格的至多 3 个段。
"""

from bisect import bisect_left, bisect_right

MAX_SIDE = 100_000          # 布幅每边最多十万格
MAX_PATTERN_SIDE = 1_000    # 录入纹样本身的尺寸上限
MAX_VIEW = 30               # 网页窗口单边最多 30 格


class FabricError(ValueError):
    """参数或状态错误。"""


class _LineIndex:
    """一条有改格的线所需的稀疏索引。"""

    __slots__ = ("positions", "special_true", "blocked")

    def __init__(self):
        self.positions = []      # 该线全部改格位置，升序
        self.special_true = []   # 与改格相邻、且当前值确实变化的边界，升序
        self.blocked = []        # 与改格相邻、且原本是基础边界的边界，升序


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
        # 每条有改格的线的稀疏边界索引（按需创建）
        self._line_idx = {"h": {}, "v": {}}

        # 每行/列对应的“基础一维周期序列”及其周期内变更点，预处理供二分。
        self._row_change = []
        self._row_const = []
        self._row_period = []
        self._row_offsets = []
        for r in range(self.ph):
            vals = [pattern[r][c] for c in range(self.pw)]
            const, changes = self._build_changes(vals)
            self._row_const.append(const)
            self._row_change.append(changes)
            self._row_period.append(vals)
            self._row_offsets.append(self._build_offsets(vals, changes))
        self._col_change = []
        self._col_const = []
        self._col_period = []
        self._col_offsets = []
        for c in range(self.pw):
            vals = [pattern[r][c] for r in range(self.ph)]
            const, changes = self._build_changes(vals)
            self._col_const.append(const)
            self._col_change.append(changes)
            self._col_period.append(vals)
            self._col_offsets.append(self._build_offsets(vals, changes))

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

    @staticmethod
    def _build_offsets(period_vals, changes):
        """周期内基础边界偏移（含周期衔接偏移 0，若衔接处值不同）。

        绝对边界位置 = j*m + offset（offset=0 时 j>=1，位置 0 不是边界）。
        """
        offsets = list(changes)
        if period_vals[-1] != period_vals[0]:
            offsets.insert(0, 0)
        return offsets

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
    # 一维线的取值与元数据
    # ------------------------------------------------------------------ #
    def _base_meta(self, kind, line):
        if kind == "h":  # 第 line 行：沿列方向，周期为 pw
            i = line % self.ph
            return self.pw, self._row_const[i], self._row_change[i], self._row_period[i]
        # 第 line 列：沿行方向，周期为 ph
        j = line % self.pw
        return self.ph, self._col_const[j], self._col_change[j], self._col_period[j]

    def _base_offsets(self, kind, line):
        if kind == "h":
            return self.pw, self._row_offsets[line % self.ph]
        return self.ph, self._col_offsets[line % self.pw]

    def _base_value_1d(self, kind, line, p):
        if kind == "h":
            return self.base_value(line, p)
        return self.base_value(p, line)

    def _value_1d(self, kind, line, p):
        edits = self._edit_map_1d(kind, line)
        if p in edits:
            return edits[p]
        return self._base_value_1d(kind, line, p)

    def _edit_map_1d(self, kind, line):
        return (self.row_edits if kind == "h" else self.col_edits).get(line, {})

    def _length_1d(self, kind, line):
        return self.width if kind == "h" else self.height

    def _get_idx(self, kind, line, create=False):
        store = self._line_idx[kind]
        idx = store.get(line)
        if idx is None and create:
            idx = _LineIndex()
            store[line] = idx
        return idx

    # ------------------------------------------------------------------ #
    # 基础周期边界算术（不枚举整线）
    # ------------------------------------------------------------------ #
    @staticmethod
    def _prev_base_boundary(m, offsets, p):
        """最大的基础边界 b，满足 1 <= b <= p；没有则返回 None。"""
        if not offsets:
            return None
        j, k = divmod(p, m)
        i = bisect_right(offsets, k) - 1
        if i >= 0:
            b = j * m + offsets[i]
            if b >= 1:
                return b
        if j == 0:
            return None
        return (j - 1) * m + offsets[-1]

    @staticmethod
    def _next_base_boundary(m, offsets, p):
        """最小的基础边界 b，满足 p < b <= n-1；由调用方给出 n 截断。"""
        if not offsets:
            return None
        j, k = divmod(p, m)
        i = bisect_right(offsets, k)
        if i < len(offsets):
            return j * m + offsets[i]
        return (j + 1) * m + offsets[0]

    @staticmethod
    def _base_rank(offsets, m, b):
        """基础边界在 [1, b] 中的个数。"""
        if b < 1 or not offsets:
            return 0
        j, k = divmod(b, m)
        nonzero = len(offsets) - bisect_right(offsets, 0)
        if j == 0:
            return bisect_right(offsets, k) - bisect_right(offsets, 0)
        return nonzero + (j - 1) * len(offsets) + bisect_right(offsets, k)

    # ------------------------------------------------------------------ #
    # 特殊边界（与改格相邻的边界）的维护与查询
    # ------------------------------------------------------------------ #
    def _is_special(self, kind, line, b):
        edits = self._edit_map_1d(kind, line)
        return (b - 1) in edits or b in edits

    def _refresh_boundary(self, kind, line, b):
        """改格变化后，重算边界 b 是否特殊、是否真变化、是否原基础边界。"""
        n = self._length_1d(kind, line)
        if not 1 <= b < n:
            return
        idx = self._get_idx(kind, line)
        special = self._is_special(kind, line, b)
        if idx is None:
            if not special:
                return
            idx = self._get_idx(kind, line, create=True)
        true = self._value_1d(kind, line, b - 1) != self._value_1d(kind, line, b)
        base = (self._base_value_1d(kind, line, b - 1)
                != self._base_value_1d(kind, line, b))
        self._set_member(idx.special_true, b, special and true)
        self._set_member(idx.blocked, b, special and base)

    @staticmethod
    def _set_member(lst, value, present):
        i = bisect_left(lst, value)
        has = i < len(lst) and lst[i] == value
        if present and not has:
            lst.insert(i, value)
        elif not present and has:
            lst.pop(i)

    def _refresh_after_edit(self, kind, line, p):
        # 改格只可能改变 b=p 与 b=p+1 两处边界的真伪/特殊性。
        self._refresh_boundary(kind, line, p)
        self._refresh_boundary(kind, line, p + 1)

    def _prev_unblocked_base(self, kind, line, p):
        """最大的基础边界 b <= p，且 b 不与任何改格相邻；没有则 None。

        ``blocked`` 只存“既是基础边界、又与改格相邻”的位置。若它与基础
        边界序号连续，说明这一整段基础边界都被改格封住：用二分找最长的
        连续 run 起点，一次跳过整段密集改格（O(log k)），而不是逐个回退。
        """
        m, offsets = self._base_offsets(kind, line)
        b0 = self._prev_base_boundary(m, offsets, p)
        if b0 is None:
            return None
        idx = self._get_idx(kind, line)
        if idx is None or not self._is_special(kind, line, b0):
            return b0
        blocked = idx.blocked
        if not blocked:
            return b0
        hi = bisect_right(blocked, b0) - 1
        if hi < 0 or blocked[hi] != b0:
            return b0
        rank_b0 = self._base_rank(offsets, m, b0)
        # 以 b0 为固定终点，找最左的 lo 使 blocked[lo..hi] 在基础边界上连续。
        lo = 0
        end = hi
        while lo < hi:
            mid = (lo + hi) // 2
            span = rank_b0 - self._base_rank(offsets, m, blocked[mid])
            if span == end - mid:          # blocked[mid..end] 基础边界连续
                hi = mid
            else:
                lo = mid + 1
        return self._prev_base_boundary(m, offsets, blocked[lo] - 1)

    def _next_unblocked_base(self, kind, line, p):
        """最小的基础边界 b > p，且 b 不与任何改格相邻；没有则 None。"""
        n = self._length_1d(kind, line)
        m, offsets = self._base_offsets(kind, line)
        b0 = self._next_base_boundary(m, offsets, p)
        if b0 is None or b0 > n - 1:
            return None
        idx = self._get_idx(kind, line)
        if idx is None or not self._is_special(kind, line, b0):
            return b0
        blocked = idx.blocked
        if not blocked:
            return b0
        lo = bisect_left(blocked, b0)
        if lo >= len(blocked) or blocked[lo] != b0:
            return b0
        hi = bisect_right(blocked, n - 1) - 1
        rank_b0 = self._base_rank(offsets, m, b0)
        start = lo
        end_rank = rank_b0
        while lo < hi:
            mid = (lo + hi + 1) // 2
            span = self._base_rank(offsets, m, blocked[mid]) - end_rank
            if span == mid - start:       # blocked[start..mid] 基础边界连续
                lo = mid
            else:
                hi = mid - 1
        b = self._next_base_boundary(m, offsets, blocked[lo])
        return b if b is not None and b <= n - 1 else None

    def _true_left(self, kind, line, p):
        """p 左侧（含 p）最近的值变化边界；没有则 0（布边即段起点）。"""
        best = 0
        b = self._prev_unblocked_base(kind, line, p)
        if b is not None and b > best:
            best = b
        idx = self._get_idx(kind, line)
        if idx is not None and idx.special_true:
            i = bisect_right(idx.special_true, p) - 1
            if i >= 0 and idx.special_true[i] > best:
                best = idx.special_true[i]
        return best

    def _true_right(self, kind, line, p):
        """p 右侧（不含 p）最近的值变化边界；没有则线长（布边即段终点）。"""
        n = self._length_1d(kind, line)
        best = n
        b = self._next_unblocked_base(kind, line, p)
        if b is not None and b < best:
            best = b
        idx = self._get_idx(kind, line)
        if idx is not None and idx.special_true:
            i = bisect_right(idx.special_true, p)
            if i < len(idx.special_true) and idx.special_true[i] < best:
                best = idx.special_true[i]
        return best

    # ------------------------------------------------------------------ #
    # 段查询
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

    @staticmethod
    def _next_boundary(m, changes, p, period):
        """包含 p 的同值段向右的第一个变更点绝对位置 b（值在 b-1→b 改变）。"""
        head = p % m
        idx = bisect_right(changes, head)
        if idx < len(changes):
            return p - head + changes[idx]
        if period[m - 1] != period[0]:
            return p - head + m
        return p - head + m + changes[0] if changes else None

    @staticmethod
    def _prev_boundary(m, changes, p, period):
        """包含 p 的同值段向左的第一个变更点绝对位置 b（值在 b-1→b 改变）。"""
        head = p % m
        idx = bisect_right(changes, head) - 1
        if idx >= 0:
            return p - head + changes[idx]
        if period[m - 1] != period[0]:
            return p - head
        return p - head - m + changes[-1] if changes else None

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
        idx = self._get_idx(kind, line)
        positions = idx.positions if idx is not None else []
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

        只枚举窗口局部区间上的段（单边 ≤ 30 格），再用 :meth:`run_at`
        扩展为整段；扩展时走边界索引，直接跳过已连成一段的大量改格，
        绝不枚举整线，复杂度与布幅长度、max_float 均无关。
        """
        n = self._length_1d(kind, line)
        lo = max(0, lo)
        hi = min(n, hi)
        if lo >= hi:
            return
        seen = set()
        for s, e, v in self.iter_runs(kind, line, lo, hi):
            full = self.run_at(kind, line, s)
            if full[1] - full[0] > self.max_float and full not in seen:
                seen.add(full)
                yield full

    def run_at(self, kind, line, p):
        """返回包含位置 p 的整段 (start, end, value)，按布边截断。

        直接取左右最近的值变化边界，O(log k + log m)；不逐个走过已有的
        改格，也不受窗口大小或 max_float 影响。
        """
        n = self._length_1d(kind, line)
        if not 0 <= p < n:
            raise FabricError("位置超出范围")
        left = self._true_left(kind, line, p)
        right = self._true_right(kind, line, p)
        return left, right, self._value_1d(kind, line, p)

    # ------------------------------------------------------------------ #
    # 改动操作：翻转 / 撤销单格
    # ------------------------------------------------------------------ #
    def _set_edit(self, r, c, value):
        """把 (r, c) 设为覆盖值；value=None 表示撤销覆盖。"""
        row = self.row_edits.get(r)
        existed = row is not None and c in row
        if value is None:
            if not existed:
                return
            self._remove_edit(r, c)
        else:
            self.row_edits.setdefault(r, {})[c] = value
            self.col_edits.setdefault(c, {})[r] = value

        if value is None:
            idx_h = self._get_idx("h", r)
            idx_v = self._get_idx("v", c)
            if idx_h is not None:
                self._set_member(idx_h.positions, c, False)
            if idx_v is not None:
                self._set_member(idx_v.positions, r, False)
        elif not existed:
            self._set_member(self._get_idx("h", r, True).positions, c, True)
            self._set_member(self._get_idx("v", c, True).positions, r, True)

        self._refresh_after_edit("h", r, c)
        self._refresh_after_edit("v", c, r)
        self._drop_empty_idx("h", r)
        self._drop_empty_idx("v", c)

    def _remove_edit(self, r, c):
        del self.row_edits[r][c]
        if not self.row_edits[r]:
            del self.row_edits[r]
        del self.col_edits[c][r]
        if not self.col_edits[c]:
            del self.col_edits[c]

    def _drop_empty_idx(self, kind, line):
        idx = self._line_idx[kind].get(line)
        if idx is not None and not (idx.positions or idx.special_true or idx.blocked):
            del self._line_idx[kind][line]

    def _local_overlimit(self, kind, line, p):
        """当前状态下，单格 p 改动可能触及的超限段（至多 3 个整段）。

        改格只影响值边界 p 与 p+1，因此只有包含 p-1、p、p+1 的段会变。
        """
        n = self._length_1d(kind, line)
        out = set()
        for q in (p - 1, p, p + 1):
            if 0 <= q < n:
                seg = self.run_at(kind, line, q)
                if seg[1] - seg[0] > self.max_float:
                    out.add(seg)
        return out

    def flip(self, r, c):
        """翻转 (r, c)，返回 (操作描述, 行超限段 diff, 列超限段 diff)。

        若翻转后的值恰好等于基础纹样值，则该格不再算手动改动，自动撤掉
        覆盖（与 revert 等效），保证稀疏编辑表只存真正偏离基础的格。
        每次操作只核对该格左右邻接的至多 3 个段，分别给出行、列超限段
        的准确新增与消失。
        """
        self._check_cell(r, c)
        before_h = self._local_overlimit("h", r, c)
        before_v = self._local_overlimit("v", c, r)
        old = self.value_at(r, c)
        new = 1 - old
        edited = new != self.base_value(r, c)
        self._set_edit(r, c, new if edited else None)
        after_h = self._local_overlimit("h", r, c)
        after_v = self._local_overlimit("v", c, r)
        action = {"type": "flip", "r": r, "c": c,
                  "from": old, "to": new, "edited": edited}
        return (action,
                self._diff(before_h, after_h, "h", r),
                self._diff(before_v, after_v, "v", c))

    def revert(self, r, c):
        """撤掉 (r, c) 的单格改动，恢复基础纹样值，并回报行、列 diff。"""
        self._check_cell(r, c)
        row = self.row_edits.get(r)
        if row is None or c not in row:
            raise FabricError(f"({r}, {c}) 没有可撤销的单格改动")
        before_h = self._local_overlimit("h", r, c)
        before_v = self._local_overlimit("v", c, r)
        old_edited = row[c]
        self._set_edit(r, c, None)
        restored = self.base_value(r, c)
        after_h = self._local_overlimit("h", r, c)
        after_v = self._local_overlimit("v", c, r)
        action = {"type": "revert", "r": r, "c": c,
                  "from": old_edited, "to": restored, "edited": False}
        return (action,
                self._diff(before_h, after_h, "h", r),
                self._diff(before_v, after_v, "v", c))

    def _diff(self, before, after, kind, line):
        """以整段坐标+取值为身份，比较一行/列上超限段的新增与消失。"""
        return {
            "kind": kind,
            "line": line,
            "added": [
                {"start": s, "end": e, "value": v, "length": e - s}
                for s, e, v in sorted(after - before)
            ],
            "removed": [
                {"start": s, "end": e, "value": v, "length": e - s}
                for s, e, v in sorted(before - after)
            ],
        }
