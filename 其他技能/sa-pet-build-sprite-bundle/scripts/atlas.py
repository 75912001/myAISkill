"""从资产根帧表和宠物散帧生成并回读验证单张 RGBA 图集."""

import csv
import hashlib
import json
import math
import struct
from pathlib import Path

from PIL import Image, PngImagePlugin


def _read_frame(path, expected_hash=None):
    # Pillow 可将 16 位彩色 PNG 自动降为 8 位, 需要在转换前检查 IHDR.
    with path.open("rb") as stream:
        if expected_hash is not None:
            if hashlib.sha256(stream.read()).hexdigest() != expected_hash:
                raise ValueError(f"补充槽散帧 SHA-256 与归集证据不符: {path}")
            stream.seek(0)
        header = stream.read(26)
        stream.seek(0)
        with Image.open(stream) as image:
            if image.format != "PNG" or image.n_frames != 1 or header[24] > 8:
                raise ValueError(f"需要可无损转 RGBA8 的单帧 PNG: {path}")
            if image.getexif().get(274, 1) != 1:
                raise ValueError(f"源图含需单独处理的 EXIF 方向: {path}")
            pixels = image.convert("RGBA")
            display = tuple(image.info.get(key) for key in ("icc_profile", "gamma", "chromaticity", "srgb"))
            if display[0] and image.mode in {"1", "L", "LA"}:
                raise ValueError(f"源图的灰度 ICC 配置不能直接用于 RGBA 图集: {path}")
    return pixels, display


def _v2_rows(frame_table, wanted):
    # 正式 v2 表每个帧号占一行, 值是 JSON. 仅解码选中的记录.
    keys = {str(frame_id) for frame_id in wanted}
    with frame_table.open(encoding="utf-8-sig") as stream:
        if stream.readline().strip() != "format: sa-frame-id-v2" or stream.readline().strip() != "frames:":
            raise ValueError(f"无法识别帧表格式: {frame_table}")
        for line in stream:
            key, _, value = line.partition(":")
            key = key.strip()
            if key not in keys:
                continue
            yield int(key), json.loads(value)


def _slot_rows(frame_table, wanted, directory):
    # 同号可能出现在多个客户端或归集目录. 须同时匹配槽号和归集位置.
    slot = directory.name.rsplit(".", 1)[-1]
    with frame_table.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t")
        fields = {"槽", "帧", "宽", "高", "偏移X", "偏移Y", "归集位置", "SHA256"}
        if not fields.issubset(rows.fieldnames or []):
            raise ValueError(f"补充槽散帧 TSV 缺少所需列: {frame_table}")
        for row in rows:
            if row["槽"] != slot:
                continue
            frame_id = int(row["帧"])
            resource = directory / f"{frame_id}.png"
            if frame_id not in wanted or Path(row["归集位置"]) != resource:
                continue
            yield frame_id, {"width": int(row["宽"]), "height": int(row["高"]),
                             "offset": [int(row["偏移X"]), int(row["偏移Y"])],
                             "resource": resource.as_posix(), "sha256": row["SHA256"].lower()}


def _frame_records(frame_table, wanted, pet_dir, root):
    if frame_table.suffix.lower() == ".tsv":
        rows = _slot_rows(frame_table, wanted, pet_dir.resolve().relative_to(root))
    else:
        rows = _v2_rows(frame_table, wanted)
    records = {}
    for frame_id, row in rows:
        if frame_id in records:
            raise ValueError(f"帧表重复登记帧号 {frame_id}")
        if not all(type(row.get(k)) is int and row[k] > 0 for k in ("width", "height")):
            raise ValueError(f"帧 {frame_id} 缺少有效宽高")
        offset = row.get("offset")
        if not isinstance(offset, list) or len(offset) != 2 or any(type(v) is not int for v in offset):
            raise ValueError(f"帧 {frame_id} 缺少有效绘制偏移")
        if not isinstance(row.get("resource"), str) or not row["resource"]:
            raise ValueError(f"帧 {frame_id} 缺少来源路径")
        records[frame_id] = row
    missing = wanted - records.keys()
    if missing:
        raise ValueError(f"帧表缺少 {len(missing)} 帧: {sorted(missing)[:20]}")
    return records


