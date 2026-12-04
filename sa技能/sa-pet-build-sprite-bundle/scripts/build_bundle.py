"""生成并验证一个宠物目录的四个共享动画编辑器文件."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from atlas import build_atlas
from sprite_config import resolve_sprite


SCRIPTS = Path(__file__).resolve().parent
OUTPUTS = ("图集.png", "图集.tpsheet", "sprite.yaml", "index.html")


def fingerprint(path):
    if path.is_symlink():
        raise ValueError(f"输出路径是符号链接, 请核实: {path}")
    if not path.exists():
        return None
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.digest()


def publish(pet, stage, before, replace):
    """先检查整组冲突, 替换失败时按逆序恢复原文件, 保留原有硬链接."""
    changed = [name for name in OUTPUTS if fingerprint(stage / name) != before[name]]
    if any(fingerprint(pet / name) != before[name] for name in OUTPUTS):
        raise ValueError("生成期间已有输出被修改, 请核实最新文件后重试.")
    conflicts = [name for name in changed if before[name] is not None]
    if conflicts and not replace:
        raise ValueError("生成结果与现有文件不同: " + ", ".join(conflicts)
                         + ". 明确需要重建这些文件时可加 --replace.")

    backup = stage / "previous"
    backup.mkdir()
    attempted = []
    try:
        for name in changed:
            target = pet / name
            if before[name] is not None:
                os.replace(target, backup / name)
            attempted.append(name)
            os.replace(stage / name, target)
    except BaseException:
        # 任何恢复失败都会向上抛出并保留整个工作目录, 供追溯和恢复.
        for name in reversed(attempted):
            if before[name] is None:
                (pet / name).unlink(missing_ok=True)
            else:
                os.replace(backup / name, pet / name)
        backup.rmdir()
        raise
    return changed


def build(pet, catalog, frame_table, replace):
    pet = pet.resolve(strict=True)
    match = re.search(r"\.(\d+)$", pet.name)
    if not pet.is_dir() or not match or pet.parent.parent.name != "宠物.精灵":
        raise ValueError("需要已有的 宠物.精灵/<分类>/<名称.ID> 散帧目录.")
    assets = pet.parents[2]
    frame_table = frame_table.resolve() if frame_table else assets / "frame.id.yaml"
    if not frame_table.is_file():
        raise FileNotFoundError(frame_table)
    node = shutil.which("node")
    if not node:
        raise ValueError("找不到用于运行共享编辑器校验的 Node.js.")
    if catalog is not None:
        catalog = catalog.resolve(strict=True)

    # 固定工作目录防止两个生成器同时发布. 进程意外退出时保留现场.
    stage = pet / ".sa-pet-build"
    try:
        stage.mkdir()
    except FileExistsError as error:
        raise ValueError(f"已有工作目录, 请核对正在运行的生成或上次中断现场: {stage}") from error
    published = False
    try:
        before = {name: fingerprint(pet / name) for name in OUTPUTS}
        yaml_text, frame_ids, source = resolve_sprite(pet, assets, catalog)
        if catalog is None and before["sprite.yaml"] is not None:
            # 本地精灵配置可能有手工注释, BOM 或 CRLF, 按原字节保留.
            shutil.copyfile(pet / "sprite.yaml", stage / "sprite.yaml")
        else:
            (stage / "sprite.yaml").write_text(yaml_text, encoding="utf-8", newline="\n")
        frame_count = build_atlas(pet, frame_table, frame_ids, stage, assets_root=assets)
        shutil.copyfile(SCRIPTS.parent / "assets" / "index.html", stage / "index.html")
        subprocess.run([node, SCRIPTS / "check_editor.cjs", assets, stage, match[1]], check=True)
        changed = publish(pet, stage, before, replace)
        published = True
    finally:
        if published or not (stage / "previous").exists():
            shutil.rmtree(stage)
        else:
            print(f"🔴 失败. 恢复未完成, 原文件与暂存产物保留于 {stage}", file=sys.stderr)
    return f"{pet.name}, 已核验 {frame_count} 张图集帧. 动作来源: {source}. 写入 {len(changed)} 个文件."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pet", type=Path, help="宠物.精灵/<分类>/<名称.ID>")
    parser.add_argument("--catalog", type=Path, help="明确选用的已核验 YAML 动作来源")
    parser.add_argument("--frame-table", type=Path, help="经核实的同版本 v2 帧表或补充槽散帧.tsv")
    parser.add_argument("--replace", action="store_true", help="替换与验证结果不同的四件套文件")
    args = parser.parse_args()
    try:
        result = build(args.pet, args.catalog, args.frame_table, args.replace)
    except Exception as error:
        message = f"🔴 失败. {error}"
        print(f"\033[31m{message}\033[0m" if sys.stderr.isatty() else message, file=sys.stderr)
        return 1
    message = f"🟢 成功. {result}"
    print(f"\033[32m{message}\033[0m" if sys.stdout.isatty() else message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
