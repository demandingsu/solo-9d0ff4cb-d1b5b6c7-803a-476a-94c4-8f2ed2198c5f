"""空称方程组求解器。

业务背景：
- 每条“空称记录”是一组成套筐托件号的空称总克数，对应一个线性方程：
      w(i1) + w(i2) + ... + w(ik) = total_grams
  其中 w(item) 是单件筐/托的真实空重（允许永远未知）。
- 出签时给定一个“所用筐托”组合（目标向量 c，每个件号系数为 1），
  只有当该组合的总重能被现有方程组唯一确定时才允许出签。

全部使用 fractions.Fraction 精确运算，避免浮点误差；克数输入经
``Fraction(str(value))`` 解析，十进制克数（如 1200.5）也能精确处理。

唯一性判据：目标向量 c 属于系数矩阵 A 的行空间，等价于转置方程组
A^T · λ = c 有解。此时目标组合空重 T = λ · b，且在原方程组一致的
前提下与 λ 的选取无关（即使 λ 不唯一，T 也唯一）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Equation:
    """一条空称记录对应的方程。"""

    record_id: int | None
    ref: str | None
    items: tuple[str, ...]
    total: Fraction


@dataclass(frozen=True)
class CertTerm:
    """推导证书中的一项：目标组合 = Σ coefficient × 某条空称记录。"""

    record_id: int | None
    ref: str | None
    coefficient: Fraction
    total: Fraction
    items: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "ref": self.ref,
            "coefficient": _num(self.coefficient),
            "coefficient_exact": str(self.coefficient),
            "total_grams": _num(self.total),
            "total_grams_exact": str(self.total),
            "items": list(self.items),
        }


@dataclass
class TargetAnalysis:
    """对一个出签组合的求解结果。"""

    unique: bool
    system_consistent: bool
    tare: Fraction | None = None
    certificate: list[CertTerm] = field(default_factory=list)
    reason: str | None = None  # not_unique | system_inconsistent


def _num(value: Fraction) -> int | float:
    """把精确分数转成 JSON 友好的数值：整数克返回 int，否则最多 6 位小数。"""
    if value.denominator == 1:
        return value.numerator
    return round(float(value), 6)


def grams_number(value: Fraction) -> int | float:
    return _num(value)


def fraction_from_grams(value: int | float | str | Fraction) -> Fraction:
    """把 API 入参的克数（数字或十进制字符串）精确转为 Fraction。"""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, str):
        return Fraction(value.strip())
    # float 的最短 repr 即用户输入的十进制形式（如 1200.5 -> '1200.5'）
    return Fraction(str(value))


def rref(matrix: Sequence[Sequence[Fraction]]) -> tuple[list[list[Fraction]], list[int]]:
    """对 Fraction 矩阵做高斯-若尔当消元，返回 (RREF, 主元列下标)。"""
    a = [[Fraction(x) for x in row] for row in matrix]
    m = len(a)
    n = len(a[0]) if m else 0
    pivot_cols: list[int] = []
    row = 0
    for col in range(n):
        pivot = next((i for i in range(row, m) if a[i][col] != 0), None)
        if pivot is None:
            continue
        a[row], a[pivot] = a[pivot], a[row]
        pivot_value = a[row][col]
        a[row] = [x / pivot_value for x in a[row]]
        for i in range(m):
            if i == row:
                continue
            factor = a[i][col]
            if factor != 0:
                a[i] = [x - factor * y for x, y in zip(a[i], a[row])]
        pivot_cols.append(col)
        row += 1
        if row == m:
            break
    return a, pivot_cols


def system_consistency(equations: Iterable[Equation]) -> tuple[bool, str | None]:
    """检查空称方程组 Ax=b 是否相容（有无 0=非零 的矛盾行）。"""
    eqs = list(equations)
    items = sorted({item for eq in eqs for item in eq.items})
    index = {item: i for i, item in enumerate(items)}
    n = len(items)
    matrix: list[list[Fraction]] = []
    for eq in eqs:
        row = [Fraction(0)] * (n + 1)
        for item in eq.items:
            row[index[item]] += 1
        row[n] = eq.total
        matrix.append(row)
    if not matrix:
        return True, None
    reduced, _ = rref(matrix)
    for row in reduced:
        if all(row[c] == 0 for c in range(n)) and row[n] != 0:
            return False, "空称记录之间存在线性矛盾：同一套筐托重量被约束成两个不相容的总克数"
    return True, None


def find_duplicate_set_conflict(equations: Iterable[Equation]) -> str | None:
    """找出最常见、最易读的矛盾：件号集合完全相同但总克数不同。"""
    groups: dict[frozenset[str], list[Equation]] = {}
    for eq in equations:
        groups.setdefault(frozenset(eq.items), []).append(eq)
    for combo, eqs in groups.items():
        totals = {eq.total for eq in eqs}
        if len(totals) > 1:
            ordered = sorted(combo)

            def label_of(eq: Equation) -> str:
                where = f"记录 #{eq.record_id}" if eq.record_id is not None else "本次新录/更正"
                if eq.ref:
                    where += f"（{eq.ref}）"
                return f"{where}={_num(eq.total)}g"

            parts = "、".join(label_of(eq) for eq in eqs)
            return (
                f"筐托组合 [{', '.join(ordered)}] 已有不同的空称总重：{parts}，"
                "新记录/更正与之矛盾"
            )
    return None


def analyze_target(equations: Iterable[Equation], target_items: Sequence[str]) -> TargetAnalysis:
    """计算目标组合的空重是否唯一，并给出按原记录表达的推导证书。"""
    eqs = list(equations)
    target = tuple(dict.fromkeys(target_items))  # 去重保序（路由层已保证唯一）

    consistent, conflict = system_consistency(eqs)
    if not consistent:
        return TargetAnalysis(
            unique=False,
            system_consistent=False,
            reason="system_inconsistent",
            certificate=[],
        )

    # 全集 = 所有记录件号 ∪ 目标件号
    universe = sorted({item for eq in eqs for item in eq.items} | set(target))
    idx = {item: i for i, item in enumerate(universe)}
    n = len(universe)
    m = len(eqs)

    # A 为 m×n 系数矩阵；这里构造转置方程组 A^T λ = c：
    # 矩阵共 n 行（每个件号一行），前 m 列是 λ（每条记录一个系数），
    # 最后一列是目标向量 c（目标组合中件号系数为 1）。
    transposed: list[list[Fraction]] = []
    for j, item in enumerate(universe):
        row = [Fraction(0)] * (m + 1)
        for i, eq in enumerate(eqs):
            if item in eq.items:
                row[i] = Fraction(1)
        row[m] = Fraction(1) if item in target else Fraction(0)
        transposed.append(row)

    if m == 0:
        # 没有任何空称记录，目标组合显然无法算出
        return TargetAnalysis(
            unique=False, system_consistent=True, reason="not_unique"
        )

    reduced, pivot_cols = rref(transposed)

    # 相容性：系数列（前 m 列）全为 0 而 RHS 非 0 => c 不在行空间 => 不唯一
    for row in reduced:
        if all(row[c] == 0 for c in range(m)) and row[m] != 0:
            return TargetAnalysis(
                unique=False, system_consistent=True, reason="not_unique"
            )

    # 取一个特解：主元列 λ_pivot = 该行 RHS，自由变量取 0
    lam = [Fraction(0)] * m
    pivot_row_of_col: dict[int, int] = {}
    for r_i, row in enumerate(reduced):
        for pc in pivot_cols:
            if pc < m and row[pc] == 1 and pc not in pivot_row_of_col:
                pivot_row_of_col[pc] = r_i
    for pc, r_i in pivot_row_of_col.items():
        lam[pc] = reduced[r_i][m]

    tare = sum((lam[i] * eqs[i].total for i in range(m)), Fraction(0))

    certificate: list[CertTerm] = []
    for i, coef in enumerate(lam):
        if coef != 0:
            certificate.append(
                CertTerm(
                    record_id=eqs[i].record_id,
                    ref=eqs[i].ref,
                    coefficient=coef,
                    total=eqs[i].total,
                    items=eqs[i].items,
                )
            )

    return TargetAnalysis(
        unique=True,
        system_consistent=True,
        tare=tare,
        certificate=certificate,
        reason=None,
    )


def expression_text(analysis: TargetAnalysis) -> str:
    """把证书渲染成可读表达式，如 'TC-A1×1 + TC-A2×1 − TC-A3×1'。"""
    if not analysis.certificate:
        return ""
    parts: list[str] = []
    for term in analysis.certificate:
        name = term.ref or f"记录#{term.record_id}"
        coef = term.coefficient
        if not parts:
            sign = "" if coef > 0 else "−"
            c_abs = abs(coef)
        else:
            sign = " + " if coef > 0 else " − "
            c_abs = abs(coef)
        coef_txt = str(c_abs) if c_abs != 1 else ""
        parts.append(f"{sign}{coef_txt}{name}")
    return "".join(parts)