def build_atlas(pet_dir: Path, frame_table: Path, animation_ids: set[int], output_dir: Path,
                *, assets_root: Path | None = None) -> int:
    """向调用方的暂存目录写入两个文件并核验, 返回收录的唯一帧数."""
    if any(type(frame_id) is not int or frame_id < 1 for frame_id in animation_ids):
        raise ValueError("动作引用中存在非法帧号")
    local = {}
    for path in pet_dir.glob("*.png"):
        if path.stem.isascii() and path.stem.isdigit():
            frame_id = int(path.stem)
            if frame_id < 1 or frame_id in local:
                raise ValueError(f"非法或重复的本地帧号: {path.name}")
            local[frame_id] = path
    wanted = animation_ids.union(local)
    if not wanted:
        raise ValueError(f"未找到数字命名的散帧或动作帧: {pet_dir}")
    # 经原版核实的帧表可以放在暂存目录, resource 始终相对于指定资产根.
    root = (assets_root if assets_root is not None else frame_table.parent).resolve(strict=True)
    records = _frame_records(frame_table, wanted, pet_dir, root)

    # 按高度排架. 整帧平铺保留透明像素的 RGB, margin 四项均为 0.
    area = sum((r["width"] + 2) * (r["height"] + 2) for r in records.values())
    row_limit = max(math.isqrt(area) + 1, max(r["width"] for r in records.values()) + 2)
    sprites = []
    x = y = 1
    row_height = atlas_width = 0
    for frame_id, row in sorted(records.items(), key=lambda pair: (-pair[1]["height"], pair[0])):
        w, h = row["width"], row["height"]
        if x + w + 1 > row_limit:
            x, y, row_height = 1, y + row_height + 2, 0
        sprites.append({"frameid": frame_id, "region": {"x": x, "y": y, "w": w, "h": h},
                        "margin": {"x": 0, "y": 0, "w": 0, "h": 0}, "offset": row["offset"]})
        atlas_width = max(atlas_width, x + w + 1)
        row_height = max(row_height, h)
        x += w + 2
    atlas_height = y + row_height + 1
    atlas = Image.new("RGBA", (atlas_width, atlas_height))
    sources = {}
    display = None
    for sprite in sprites:
        frame_id = sprite["frameid"]
        row = records[frame_id]
        relative = Path(row["resource"])
        registered = (root / relative).resolve()
        if relative.anchor or not registered.is_relative_to(root):
            raise ValueError(f"帧 {frame_id} 的 resource 必须是资产目录内的相对路径: {relative}")
        path = local.get(frame_id, registered).resolve()
        pixels, source_display = _read_frame(path, row.get("sha256"))
        if pixels.size != (row["width"], row["height"]):
            raise ValueError(f"帧 {frame_id} 源图尺寸 {pixels.size} 与帧表不符: {path}")
        if path != registered:
            reference, reference_display = _read_frame(registered)
            if reference.size != pixels.size or reference_display != source_display or reference.tobytes() != pixels.tobytes():
                raise ValueError(f"帧 {frame_id} 同号异版, 需核对该版本的帧表: {path} / {registered}")
        if display is not None and display != source_display:
            raise ValueError(f"帧 {frame_id} 的色彩声明与同图集其他帧不一致: {path}")
        display = source_display
        sources[frame_id] = path
        region = sprite["region"]
        atlas.paste(pixels, (region["x"], region["y"]))

    icc, gamma, chroma, srgb = display
    info = PngImagePlugin.PngInfo()
    if gamma is not None:
        info.add(b"gAMA", struct.pack(">I", round(gamma * 100000)))
    if chroma is not None:
        info.add(b"cHRM", struct.pack(">8I", *(round(value * 100000) for value in chroma)))
    if srgb is not None:
        info.add(b"sRGB", bytes([srgb]))
    png_path = output_dir / "图集.png"
    sheet_path = output_dir / "图集.tpsheet"
    atlas.save(png_path, pnginfo=info, icc_profile=icc)
    atlas.close()
    # 沿用蒙奇图集的 Tab 缩进, 每条精灵记录完整地写在一行.
    sprite_lines = ",\n".join("\t" * 4 + json.dumps(sprite, ensure_ascii=False) for sprite in sprites)
    sheet_text = (
        '{\n\t"textures": [\n\t\t{\n'
        f'\t\t\t"image": {json.dumps(png_path.name, ensure_ascii=False)},\n'
        '\t\t\t"size": {\n'
        f'\t\t\t\t"w": {atlas_width},\n\t\t\t\t"h": {atlas_height}\n'
        '\t\t\t},\n\t\t\t"sprites": [\n'
        f'{sprite_lines}\n'
        '\t\t\t]\n\t\t}\n\t]\n}\n'
    )
    sheet_path.write_text(sheet_text, encoding="utf-8", newline="\n")

    # 从落盘文件读取 region, 核对源图每个通道, 包含透明和半透明像素.
    texture, = json.loads(sheet_path.read_text(encoding="utf-8"))["textures"]
    restored, atlas_display = _read_frame(output_dir / texture["image"])
    dimensions = texture["size"]
    extracted = set()
    if restored.size != (dimensions["w"], dimensions["h"]) or display != atlas_display:
        raise ValueError("图集回读时尺寸或色彩声明不一致")
    for sprite in texture["sprites"]:
        frame_id = sprite["frameid"]
        r = sprite["region"]
        original, _ = _read_frame(sources[frame_id], records[frame_id].get("sha256"))
        rectangle = r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]
        if (frame_id in extracted or min(rectangle) < 0 or rectangle[2] > restored.width
                or rectangle[3] > restored.height or (r["w"], r["h"]) != original.size
                or sprite["offset"] != records[frame_id]["offset"] or any(sprite["margin"].values())
                or restored.crop(rectangle).tobytes() != original.tobytes()):
            raise ValueError(f"逐帧回读不一致: {frame_id}")
        extracted.add(frame_id)
    if extracted != wanted:
        raise ValueError("图集回读帧号与输入不一致")
    return len(extracted)
