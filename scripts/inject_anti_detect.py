#!/usr/bin/env python3
"""
MaaShifty Pipeline 静态规范校验与交互延迟注入脚本。

功能：
1. 递归扫描 Pipeline JSON 文件（兼容 MaaFramework Pipeline V1 扁平写法与 V2 对象写法）。
2. 硬性校验点击/长按/滑动目标：
   - 禁止固定像素单点坐标 [x, y]；
   - 禁止退化矩形 [x, y, w, h]（w 或 h 小于 min_rect_size，[0, 0, 0, 0] 全屏默认值除外）；
   - 推荐使用 target: true 或合理面积的矩形区域 [x, y, w, h]。
3. 校验并批量注入随机延迟 pre_delay / post_delay（默认区间 500–1500ms），避免毫秒级连点。
4. 巡检潜在死循环风险（节点自循环但缺少 max_hit 与 timeout，或超时配置非法）。

用法示例：
  # 仅校验，不修改文件（适合 CI / 提交前检查）
  python scripts/inject_anti_detect.py --check

  # 校验并补齐缺失或低于 500ms 的延迟（保留合法值与有意设置的长延迟）
  python scripts/inject_anti_detect.py

  # 强制重新随机化所有在 [500, 1500] 区间内的延迟（打包前打乱节奏）
  python scripts/inject_anti_detect.py --re-randomize
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


POINT_ACTIONS_TARGET = {"Click", "LongPress"}
SWIPE_ACTIONS = {"Swipe"}
MULTI_SWIPE_ACTIONS = {"MultiSwipe"}
# 纯逻辑路由动作：不触发真实屏幕触控，豁免交互延迟下限
LOGIC_ONLY_ACTIONS = {"DoNothing"}
# 切页竞态巡检：规则 A（Click -> 0ms Wait -> RetryClick）与规则 B（0ms 容器挂切页 jump_back）
RACE_RULE_A_EXEMPT_KEYWORDS = (
    "Dismiss",
    "ResultClick",
    "BattleResult",
    "Defeat",
    "ClosePopup",
    "Claim",
    "BattleClick",
    "Pass_OpenTaskTab",
    "Pass_OpenRewardTab",
)
RACE_RULE_B_ENTRY_KEYWORDS = (
    "OpenFromLobby",
    "OpenFromArk",
    "OpenArk",
    "OpenSimRoom",
    "OpenFriendList",
    "ClickArkCard",
    "ClickLobbyTab",
    "ClickTab",
    "ClickEntry",
    "OpenLobbyBanner",
    "OpenMoreMenu",
)
RACE_RULE_B_EXEMPT_KEYWORDS = (
    "Battle",
    "ClosePopup",
    "Dismiss",
    "Claim",
)
# 页内轻量展开/页签切换白名单（下限 1600ms，其余大跨页下限 2200ms）
RACE_RULE_B_LIGHT_SWITCH_KEYWORDS = (
    "OpenMoreMenu",
    "ClickTab",
)
# 活动模块由独立活动开发线维护，新规过渡期先给 WARN 不阻塞常驻热推
RACE_WARN_ONLY_FILE_PREFIXES = ("event_",)
# 保留等待/防忙等语义的 DoNothing 节点名关键词（--trim-donothing 时不压零）
DONOTHING_KEEP_DELAY_KEYWORDS = (
    "WaitLoading",
    "WaitBattle",
    "WaitCombat",
    "WaitNetwork",
    "WaitAnim",
    "WaitResult",
    "WaitQuickResult",
    "WaitForNext",
    "PostBuyWait",
    "Cooldown",
    "Delay",
    "Pause",
    "KeepAlive",
    "Verify",
    "BattleAlive",
    "EnteredLoading",
)

FLASH_SALE_CONFIRM_NODE = "Common_DismissFlashSaleConfirm"
FLASH_SALE_CLOSE_NODE = "Common_DismissFlashSale"
FLASH_SALE_GUARD_SKIP_FILES = {"startup.json"}
FLASH_SALE_GUARD_SKIP_NODES = {
    "Default",
    "Common_FailLobbyReached",
    "Common_FailLobbyReachedArk",
    "Common_FailTrigger",
    "Common_FailMarkTask",
    "Ark_FailHubReached",
    FLASH_SALE_CONFIRM_NODE,
    "Common_DismissFlashSaleConfirmClick",
    FLASH_SALE_CLOSE_NODE,
}
FLASH_SALE_BEFORE_NODES = {
    "Common_ClosePopupBlue",
    "Common_ClosePopupWhiteMask",
    "Common_ClosePopupDark",
    "Common_ClickHomeButton",
    "Common_ClickBackButton",
}

ENTRY_CLEANUP_BARRIER_NODES = {
    FLASH_SALE_CONFIRM_NODE,
    FLASH_SALE_CLOSE_NODE,
    "Common_ClosePopupBlue",
    "Common_ClosePopupWhiteMask",
    "Common_ClosePopupDark",
}

# 显式白名单：涉及珠宝/不可逆免费扣次、必须严守 max_hit=1 防二次误扣的节点
ONE_SHOT_SKIP_ALLOWLIST = {
    "Outpost_WipeoutFreeOnly",
    "EventMajor_Shop_AdvTicket_Confirm",
    "EventMajor_Shop_Ticket_Confirm",
    "EventMajor_Shop_CoreDustBox_Confirm",
    "EventMajor_Shop_CoreDust_Confirm",
    "EventMajor_PreShop_Slot1_Confirm",
    "EventMajor_PreShop_Slot2_Confirm",
    "EventMajor_PreShop_Slot3_Confirm",
    "EventMajor_PreShop_Slot4_Confirm",
    "EventMajor_Shop_GemFilm_Confirm",
    "EventMajor2_Shop_AdvTicket_Confirm",
    "EventMajor2_Shop_Ticket_Confirm",
    "EventMajor2_Shop_CoreDustBox_Confirm",
    "EventMajor2_Shop_CoreDust_Confirm",
    "EventMajor2_PreShop_Slot1_Confirm",
    "EventMajor2_PreShop_Slot2_Confirm",
    "EventMajor2_PreShop_Slot3_Confirm",
    "EventMajor2_PreShop_Slot4_Confirm",
    "EventMajor2_Shop_GemFilm_Confirm",
}

FAIL_TERMINAL_NODES = {
    "Common_FailAfterLobby",
    "Common_FailMarkTask",
    "Ark_FailAfterArkHub",
    "Tower_FailToArkHub",
    "Arena_FailToArkHub",
    "Interception_FailToArkHub",
    "Coop_FailAfterCleanLobby",
    "SoloRaid_FailAfterCleanLobby",
    "Equip_FailToLobby",
    "EventMajor_FailAfterLobby",
    "EventMajor2_FailAfterLobby",
}


@dataclass
class Issue:
    severity: str  # "ERROR" | "WARN"
    code: str
    file: str
    node: str
    field: str
    message: str


@dataclass
class Report:
    files_scanned: int = 0
    files_modified: int = 0
    nodes_scanned: int = 0
    nodes_modified: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "ERROR"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.severity == "WARN"]


def is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def extract_action(node: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """同时兼容 Pipeline V1（扁平）与 Pipeline V2（action.type + action.param）。"""
    action = node.get("action")
    if isinstance(action, dict):
        act_type = str(action.get("type", "DoNothing"))
        param = action.get("param")
        return act_type, param if isinstance(param, dict) else {}
    if isinstance(action, str):
        return action, node
    return "DoNothing", node


def validate_coord_value(
    value: Any,
    rel_file: str,
    node_name: str,
    field_name: str,
    min_rect_size: int,
    report: Report,
) -> None:
    """检查 target / begin / end 是否存在固定单点或退化矩形。"""
    if value is None or value is True or isinstance(value, str):
        return

    if isinstance(value, list):
        # 禁止 [x, y] 单点坐标
        if len(value) == 2 and all(is_number(v) for v in value):
            report.issues.append(
                Issue(
                    severity="ERROR",
                    code="FIXED_SINGLE_POINT",
                    file=rel_file,
                    node=node_name,
                    field=field_name,
                    message=(
                        f"检测到固定单点坐标 {value}，请改为 target: true "
                        f"或面积不小于 {min_rect_size}x{min_rect_size} 的矩形区域 [x, y, w, h]。"
                    ),
                )
            )
            return

        # 检查 [x, y, w, h] 是否退化为近似单点
        if len(value) == 4 and all(is_number(v) for v in value):
            x, y, w, h = value
            if (x, y, w, h) == (0, 0, 0, 0):
                return
            if w < min_rect_size or h < min_rect_size:
                report.issues.append(
                    Issue(
                        severity="ERROR",
                        code="DEGENERATE_RECT",
                        file=rel_file,
                        node=node_name,
                        field=field_name,
                        message=(
                            f"矩形区域 {value} 尺寸过小（w={w}, h={h}，要求 >= {min_rect_size}），"
                            "易退化为固定单点点击。"
                        ),
                    )
                )
            return

        # 多目标列表（如 MultiSwipe 或 target 列表）递归检查
        for idx, item in enumerate(value):
            if isinstance(item, list):
                validate_coord_value(
                    item,
                    rel_file,
                    node_name,
                    f"{field_name}[{idx}]",
                    min_rect_size,
                    report,
                )


def check_target_rules(
    node: dict[str, Any],
    rel_file: str,
    node_name: str,
    min_rect_size: int,
    report: Report,
) -> None:
    act_type, param = extract_action(node)

    if act_type in POINT_ACTIONS_TARGET:
        validate_coord_value(
            param.get("target", True),
            rel_file,
            node_name,
            "action.target",
            min_rect_size,
            report,
        )
    elif act_type in SWIPE_ACTIONS:
        validate_coord_value(
            param.get("begin"),
            rel_file,
            node_name,
            "action.begin",
            min_rect_size,
            report,
        )
        validate_coord_value(
            param.get("end"),
            rel_file,
            node_name,
            "action.end",
            min_rect_size,
            report,
        )
    elif act_type in MULTI_SWIPE_ACTIONS:
        swipes = param.get("swipes", [])
        if isinstance(swipes, list):
            for idx, sw in enumerate(swipes):
                if isinstance(sw, dict):
                    validate_coord_value(
                        sw.get("begin"),
                        rel_file,
                        node_name,
                        f"action.swipes[{idx}].begin",
                        min_rect_size,
                        report,
                    )
                    validate_coord_value(
                        sw.get("end"),
                        rel_file,
                        node_name,
                        f"action.swipes[{idx}].end",
                        min_rect_size,
                        report,
                    )


def extract_next_names(entries: Any) -> list[str]:
    names: list[str] = []
    if isinstance(entries, str):
        entries = [entries]
    if not isinstance(entries, list):
        return names
    for item in entries:
        if isinstance(item, str):
            clean = item
            for prefix in ("[JumpBack]", "[Anchor]"):
                if clean.startswith(prefix):
                    clean = clean[len(prefix) :]
            names.append(clean)
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            names.append(item["name"])
    return names


def check_finite_loop_rules(
    node: dict[str, Any],
    rel_file: str,
    node_name: str,
    report: Report,
) -> None:
    next_names = extract_next_names(node.get("next")) + extract_next_names(
        node.get("interrupt")
    )
    timeout = node.get("timeout")
    max_hit = node.get("max_hit")

    if timeout is not None and (not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0):
        report.issues.append(
            Issue(
                severity="ERROR",
                code="INVALID_TIMEOUT",
                file=rel_file,
                node=node_name,
                field="timeout",
                message=f"timeout={timeout!r} 非法，必须为正整数毫秒值以防止无限等待。",
            )
        )

    if max_hit is not None and (not isinstance(max_hit, int) or isinstance(max_hit, bool) or max_hit <= 0):
        report.issues.append(
            Issue(
                severity="ERROR",
                code="INVALID_MAX_HIT",
                file=rel_file,
                node=node_name,
                field="max_hit",
                message=f"max_hit={max_hit!r} 非法，必须为正整数。",
            )
        )

    if node_name in next_names and max_hit is None and timeout is None:
        report.issues.append(
            Issue(
                severity="WARN",
                code="SELF_LOOP_UNBOUNDED",
                file=rel_file,
                node=node_name,
                field="next",
                message="节点包含自引用循环且未显式设置 max_hit 或 timeout，存在死循环挂机风险。",
            )
        )


def has_nonzero_wait_freezes(node: dict[str, Any]) -> bool:
    for key in ("pre_wait_freezes", "post_wait_freezes"):
        val = node.get(key)
        if isinstance(val, dict) and is_number(val.get("time")) and val["time"] > 0:
            return True
        if is_number(val) and val > 0:
            return True
    return False


def is_polling_or_buffered_donothing(
    node_name: str,
    node: dict[str, Any],
    jump_back_targets: set[str],
    max_delay: int,
) -> bool:
    """判断 DoNothing 节点是否属于防忙等轮询或显式动画缓冲节点（应保留原有延迟）。"""
    if node_name in jump_back_targets:
        return True
    if has_nonzero_wait_freezes(node):
        return True
    for field_name in ("pre_delay", "post_delay"):
        cur = node.get(field_name)
        if isinstance(cur, int) and not isinstance(cur, bool) and cur > max_delay:
            return True
    return any(kw in node_name for kw in DONOTHING_KEEP_DELAY_KEYWORDS)


def process_donothing_delay_field(
    node: dict[str, Any],
    field_name: str,
    rel_file: str,
    node_name: str,
    keep_delay: bool,
    min_delay: int,
    max_delay: int,
    check_only: bool,
    trim_donothing: bool,
    report: Report,
) -> bool:
    """处理 DoNothing 纯逻辑节点的延迟字段：
    - 禁止非法/负值延迟；
    - 轮询/jump_back 节点若延迟过低则保底防忙等；
    - 纯路由节点缺失延迟时显式补 0（防止继承 Default 节点的 593/898ms 延迟），
      在 --trim-donothing 模式下将 [1, max_delay] 历史自动注入延迟压缩为 0。
    """
    current = node.get(field_name)
    is_valid_int = isinstance(current, int) and not isinstance(current, bool)

    if current is not None and (not is_valid_int or current < 0):
        if check_only:
            report.issues.append(
                Issue(
                    severity="ERROR",
                    code="INVALID_DELAY",
                    file=rel_file,
                    node=node_name,
                    field=field_name,
                    message=f"DoNothing 节点 {field_name}={current!r} 非法，必须为 >= 0 的整数毫秒值。",
                )
            )
            return False
        node[field_name] = 0
        return True

    if keep_delay:
        # 轮询/缓冲节点保留已有合法延迟，不做压零
        return False

    # 纯路由 DoNothing：未显式配置时会继承 Default 节点的延迟，必须显式落 0
    if current is None:
        if check_only:
            report.issues.append(
                Issue(
                    severity="ERROR",
                    code="DONOTHING_MISSING_EXPLICIT_DELAY",
                    file=rel_file,
                    node=node_name,
                    field=field_name,
                    message=(
                        f"纯路由 DoNothing 节点缺少显式 {field_name}（会隐式继承 Default 延迟），"
                        "请显式设为 0 或运行 scripts/inject_anti_detect.py 自动补齐。"
                    ),
                )
            )
            return False
        node[field_name] = 0
        return True

    if trim_donothing and not check_only and 0 < current <= max_delay:
        node[field_name] = 0
        return True

    return False


def process_delay_field(
    node: dict[str, Any],
    field_name: str,
    rel_file: str,
    node_name: str,
    min_delay: int,
    max_delay: int,
    check_only: bool,
    re_randomize: bool,
    preserve_long_delay: bool,
    rng: random.Random,
    report: Report,
) -> bool:
    """校验或注入单个延迟字段，返回是否发生修改。"""
    current = node.get(field_name)
    is_valid_int = isinstance(current, int) and not isinstance(current, bool)

    needs_inject = False
    if not is_valid_int or current < min_delay:
        needs_inject = True
        if check_only:
            report.issues.append(
                Issue(
                    severity="ERROR",
                    code="DELAY_OUT_OF_RANGE",
                    file=rel_file,
                    node=node_name,
                    field=field_name,
                    message=(
                        f"{field_name}={current!r} 缺失或低于最小随机延迟 {min_delay}ms，"
                        "请运行 scripts/inject_anti_detect.py 自动注入。"
                    ),
                )
            )
            return False
    elif current > max_delay:
        if not preserve_long_delay:
            needs_inject = True
            if check_only:
                report.issues.append(
                    Issue(
                        severity="ERROR",
                        code="DELAY_ABOVE_MAX",
                        file=rel_file,
                        node=node_name,
                        field=field_name,
                        message=(
                            f"{field_name}={current}ms 高于上限 {max_delay}ms"
                            "（且未开启 --preserve-long-delay）。"
                        ),
                    )
                )
                return False
    elif re_randomize and not check_only:
        needs_inject = True

    if needs_inject and not check_only:
        # 使用 50ms 步进或任意毫秒随机值，更接近自然人工操作抖动
        new_val = rng.randint(min_delay, max_delay)
        if new_val != current:
            node[field_name] = new_val
            return True
    return False


def _next_entry_name(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("name", ""))
    return str(entry)


def _next_entry_is_jump_back(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("jump_back") is True


def process_flash_sale_guard(
    node: dict[str, Any],
    file_name: str,
    rel_file: str,
    node_name: str,
    all_reco_types: dict[str, str],
    check_only: bool,
    report: Report,
) -> bool:
    """校验或自动注入全局防限时闪促（FLASH SALE）Gank 守卫节点。"""
    if file_name in FLASH_SALE_GUARD_SKIP_FILES or node_name in FLASH_SALE_GUARD_SKIP_NODES:
        return False

    nxt = node.get("next")
    if not isinstance(nxt, list) or not nxt:
        return False

    timeout = node.get("timeout", 20000)
    if is_number(timeout) and timeout <= 500:
        return False

    non_guard_names = [
        _next_entry_name(item)
        for item in nxt
        if _next_entry_name(item) not in (FLASH_SALE_CONFIRM_NODE, FLASH_SALE_CLOSE_NODE)
    ]
    if not non_guard_names:
        return False
    if all(all_reco_types.get(name, "DirectHit") == "DirectHit" for name in non_guard_names):
        return False

    # 计算合法的插入上限位置：必须早于任何 Popup X / Home / Back / DirectHit 兜底节点
    def _first_barrier_idx(entries: list[Any]) -> int:
        for i, item in enumerate(entries):
            name = _next_entry_name(item)
            if name in (FLASH_SALE_CONFIRM_NODE, FLASH_SALE_CLOSE_NODE):
                continue
            if name in FLASH_SALE_BEFORE_NODES or all_reco_types.get(name, "DirectHit") == "DirectHit":
                return i
        return len(entries)

    confirm_indices = [
        i
        for i, item in enumerate(nxt)
        if _next_entry_name(item) == FLASH_SALE_CONFIRM_NODE
    ]
    close_indices = [
        i
        for i, item in enumerate(nxt)
        if _next_entry_name(item) == FLASH_SALE_CLOSE_NODE
    ]
    barrier_idx = _first_barrier_idx(nxt)

    valid = (
        len(confirm_indices) == 1
        and len(close_indices) == 1
        and _next_entry_is_jump_back(nxt[confirm_indices[0]])
        and _next_entry_is_jump_back(nxt[close_indices[0]])
        and confirm_indices[0] < close_indices[0]
        and close_indices[0] < barrier_idx
    )
    if valid:
        return False

    if check_only:
        report.issues.append(
            Issue(
                severity="ERROR",
                code="MISSING_FLASH_SALE_GUARD",
                file=rel_file,
                node=node_name,
                field="next",
                message=(
                    f"缺少有序的防闪促守卫（{FLASH_SALE_CONFIRM_NODE} -> {FLASH_SALE_CLOSE_NODE}, jump_back=true，"
                    "且需位于 ClosePopup/Home/Back/DirectHit 之前），请运行 scripts/inject_anti_detect.py 自动注入。"
                ),
            )
        )
        return False

    cleaned = [
        item
        for item in nxt
        if _next_entry_name(item) not in (FLASH_SALE_CONFIRM_NODE, FLASH_SALE_CLOSE_NODE)
    ]
    insert_at = _first_barrier_idx(cleaned)
    guard_entries = [
        {"name": FLASH_SALE_CONFIRM_NODE, "jump_back": True},
        {"name": FLASH_SALE_CLOSE_NODE, "jump_back": True},
    ]
    node["next"] = cleaned[:insert_at] + guard_entries + cleaned[insert_at:]
    return True


def check_structural_guardrails(
    node: dict[str, Any],
    file_name: str,
    rel_file: str,
    node_name: str,
    all_nodes: dict[str, dict[str, Any]],
    all_reco_types: dict[str, str],
    report: Report,
) -> None:
    """架构防漏领三道红线：入口清障顺序、禁一锤子盲跳、异常静默回大厅预警。"""
    if file_name in {"common.json", "default_pipeline.json", "startup.json", "loginpopups.json"}:
        return

    next_names = extract_next_names(node.get("next"))
    on_error_names = extract_next_names(node.get("on_error"))

    # 红线 1（ERROR）：*_Entry / *_WaitEntryLoaded 中业务入口点击严禁排在闪促/弹窗清障之前
    if (node_name.endswith("Entry") or node_name.endswith("WaitEntryLoaded")) and not node_name.endswith("ProbeEntry"):
        barrier_indices = [i for i, n in enumerate(next_names) if n in ENTRY_CLEANUP_BARRIER_NODES]
        if barrier_indices:
            cleanup_end = max(barrier_indices)
            for cand in next_names[:cleanup_end]:
                if cand.startswith("Common_"):
                    continue
                if any(k in cand for k in ("Close", "Dismiss", "Back", "Resume", "Escape", "Ready")):
                    continue
                target_node = all_nodes.get(cand)
                if not isinstance(target_node, dict):
                    continue
                act_type, _ = extract_action(target_node)
                if act_type == "Click" and any(k in cand for k in ("Open", "ClickTab", "Enter")):
                    report.issues.append(
                        Issue(
                            severity="ERROR",
                            code="ENTRY_OPEN_BEFORE_CLEANUP",
                            file=rel_file,
                            node=node_name,
                            field="next",
                            message=(
                                f"入口点击节点 {cand} 排在闪促/弹窗清障节点之前，"
                                "大厅存在弹窗时可能穿透误点，请移至清障节点之后。"
                            ),
                        )
                    )

    # 红线 2（ERROR）：禁止免费点击 max_hit=1 -> 非 jump_back 的 DirectHit 等待 -> on_error 直接跳过推进
    act_type, _ = extract_action(node)
    raw_next = node.get("next")
    single_next_is_jump_back = (
        isinstance(raw_next, list)
        and len(raw_next) == 1
        and _next_entry_is_jump_back(raw_next[0])
    )
    if (
        act_type == "Click"
        and node.get("max_hit") == 1
        and node_name not in ONE_SHOT_SKIP_ALLOWLIST
        and len(next_names) == 1
        and not single_next_is_jump_back
    ):
        wait_name = next_names[0]
        wait_node = all_nodes.get(wait_name)
        if isinstance(wait_node, dict) and all_reco_types.get(wait_name, "DirectHit") == "DirectHit":
            wait_on_error = extract_next_names(wait_node.get("on_error"))
            if wait_on_error and not any(n in FAIL_TERMINAL_NODES for n in wait_on_error):
                report.issues.append(
                    Issue(
                        severity="ERROR",
                        code="ONE_SHOT_BLIND_SKIP",
                        file=rel_file,
                        node=node_name,
                        field="max_hit",
                        message=(
                            f"Click 节点 max_hit=1 且下游 DirectHit 等待节点 {wait_name} 的 on_error={wait_on_error} "
                            "在超时后直接跳过推进，动画吞点击时将静默漏领；请改为 jump_back 闭环核验重试（付费/不可逆节点除外）。"
                        ),
                    )
                )

    # 红线 3（WARN）：非显式关窗/收尾节点禁止 on_error 直接走 Common_BackToLobby 静默报绿
    if "Common_BackToLobby" in on_error_names:
        if not any(k in node_name for k in ("Close", "Exit", "FoldBack", "BackTo")):
            report.issues.append(
                Issue(
                    severity="WARN",
                    code="SILENT_BACK_TO_LOBBY_ON_ERROR",
                    file=rel_file,
                    node=node_name,
                    field="on_error",
                    message=(
                        "非收尾节点在 on_error 中直接回退 Common_BackToLobby，异常超时时可能静默假绿；"
                        "建议新代码改为 Common_FailAfterLobby 并以正向完成态区分合法跳过。"
                    ),
                )
            )


def _is_zero_delay_donothing(node: dict[str, Any]) -> bool:
    act_type, _ = extract_action(node)
    if act_type != "DoNothing":
        return False
    pre = node.get("pre_delay", 0)
    post = node.get("post_delay", 0)
    return (
        isinstance(pre, int)
        and not isinstance(pre, bool)
        and isinstance(post, int)
        and not isinstance(post, bool)
        and (pre + post) == 0
    )


def _extract_next_pairs(node: dict[str, Any]) -> list[tuple[str, bool]]:
    entries = node.get("next")
    if not isinstance(entries, list):
        return []
    out: list[tuple[str, bool]] = []
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            out.append((item["name"], item.get("jump_back") is True))
        elif isinstance(item, str):
            jb = item.startswith("[JumpBack]")
            clean = item.replace("[JumpBack]", "").replace("[Anchor]", "")
            out.append((clean, jb))
    return out


def check_page_transition_race_rules(
    node: dict[str, Any],
    file_name: str,
    rel_file: str,
    node_name: str,
    all_nodes: dict[str, dict[str, Any]],
    report: Report,
) -> None:
    """切页竞态静态防线（适配 DoNothing=0ms 后的快切场景）：
    - 规则 A：Click A --(non-jump_back)--> 0ms DoNothing W --(jump_back)--> Retry/同目标 Click R
      要求 A.post_delay >= 2400、R.post_delay >= 2200、R.pre_delay <= 900、W.rate_limit >= 800。
    - 规则 B：0ms Entry/Wait/Exit/Loop 容器挂载 max_hit>1 的 jump_back 切页类入口 Click
      要求 post_delay >= 2200（页内轻量菜单/Tab 白名单 >= 1600）。
    活动模块（event_*.json）由独立活动线维护，过渡期报 WARN 不阻塞常驻热推；常驻模块报 ERROR 硬拦截。
    """
    if file_name in {"common.json", "default_pipeline.json", "startup.json", "loginpopups.json"}:
        return

    sev = "WARN" if file_name.startswith(RACE_WARN_ONLY_FILE_PREFIXES) else "ERROR"
    act_type, act_param = extract_action(node)

    # 规则 A：从发起 Click A 出发检测 A -> 0ms W -> jump_back Retry/同目标 R
    if act_type == "Click" and not any(kw in node_name for kw in RACE_RULE_A_EXEMPT_KEYWORDS):
        a_post = node.get("post_delay", 0)
        a_tgt = act_param.get("target")
        for w_name, w_jb in _extract_next_pairs(node):
            if w_jb:
                continue
            w_node = all_nodes.get(w_name)
            if not isinstance(w_node, dict) or not _is_zero_delay_donothing(w_node):
                continue
            w_rl = w_node.get("rate_limit", 0)
            for r_name, r_jb in _extract_next_pairs(w_node):
                if not r_jb or any(kw in r_name for kw in RACE_RULE_A_EXEMPT_KEYWORDS):
                    continue
                r_node = all_nodes.get(r_name)
                if not isinstance(r_node, dict):
                    continue
                r_act, r_param = extract_action(r_node)
                if r_act != "Click":
                    continue
                r_tgt = r_param.get("target")
                same_target = (
                    a_tgt is not None
                    and a_tgt is not True
                    and a_tgt == r_tgt
                )
                if "Retry" not in r_name and not same_target:
                    continue

                r_pre = r_node.get("pre_delay", 0)
                r_post = r_node.get("post_delay", 0)
                problems: list[str] = []
                if isinstance(a_post, int) and a_post < 2400:
                    problems.append(f"{node_name}.post_delay={a_post}ms < 2400ms")
                if isinstance(r_post, int) and r_post < 2200:
                    problems.append(f"{r_name}.post_delay={r_post}ms < 2200ms")
                if isinstance(r_pre, int) and r_pre > 900:
                    problems.append(f"{r_name}.pre_delay={r_pre}ms > 900ms（补点前等待过长易在切页瞬间盲点误触）")
                if not isinstance(w_rl, int) or isinstance(w_rl, bool) or w_rl < 800:
                    problems.append(f"{w_name}.rate_limit={w_rl!r} < 800ms")
                if problems:
                    report.issues.append(
                        Issue(
                            severity=sev,
                            code="PAGE_TRANSITION_RETRY_RACE",
                            file=rel_file,
                            node=node_name,
                            field="post_delay",
                            message=(
                                f"切页补点链路 {node_name} -> {w_name}(0ms) -> {r_name} 存在切页竞态风险："
                                + "；".join(problems)
                            ),
                        )
                    )

    # 规则 B：从 0ms 容器节点 W 出发检测挂在 next 中的切页 jump_back Click
    if _is_zero_delay_donothing(node) and any(k in node_name for k in ("Entry", "Wait", "Exit", "Loop")):
        for c_name, c_jb in _extract_next_pairs(node):
            if not c_jb:
                continue
            if any(ex in c_name for ex in RACE_RULE_B_EXEMPT_KEYWORDS):
                continue
            if not any(kw in c_name for kw in RACE_RULE_B_ENTRY_KEYWORDS):
                continue
            c_node = all_nodes.get(c_name)
            if not isinstance(c_node, dict):
                continue
            c_act, _ = extract_action(c_node)
            if c_act != "Click":
                continue
            mh = c_node.get("max_hit")
            if isinstance(mh, int) and mh <= 1:
                continue
            c_post = c_node.get("post_delay", 0)
            min_req = (
                1600
                if any(kw in c_name for kw in RACE_RULE_B_LIGHT_SWITCH_KEYWORDS)
                else 2200
            )
            if isinstance(c_post, int) and c_post < min_req:
                report.issues.append(
                    Issue(
                        severity=sev,
                        code="ENTRY_CLICK_POST_DELAY_SHORT",
                        file=rel_file,
                        node=node_name,
                        field="next",
                        message=(
                            f"0ms 节点 {node_name} 挂载了可重试切页入口 {c_name}，"
                            f"其 post_delay={c_post}ms < {min_req}ms，切页未完成时易连点误触目标页控件。"
                        ),
                    )
                )


def process_file(
    file_path: Path,
    root_dir: Path,
    args: argparse.Namespace,
    rng: random.Random,
    report: Report,
    all_nodes: dict[str, dict[str, Any]],
    all_reco_types: dict[str, str],
    jump_back_targets: set[str],
) -> None:
    try:
        rel_file = file_path.relative_to(root_dir).as_posix()
    except ValueError:
        rel_file = file_path.as_posix()
    report.files_scanned += 1

    try:
        raw_text = file_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except Exception as exc:
        report.issues.append(
            Issue(
                severity="ERROR",
                code="JSON_PARSE_ERROR",
                file=rel_file,
                node="<file>",
                field="",
                message=f"JSON 解析失败：{exc}",
            )
        )
        return

    if not isinstance(data, dict):
        report.issues.append(
            Issue(
                severity="ERROR",
                code="INVALID_PIPELINE_ROOT",
                file=rel_file,
                node="<file>",
                field="",
                message="Pipeline JSON 根节点必须为 JSON Object。",
            )
        )
        return

    file_changed = False

    for node_name, node_val in data.items():
        if node_name.startswith("$") or not isinstance(node_val, dict):
            continue

        report.nodes_scanned += 1
        node_changed = False

        # Default 节点校验延迟范围，但不做点击/循环结构误报
        if node_name != "Default":
            check_target_rules(node_val, rel_file, node_name, args.min_rect_size, report)
            check_finite_loop_rules(node_val, rel_file, node_name, report)
            check_structural_guardrails(
                node=node_val,
                file_name=file_path.name,
                rel_file=rel_file,
                node_name=node_name,
                all_nodes=all_nodes,
                all_reco_types=all_reco_types,
                report=report,
            )
            check_page_transition_race_rules(
                node=node_val,
                file_name=file_path.name,
                rel_file=rel_file,
                node_name=node_name,
                all_nodes=all_nodes,
                report=report,
            )
            fs_changed = process_flash_sale_guard(
                node=node_val,
                file_name=file_path.name,
                rel_file=rel_file,
                node_name=node_name,
                all_reco_types=all_reco_types,
                check_only=args.check,
                report=report,
            )
            node_changed = node_changed or fs_changed

        act_type, _ = extract_action(node_val)
        is_logic_only = node_name != "Default" and act_type in LOGIC_ONLY_ACTIONS
        if is_logic_only:
            keep_delay = is_polling_or_buffered_donothing(
                node_name=node_name,
                node=node_val,
                jump_back_targets=jump_back_targets,
                max_delay=args.max_delay,
            )
            # 防止 jump_back 轮询型 DoNothing 两个延迟同时为 0 造成高频空转烧 CPU
            if node_name in jump_back_targets:
                pre_v = node_val.get("pre_delay")
                post_v = node_val.get("post_delay")
                if (
                    isinstance(pre_v, int)
                    and not isinstance(pre_v, bool)
                    and isinstance(post_v, int)
                    and not isinstance(post_v, bool)
                    and (pre_v + post_v) < 300
                ):
                    if args.check:
                        report.issues.append(
                            Issue(
                                severity="ERROR",
                                code="DONOTHING_POLL_BUSY_LOOP",
                                file=rel_file,
                                node=node_name,
                                field="post_delay",
                                message=(
                                    f"jump_back 轮询 DoNothing 节点 pre_delay+post_delay={pre_v + post_v}ms < 300ms，"
                                    "存在高频空转风险，请保留 >= 300ms 轮询间隔。"
                                ),
                            )
                        )
                    else:
                        node_val["post_delay"] = max(post_v, args.min_delay)
                        node_changed = True

            for delay_field in ("pre_delay", "post_delay"):
                changed = process_donothing_delay_field(
                    node=node_val,
                    field_name=delay_field,
                    rel_file=rel_file,
                    node_name=node_name,
                    keep_delay=keep_delay,
                    min_delay=args.min_delay,
                    max_delay=args.max_delay,
                    check_only=args.check,
                    trim_donothing=args.trim_donothing,
                    report=report,
                )
                node_changed = node_changed or changed
        else:
            for delay_field in ("pre_delay", "post_delay"):
                changed = process_delay_field(
                    node=node_val,
                    field_name=delay_field,
                    rel_file=rel_file,
                    node_name=node_name,
                    min_delay=args.min_delay,
                    max_delay=args.max_delay,
                    check_only=args.check,
                    re_randomize=args.re_randomize,
                    preserve_long_delay=args.preserve_long_delay,
                    rng=rng,
                    report=report,
                )
                node_changed = node_changed or changed

        if node_changed:
            report.nodes_modified += 1
            file_changed = True

    if file_changed and not args.check:
        formatted = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        file_path.write_text(formatted, encoding="utf-8")
        report.files_modified += 1


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MaaShifty Pipeline 静态规范巡检与交互延迟注入工具"
    )
    parser.add_argument(
        "--pipeline-dir",
        type=Path,
        default=Path("resource/base/pipeline"),
        help="Pipeline 目录路径（默认：resource/base/pipeline）",
    )
    parser.add_argument(
        "--min-delay",
        type=int,
        default=500,
        help="最小随机延迟（毫秒，默认 500）",
    )
    parser.add_argument(
        "--max-delay",
        type=int,
        default=1500,
        help="最大随机延迟（毫秒，默认 1500）",
    )
    parser.add_argument(
        "--min-rect-size",
        type=int,
        default=8,
        help="矩形目标 [x, y, w, h] 允许的最小宽/高像素（默认 8）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅执行规范校验，不写入任何文件（发现错误时返回退出码 1）",
    )
    parser.add_argument(
        "--re-randomize",
        action="store_true",
        help="强制重新随机化所有触控节点位于 [min-delay, max-delay] 区间内的延迟值",
    )
    parser.add_argument(
        "--trim-donothing",
        action="store_true",
        help="将纯路由 DoNothing 节点在 [1, max-delay] 区间内的历史延迟压缩为 0（保留轮询/等待/缓冲节点）",
    )
    parser.add_argument(
        "--no-preserve-long-delay",
        dest="preserve_long_delay",
        action="store_false",
        default=True,
        help="不保留大于 max-delay 的长等待延迟（默认保留，如启动加载/热更等待）",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="可选随机种子，用于复现注入结果",
    )
    args = parser.parse_args(argv)
    if args.min_delay < 0 or args.max_delay < args.min_delay:
        parser.error("--min-delay 必须 >= 0 且 <= --max-delay")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    root_dir = Path.cwd()
    pipeline_dir = (
        args.pipeline_dir if args.pipeline_dir.is_absolute() else root_dir / args.pipeline_dir
    )

    if not pipeline_dir.exists():
        print(f"[ERROR] Pipeline 目录不存在：{pipeline_dir}", file=sys.stderr)
        return 1

    json_files = sorted(pipeline_dir.rglob("*.json"))
    if not json_files:
        print(f"[WARN] 未在 {pipeline_dir} 下找到任何 .json 文件。")
        return 0

    rng = random.Random(args.seed)
    report = Report()

    all_nodes: dict[str, dict[str, Any]] = {}
    all_reco_types: dict[str, str] = {}
    jump_back_targets: set[str] = set()
    for jf in json_files:
        try:
            parsed = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(parsed, dict):
            continue
        for k, v in parsed.items():
            if not k.startswith("$") and isinstance(v, dict):
                all_nodes[k] = v
                reco = v.get("recognition")
                if isinstance(reco, dict):
                    all_reco_types[k] = str(reco.get("type", "DirectHit"))
                elif isinstance(reco, str):
                    all_reco_types[k] = reco
                else:
                    all_reco_types[k] = "DirectHit"
                for item in (v.get("next") or []) if isinstance(v.get("next"), list) else []:
                    if _next_entry_is_jump_back(item):
                        jump_back_targets.add(_next_entry_name(item))

    for jf in json_files:
        process_file(jf, root_dir, args, rng, report, all_nodes, all_reco_types, jump_back_targets)

    mode_label = "仅校验 (--check)" if args.check else "校验并注入"
    print(f"=== MaaShifty Pipeline 规范巡检报告 [{mode_label}] ===")
    print(
        f"扫描文件：{report.files_scanned} | 扫描节点：{report.nodes_scanned} | "
        f"修改文件：{report.files_modified} | 修改节点：{report.nodes_modified}"
    )
    print(
        f"延迟规范：[{args.min_delay}ms, {args.max_delay}ms] "
        f"（保留长延迟：{'是' if args.preserve_long_delay else '否'}） | "
        f"最小矩形尺寸：{args.min_rect_size}x{args.min_rect_size}px"
    )

    if report.warnings:
        print(f"\n[WARN] 共 {len(report.warnings)} 条风险提示：")
        for issue in report.warnings:
            print(f"  - [{issue.code}] {issue.file} :: {issue.node}.{issue.field} -> {issue.message}")

    if report.errors:
        print(f"\n[ERROR] 共 {len(report.errors)} 条硬性违规：")
        for issue in report.errors:
            print(f"  - [{issue.code}] {issue.file} :: {issue.node}.{issue.field} -> {issue.message}")
        return 1

    print("\n[OK] 所有 Pipeline 节点均通过规范校验。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
