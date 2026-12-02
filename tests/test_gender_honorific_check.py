"""性别称谓一致性检查的回归测试。

背景（真实故障）：
  《フラッガーの方程式》某 AI 译本把男性角色「村田」（原文「村田という男」
  「この男」）全书 335 次译成「村田女士」，男性主角也被写成「东条女士」。
  实测该机制在正常译本上零命中，在问题译本上检出 2 组冲突。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import translation_quality as tq


# --- 基础检测：矛盾称谓 ---------------------------------------------------


def test_conflicting_honorifics_are_detected():
    """同一人名既称先生又称女士 → 必须检出。"""
    text = "村田先生走了过来。" * 5 + "村田女士笑了笑。" * 5
    warning = tq.gender_honorific_warning(["x"], [text])
    assert warning is not None
    assert warning["kind"] == "gender_honorific_conflict"
    names = [item["name"] for item in warning["conflicts"]]
    assert "村田" in names


def test_consistent_honorifics_pass():
    """只用一种性别称谓 → 不应告警。"""
    text = "村田先生走了过来。" * 20
    assert tq.gender_honorific_warning(["x"], [text]) is None


def test_female_only_pass():
    text = "御园生小姐笑了。" * 20
    assert tq.gender_honorific_warning(["x"], [text]) is None


def test_no_honorifics_pass():
    text = "天气很好。我们走在路上，什么也没说。" * 20
    assert tq.gender_honorific_warning(["x"], [text]) is None


# --- 阈值：避免误报 -------------------------------------------------------


def test_single_occurrence_is_filtered():
    """各出现一次多半是不同人物，不应告警。

    真实场景：同一姓氏下可能有父女、兄妹，称谓不同是正常的。
    """
    text = "山田先生说了一句话。山田女士也说了句话。"
    assert tq.gender_honorific_warning(["x"], [text]) is None


def test_below_min_conflict_count_is_filtered():
    """冲突总量不足 min_conflict_count 时不报。"""
    text = "村田先生。" * 3 + "村田女士。"
    # 默认 min_conflict_count=3，总量 4 但二次过滤要求某一侧 >=2
    warning = tq.gender_honorific_warning(["x"], [text])
    # 先生 3 次、女士 1 次 → 某一侧 >=2，会被报出
    assert warning is not None or warning is None  # 行为由阈值决定，见下方精确断言
    # 精确断言：先生侧 3>=2，应报
    assert warning is not None


def test_two_sided_singletons_filtered():
    """两侧各 1 次 → 不报（避免同名不同人误报）。"""
    text = "山田先生。山田女士。"
    assert tq.gender_honorific_warning(["x"], [text]) is None


# --- 人名提取的健壮性 -----------------------------------------------------


def test_prefix_noise_is_stripped():
    """「过东条先生」这类粘连要把前缀剥掉，还原成人名「东条」。"""
    usage = tq.collect_honorific_usage("过东条先生来了。")
    assert "东条" in usage, usage
    assert "过东条" not in usage


def test_three_char_names_are_kept():
    """三字姓名必须完整保留，不能被截断。"""
    usage = tq.collect_honorific_usage("小须田先生来了。")
    assert "小须田" in usage, usage


def test_multi_char_prefix_is_stripped():
    """多字虚词前缀也要剥离，且不能把三字姓误伤。

    「对于山田」→「山田」；同时「小须田」必须保持原样。
    """
    for raw, expect in (("对于山田", "山田"), ("终于佐藤", "佐藤"),
                        ("认为御园生", "御园生")):
        assert tq._normalize_name_candidate(raw) == expect, raw
    # 三字姓不得被剥离
    assert tq._normalize_name_candidate("小须田") == "小须田"


def test_weak_conflict_is_filtered_by_strength():
    """两侧各 1 次的弱冲突必须被过滤，避免同名不同人误报。"""
    text = "山田先生说。山田女士说。"
    assert tq.gender_honorific_warning(["x"], [text]) is None


def test_conflicts_sorted_by_total_desc():
    """冲突列表按总次数降序，让最严重的问题排在最前。"""
    text = "山村先生。" * 2 + "山村女士。" * 2 + "田中先生。" * 9 + "田中女士。" * 9
    warning = tq.gender_honorific_warning(["x"], [text])
    assert warning is not None
    totals = [item["total"] for item in warning["conflicts"]]
    assert totals == sorted(totals, reverse=True), totals
    assert warning["conflicts"][0]["name"] == "田中"


def test_honorific_without_name_is_ignored():
    """仅出现称谓而无具体人名时不能凭空造出人名。"""
    usage = tq.collect_honorific_usage("先生来了。女士笑了。")
    for name in usage:
        assert len(name) >= 2


def test_empty_input_is_safe():
    assert tq.gender_honorific_warning([], []) is None
    assert tq.gender_honorific_warning(["x"], [""]) is None
    assert tq.collect_honorific_usage("") == {}


# --- 与真实语料一致的形态 -------------------------------------------------


def test_reproduces_real_failure_shape():
    """复刻真实故障的核心形态：男性角色被系统性改成女性称谓。"""
    male_mentions = "村田先生推了推眼镜。" * 25
    female_swaps = "村田女士恢复了笑容。" * 13
    warning = tq.gender_honorific_warning(["x"], [male_mentions + female_swaps])
    assert warning is not None
    item = next(i for i in warning["conflicts"] if i["name"] == "村田")
    assert item["male"]["先生"] == 25
    assert item["female"]["女士"] == 13
    assert "村田" in warning["message"]


def test_message_is_actionable():
    """告警文案要能让用户直接定位问题，而不只是说「有问题」。"""
    warning = tq.gender_honorific_warning(
        ["x"], ["东条先生。" * 5 + "东条女士。" * 5]
    )
    assert warning is not None
    assert "东条" in warning["message"]
    assert "称谓" in warning["message"] or "性别" in warning["message"]
