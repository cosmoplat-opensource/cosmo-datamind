# -*- coding: utf-8 -*-
"""DR-219:基准审计里确认的误拦——占比列、对象名的一部分、与自身分组汇总比较。"""
import pytest

import intent_check
import qa_submit_checks as C
import query_evidence


@pytest.mark.parametrize("question,sql,met", [
    ("各公司占多少市场份额", "SELECT 公司, SUM(市场份额) FROM 品牌 GROUP BY 公司", True),
    ("各公司占多少市场份额", "SELECT 公司, SUM(销量) FROM 品牌 GROUP BY 公司", False),
    ("各公司占多少市场份额", "SELECT 1.0 * SUM(a) / SUM(b) FROM 品牌", True),
    ("各公司占多少市场份额", "not sql (((", False),
])
def test_a_column_that_already_is_the_share_needs_no_division(question, sql, met):
    assert (C.unmet(C.requirements(question), sql) == []) is met


IR = {"objects": [{"name": n, "table": t} for n, t in (
    ("Code", "code"), ("Breeding_Codes", "Breeding_Codes"), ("CRASH", "crash"), ("AVOID", "avoid"), ("Address", "address"))]}


def _verdict(question, table):
    return intent_check.cross_check(question, f"SELECT COUNT(*) FROM {table}", IR)["verdict"]


def test_a_longer_object_name_wins_over_the_word_it_contains():
    assert _verdict("Count each breeding code.", "Breeding_Codes") == "partial"
    assert _verdict("Count each code.", "Breeding_Codes") == "mismatch"


def test_a_word_that_only_modifies_another_noun_does_not_name_the_object():
    assert _verdict("What is the most common crash avoidance equipment?", "avoid") == "partial"
    for q in ("How many crash?", "Which crash was the worst?", "crash avoidance for each crash"):
        assert _verdict(q, "avoid") == "mismatch"
    assert not intent_check._modifies_next_word("交通事故 数量", "交通事故")


def _join(sql):
    return query_evidence.join_problem(sql, set(), {}, {}, {})


EACH = "(SELECT id, grp, AVG(v) AS a FROM t GROUP BY id, grp)"
GROUP = "(SELECT grp, AVG(v) AS g FROM t GROUP BY grp)"


def test_a_table_may_be_compared_with_its_own_group_summary():
    assert _join(f"SELECT c.id FROM {EACH} c JOIN {GROUP} n ON c.grp = n.grp WHERE c.a > n.g") == ""
    assert _join(f"SELECT c.id FROM t c JOIN {GROUP} n ON c.grp = n.grp") == ""
    assert _join(f"SELECT c.id FROM {GROUP} n JOIN t c ON c.grp = n.grp") == ""
    assert _join(f"SELECT SUM(m.g) FROM {GROUP} m JOIN {GROUP} n ON m.grp = n.grp") == ""


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) FROM t a JOIN t b ON a.grp = b.grp",                          # 两边都会重复,要数行时不行
    f"SELECT c.id FROM t c JOIN {GROUP} n ON c.id = n.grp",                         # 不是同一列
    f"SELECT c.id FROM u c JOIN {GROUP} n ON c.grp = n.grp",                        # 不是同一张表
    f"SELECT SUM(c.a) FROM t c JOIN {EACH} n ON c.grp = n.grp",                     # 汇总粒度比连接键细
])
def test_other_self_joins_still_need_evidence(sql):
    assert "JOIN 键不在本体已验证关系上" in _join(sql)


def test_listing_pairs_from_the_same_table_is_allowed():
    """DR-221 同一张表的同一列必然是同一个编号:只列明细时行重复不影响含义。"""
    assert _join("SELECT a.id, b.id FROM t a JOIN t b ON a.grp = b.grp") == ""


def test_the_group_value_is_still_repeated_by_its_members():
    for sql in (f"SELECT SUM(n.g) FROM t c JOIN {GROUP} n ON c.grp = n.grp", f"SELECT SUM(n.g) FROM {GROUP} n JOIN t c ON c.grp = n.grp"):
        assert "扇出风险" in _join(sql)
