"""空称方程组求解器的精确性与唯一性判定测试。"""

from fractions import Fraction

from app.tare_solver import (
    Equation,
    analyze_target,
    fraction_from_grams,
    system_consistency,
)


def eq(rid, items, total, ref=None):
    return Equation(rid, ref or f"R{rid}", tuple(items), Fraction(total))


def test_direct_set_combo_is_unique():
    analysis = analyze_target([eq(1, ["K1", "T1"], 1200)], ["K1", "T1"])
    assert analysis.unique is True
    assert analysis.system_consistent is True
    assert analysis.tare == Fraction(1200)
    assert len(analysis.certificate) == 1
    term = analysis.certificate[0]
    assert term.record_id == 1 and term.coefficient == 1


def test_derived_cycle_half_gram_value():
    # 三式相加：2(A+B+C)=303 -> 151.5
    eqs = [
        eq(1, ["A", "B"], 100),
        eq(2, ["B", "C"], 101),
        eq(3, ["A", "C"], 102),
    ]
    analysis = analyze_target(eqs, ["A", "B", "C"])
    assert analysis.unique is True
    assert analysis.tare == Fraction(303, 2)


def test_cross_combo_demo_scenario():
    # K-A2+T-B1 = TC-A1 + TC-A2 - TC-A3 = 1200+1350-1250 = 1300
    eqs = [
        eq(1, ["K-A1", "T-B1"], 1200, "TC-A1"),
        eq(2, ["K-A2", "T-B2"], 1350, "TC-A2"),
        eq(3, ["K-A1", "T-B2"], 1250, "TC-A3"),
    ]
    analysis = analyze_target(eqs, ["K-A2", "T-B1"])
    assert analysis.unique is True
    assert analysis.tare == 1300
    coefs = {t.ref: t.coefficient for t in analysis.certificate}
    assert coefs == {
        "TC-A1": Fraction(1),
        "TC-A2": Fraction(1),
        "TC-A3": Fraction(-1),
    }


def test_single_piece_inside_pair_is_not_unique():
    analysis = analyze_target([eq(1, ["A", "B"], 100)], ["A"])
    assert analysis.unique is False
    assert analysis.reason == "not_unique"
    assert analysis.tare is None


def test_unknown_item_is_not_unique():
    analysis = analyze_target([eq(1, ["A", "B"], 100)], ["ZZ"])
    assert analysis.unique is False


def test_no_records_is_not_unique():
    analysis = analyze_target([], ["A"])
    assert analysis.unique is False
    assert analysis.system_consistent is True


def test_duplicate_set_different_totals_conflict():
    eqs = [eq(1, ["A", "B"], 100), eq(2, ["A", "B"], 120)]
    ok, _ = system_consistency(eqs)
    assert ok is False
    analysis = analyze_target(eqs, ["A", "B"])
    assert analysis.system_consistent is False
    assert analysis.unique is False


def test_dependent_rows_with_wrong_sum_conflict():
    # R3 的件号集合 = R1 ∪ R2（系数可加），但总重 99 != 10+20
    eqs = [
        eq(1, ["A", "B"], 10),
        eq(2, ["C", "D"], 20),
        eq(3, ["A", "B", "C", "D"], 99),
    ]
    ok, _ = system_consistency(eqs)
    assert ok is False


def test_negative_derived_combo_is_computed_exactly():
    # A = (R1 + R3 - R2) / 2 = (10 + 10 - 100) / 2 = -40
    eqs = [
        eq(1, ["A", "B"], 10),
        eq(2, ["B", "C"], 100),
        eq(3, ["A", "C"], 10),
    ]
    analysis = analyze_target(eqs, ["A"])
    assert analysis.unique is True
    assert analysis.tare == Fraction(-40)


def test_decimal_gram_input_is_exact():
    assert fraction_from_grams(1200.5) == Fraction(2401, 2)
    assert fraction_from_grams("0.1") == Fraction(1, 10)
