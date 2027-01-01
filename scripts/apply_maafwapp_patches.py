#!/usr/bin/env python3
"""
MaaShifty 统一 MaaFwApp 补丁与定制资源同步脚本（本地打包与 GitHub Actions 共用）。

功能：
1. 将 scripts/patches/maafwapp-shifty.patch 幂等地应用到目标 MaaFwApp 目录
   （兼容干净上游检出与已打补丁的本地 .local-build/maafwapp 目录；匹配失败直接报错中断）。
2. 同步 MaaShifty 新增的原生 Kotlin 源码（ArenaShopValueBuyAction / PreviewOverviewPanel / ShiftyMascotView）。
3. 同步 assets/mascot/shifty_*.webp 到 app/src/main/res/raw/。
4. 终检全部关键补丁标记与文件，杜绝静默漏打导致残缺包。
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

EXPECTED_UPSTREAM_COMMIT = "1736e50deef562dc7bc0addf7c232a64897b55ac"

OVERLAY_FILES: list[tuple[str, str]] = [
    (
        "scripts/patches/ArenaShopValueBuyAction.kt",
        "app/src/main/java/com/aliothmoon/maafw/remote/ArenaShopValueBuyAction.kt",
    ),
    (
        "scripts/patches/ui/PreviewOverviewPanel.kt",
        "app/src/main/java/com/aliothmoon/maafw/ui/tasks/PreviewOverviewPanel.kt",
    ),
    (
        "scripts/patches/ui/ShiftyMascotView.kt",
        "app/src/main/java/com/aliothmoon/maafw/ui/tasks/ShiftyMascotView.kt",
    ),
    ("assets/mascot/shifty_idle.webp", "app/src/main/res/raw/shifty_idle.webp"),
    ("assets/mascot/shifty_wake.webp", "app/src/main/res/raw/shifty_wake.webp"),
    ("assets/mascot/shifty_working.webp", "app/src/main/res/raw/shifty_working.webp"),
    ("assets/mascot/shifty_sleep.webp", "app/src/main/res/raw/shifty_sleep.webp"),
]

REQUIRED_MARKERS: list[tuple[str, str]] = [
    (
        "build-logic/convention/src/main/kotlin/com/aliothmoon/maafw/gradle/BuildProfile.kt",
        "display.presets[] dimensions must be positive",
    ),
    (
        "build-logic/convention/src/main/kotlin/com/aliothmoon/maafw/gradle/AndroidApplicationConventionPlugin.kt",
        "ic_profile_splash_bmp",
    ),
    (
        "build-logic/convention/src/main/kotlin/com/aliothmoon/maafw/gradle/AndroidApplicationConventionPlugin.kt",
        'textSetting("build.versionCode", "BUILD_VERSION_CODE")',
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/project/PiInstaller.kt",
        "private fun installStamp()",
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/log/LogExportService.kt",
        "const val MAX_ZIP_BYTES = 250L * 1024 * 1024",
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/bridge/DriverClass.java",
        "humanHoldJitter",
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/maa/MaaFrameworkLibrary.kt",
        "fun MaaResourceRegisterCustomAction(",
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/remote/MaaRunner.kt",
        "loadedHotReloadStamp",
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/remote/MaaRunner.kt",
        'lib.MaaResourceRegisterCustomAction(res, "ArenaShopValueBuy"',
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/ui/tasks/TasksPreviewSection.kt",
        "showStatusBadge: Boolean = true",
    ),
    (
        "app/src/main/java/com/aliothmoon/maafw/ui/tasks/TasksScreen.kt",
        "PreviewOverviewPanel(",
    ),
    (
        "app/src/main/res/values/strings.xml",
        "tasks_preview_fullscreen",
    ),
    (
        "app/src/main/res/values-en/strings.xml",
        "tasks_preview_fullscreen",
    ),
]


def resolve_git(repo_root: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    found = shutil.which("git")
    if found:
        return found
    mingit = repo_root / ".local-build" / "mingit" / "cmd" / "git.exe"
    if mingit.is_file():
        return str(mingit)
    raise RuntimeError("未找到 git（请将 git 加入 PATH，或通过 --git 指定路径）")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_git_apply(git_exe: str, maafwapp_dir: Path, patch_file: Path, extra_args: list[str]) -> subprocess.CompletedProcess[str]:
    cmd = [git_exe, "-C", str(maafwapp_dir), "apply", "--ignore-whitespace", *extra_args, str(patch_file)]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def check_required_markers(maafwapp_dir: Path) -> list[str]:
    missing: list[str] = []
    for rel_path, marker in REQUIRED_MARKERS:
        target = maafwapp_dir / rel_path
        if not target.is_file():
            missing.append(f"缺少文件：{rel_path}")
            continue
        text = target.read_text(encoding="utf-8-sig", errors="replace")
        if marker not in text:
            missing.append(f"{rel_path} 缺少预期片段：{marker}")
    return missing


def check_overlays(repo_root: Path, maafwapp_dir: Path) -> list[str]:
    issues: list[str] = []
    for src_rel, dst_rel in OVERLAY_FILES:
        src = repo_root / src_rel
        dst = maafwapp_dir / dst_rel
        if not src.is_file():
            issues.append(f"仓库源文件缺失：{src_rel}")
        elif not dst.is_file():
            issues.append(f"目标文件缺失：{dst_rel}")
        elif sha256_file(src) != sha256_file(dst):
            issues.append(f"文件内容与仓库不一致：{dst_rel}")
    return issues


def sync_overlays(repo_root: Path, maafwapp_dir: Path) -> int:
    updated = 0
    for src_rel, dst_rel in OVERLAY_FILES:
        src = repo_root / src_rel
        if not src.is_file():
            raise FileNotFoundError(f"仓库源文件缺失：{src}")
        dst = maafwapp_dir / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_file() and sha256_file(src) == sha256_file(dst):
            continue
        shutil.copy2(src, dst)
        print(f"[SYNC] {src_rel} -> {dst_rel}")
        updated += 1
    return updated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="应用 MaaShifty 对 MaaFwApp 的统一补丁与资源同步")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="MaaShifty 仓库根目录",
    )
    parser.add_argument(
        "--maafwapp-dir",
        type=Path,
        default=None,
        help="目标 MaaFwApp 源码目录（默认：<repo-root>/.local-build/maafwapp）",
    )
    parser.add_argument("--git", type=str, default=None, help="显式指定 git 可执行文件路径")
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅检查补丁文件完整性及目标目录是否可应用/已应用，不写入文件",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    maafwapp_dir = (args.maafwapp_dir or (repo_root / ".local-build" / "maafwapp")).resolve()
    patch_file = repo_root / "scripts" / "patches" / "maafwapp-shifty.patch"

    if not patch_file.is_file():
        print(f"[ERROR] 缺少补丁文件：{patch_file}", file=sys.stderr)
        return 1
    for src_rel, _ in OVERLAY_FILES:
        if not (repo_root / src_rel).is_file():
            print(f"[ERROR] 缺少待同步文件：{repo_root / src_rel}", file=sys.stderr)
            return 1
    if not maafwapp_dir.is_dir():
        print(f"[ERROR] 目标 MaaFwApp 目录不存在：{maafwapp_dir}", file=sys.stderr)
        return 1

    git_exe = resolve_git(repo_root, args.git)

    # 检测补丁状态：可干净应用 / 已完整应用 / 冲突
    fwd = run_git_apply(git_exe, maafwapp_dir, patch_file, ["--check"])
    if fwd.returncode == 0:
        if args.check:
            print(f"[OK] 补丁校验通过（可干净应用至 {maafwapp_dir}）")
            return 0
        applied = run_git_apply(git_exe, maafwapp_dir, patch_file, [])
        if applied.returncode != 0:
            print(f"[ERROR] git apply 执行失败：\n{applied.stderr}", file=sys.stderr)
            return 1
        print("[PATCH] 已成功应用 scripts/patches/maafwapp-shifty.patch")
    else:
        rev = run_git_apply(git_exe, maafwapp_dir, patch_file, ["--reverse", "--check"])
        missing_markers = check_required_markers(maafwapp_dir)
        if rev.returncode == 0 or not missing_markers:
            print("[PATCH] maafwapp-shifty.patch 已应用，跳过重复打补丁")
        else:
            print("[ERROR] 无法应用 maafwapp-shifty.patch，且目标目录未满足全部补丁标记：", file=sys.stderr)
            print(fwd.stderr.strip(), file=sys.stderr)
            for item in missing_markers:
                print(f"  - {item}", file=sys.stderr)
            print(f"[HINT] 当前补丁基线为 Aliothmoon/MaaFwApp@{EXPECTED_UPSTREAM_COMMIT}", file=sys.stderr)
            return 1

    if args.check:
        missing_markers = check_required_markers(maafwapp_dir)
        overlay_issues = check_overlays(repo_root, maafwapp_dir)
        if missing_markers or overlay_issues:
            for item in missing_markers + overlay_issues:
                print(f"[ERROR] {item}", file=sys.stderr)
            return 1
        print("[OK] 目标目录已完整包含全部补丁标记与定制资源")
        return 0

    synced = sync_overlays(repo_root, maafwapp_dir)
    missing_markers = check_required_markers(maafwapp_dir)
    overlay_issues = check_overlays(repo_root, maafwapp_dir)
    if missing_markers or overlay_issues:
        for item in missing_markers + overlay_issues:
            print(f"[ERROR] 补丁后置核验失败：{item}", file=sys.stderr)
        return 1

    print(f"[OK] MaaFwApp 补丁与定制资源已就绪（本次同步 {synced} 个文件，全部 {len(REQUIRED_MARKERS)} 项核验通过）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
