"""按目标目录提取单精灵动画. 原版回退只使用已归档的只读证据."""

import csv
import sqlite3
from contextlib import closing
from itertools import groupby
from pathlib import Path

import yaml


DIRECTIONS = ("down", "downleft", "left", "upleft", "up", "upright", "right", "downright")
ACTIONS = {0: "attack", 2: "faint", 1: "hurt", 10: "defense", 3: "stand", 4: "walk"}
FORMAT = "sa-pet-sprite-catalog-v1"
SOUND_FIELDS = ("attackImpactFrameNumberList", "attackImpactSoundIdList",
                "attackActionSoundFrameNumberList", "attackActionSoundIdList")
# 资产根 readme.md 记录的三只查罕采用工程角色精灵的生效动作.
CHARACTERS = {"查罕·乌尔夫.394": 600300, "查罕·吉鲁.402": 600403, "查罕·鲁多.399": 600400}


def _entry(document, sprite_id, source):
    if not isinstance(document, dict) or not isinstance(document.get("sprite"), list):
        raise ValueError(f"{source} 缺少 sprite 数组")
    entries = [item for item in document["sprite"] if isinstance(item, dict) and item.get("id") == sprite_id]
    if len(entries) > 1:
        raise ValueError(f"{source} 中精灵 {sprite_id} 重复")
    return entries[0] if entries else None


def _load(source):
    # newline="" 保留正在编辑的单资源文件原换行和注释.
    with source.open(encoding="utf-8", newline="") as stream:
        text = stream.read()
    document = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    return text, document


def _draft(entry):
    entry = {k: v for k, v in entry.items() if k != "testStatus"}
    doc = {"format": FORMAT, "status": "draft", "sprite": [entry]}
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, default_flow_style=None, width=16384)


def _frames(entry):
    ids = set()
    for direction in DIRECTIONS:
        for action in ACTIONS.values():
            seq = entry.get(direction, {}).get(action)
            if not isinstance(seq, list) or not seq or any(type(i) is not int or i <= 0 for i in seq):
                raise ValueError(f"精灵 {entry['id']} 的 {direction}.{action} 帧列表无效")
            ids.update(seq)
    return ids


def _match_loose_frames(pet_dir, ids, *, required=False):
    # 8.0 与其他版本可能复用目录编号. 散帧存在时须有同号帧印证配置来源.
    loose = {int(p.stem) for p in pet_dir.glob("*.png") if p.stem.isascii() and p.stem.isdigit() and p.is_file()}
    if (loose or required) and ids.isdisjoint(loose):
        raise ValueError(f"{pet_dir.name} 的散帧与动画引用无一匹配, 需用 sa-csa-rea 核实造型和图包版本")


def _attack_events(events):
    # 出手和命中可以发生在不同帧. 100xx/101xx 使用相同的命中声音分派.
    hits, impacts, positions, sounds = [], [], [], []
    for position, value in enumerate(events, 1):
        if not value:
            continue
        if 1 <= value <= 500:
            positions.append(position)
            sounds.append(value)
        elif 10000 <= value <= 10199:
            code = value % 100
            if code in (5, 6):
                raise ValueError(f"第 {position} 帧事件 {value} 是无声命中, 当前宠物格式要求配对音效")
            hits.append(position)
            # sa.desktop/docs/原版本说明.md 的「命中事件分派」确认其余命中码默认使用 250.
            impacts.append({1: 254, 7: 254, 2: 251, 3: 251, 4: 252}.get(code, 250))
        elif value >= 10000:
            raise ValueError(f"第 {position} 帧的攻击事件 {value} 缺少已核实的映射")
        # 501..9999 超过原版播放器的音效 ID 上限.
    if not hits:
        raise ValueError("原版攻击无可表示的命中事件, 请核对 sa-csa-rea 证据")
    return dict(zip(SOUND_FIELDS, [hits, impacts, positions, sounds]))


def _from_original(pet_dir, slot, evidence):
    # 历史包可能重用槽号. 用已归档名称、分类和外观号交叉确认当前原版槽.
    with (evidence / "全部精灵动作槽.tsv").open(encoding="utf-8-sig", newline="") as stream:
        rows = [r for r in csv.DictReader(stream, delimiter="\t") if r["slot"] == str(slot)]
    if (len(rows) != 1 or rows[0]["归集名称"] != pet_dir.name.rsplit(".", 1)[0]
            or rows[0]["归集类别"] != pet_dir.parent.name):
        raise ValueError(f"目录 {pet_dir.name} 的原版槽归属未得到索引确认, 请使用 sa-csa-rea 核对")
    graphic_id = int(rows[0]["graphic_id"])
    entry = {"id": slot, "framesPerSecondByAction": {}}
    for direction in DIRECTIONS:
        entry[direction] = {}

    def uri(name):
        return (evidence / name).resolve().as_uri() + "?mode=ro"

    with closing(sqlite3.connect(uri("动作.sqlite3"), uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS client", (uri("8001动作装入.sqlite3"),))
        actions = db.execute("""
            SELECT a.action_index, a.direction, a.action_code, a.duration_ms, a.frame_count,
                   f.frame_index, f.frame_id, b.raw_frame_id, b.loaded_frame_id,
                   b.frame_dx, b.frame_dy, b.event_u16, b.offset_lookup
            FROM sprites s JOIN actions a ON a.slot = s.slot
            LEFT JOIN frames f ON f.action_id = a.id
            LEFT JOIN client.bindings b ON b.graphic_id = s.graphic_id AND b.source_slot = s.slot
                 AND b.action_index = a.action_index AND b.frame_index = f.frame_index
            WHERE s.slot = ? AND s.graphic_id = ? AND a.action_code IN (0, 2, 1, 10, 3, 4)
            ORDER BY a.direction, a.action_index, f.frame_index
        """, (slot, graphic_id))
        for (_, direction_id, code, duration, count), group in groupby(actions, key=lambda r: r[:5]):
            if not 0 <= direction_id < len(DIRECTIONS) or duration <= 0 or count <= 0:
                raise ValueError(f"槽 {slot} 含无效动作头")
            direction, action = DIRECTIONS[direction_id], ACTIONS[code]
            frames, events = [], []
            for row in group:
                idx, raw, registered, loaded, dx, dy, event, pack = row[5:]
                if (idx != len(frames) or raw != registered or pack != "adrn_136" or loaded is None
                        or loaded <= 0 or dx != 0 or dy != 0):
                    raise ValueError(f"槽 {slot} {direction}.{action} 帧 {idx} 的图包、装入或逐帧偏移需用 sa-csa-rea 核对")
                frames.append(loaded)
                events.append(event)
            if len(frames) != count or action in entry[direction]:
                raise ValueError(f"槽 {slot} {direction}.{action} 记录数量异常")
            entry[direction][action] = frames
            fps = round(1000 * count / duration, 6)
            if entry["framesPerSecondByAction"].setdefault(action, fps) != fps:
                raise ValueError(f"槽 {slot} {action} 的各方向帧率不同, 需要确认共享帧率")
            fields = {}
            if action == "attack":
                fields = _attack_events(events)
            elif action in ("walk", "faint"):
                # 即使当前方向静音, 也参与八方向一致性检查.
                pairs = [(i, e) for i, e in enumerate(events, 1) if e]
                fields = {f"{action}ActionSoundFrameNumberList": [i for i, _ in pairs],
                          f"{action}ActionSoundIdList": [e for _, e in pairs]}
            elif any(events):
                raise ValueError(f"槽 {slot} {direction}.{action} 存在宠物格式无法表达的逐帧事件")
            for key, values in fields.items():
                if entry.setdefault(key, values) != values:
                    raise ValueError(f"槽 {slot} 的 {key} 在各方向不同, 请核对共享事件")
    for action in ("walk", "faint"):
        if not entry.get(f"{action}ActionSoundFrameNumberList"):
            entry.pop(f"{action}ActionSoundFrameNumberList", None)
            entry.pop(f"{action}ActionSoundIdList", None)
    ids = _frames(entry)
    _match_loose_frames(pet_dir, ids, required=True)
    desc = f"{evidence} 的动作.sqlite3 与 8001动作装入.sqlite3, 槽 {slot}, 外观 {graphic_id}"
    return _draft(entry), ids, desc


def resolve_sprite(pet_dir: Path, assets_root: Path, catalog: Path | None = None) -> tuple[str, set[int], str]:
    """返回单精灵 YAML 文本、编辑器引用的帧号集合和证据来源. 本函数只读."""
    pet_id = int(pet_dir.name.rsplit(".", 1)[-1])
    local = pet_dir / "sprite.yaml"
    engine = assets_root.parent / "sa.asset" / "config.raw"
    source = catalog if catalog is not None else local if local.exists() else engine / "pet.sprite.yaml"
    if source.exists() or catalog is not None:
        text, doc = _load(source)
        entry = _entry(doc, pet_id, source)
        if doc.get("format") != FORMAT or doc.get("status") not in ("draft", "published"):
            raise ValueError(f"{source} 的宠物精灵格式或发布状态不正确")
        if source.resolve() == local.resolve():
            if entry is None or len(doc["sprite"]) != 1:
                raise ValueError(f"{source} 必须仅包含精灵 {pet_id}")
            return text, _frames(entry), str(source)
        if entry is not None:
            ids = _frames(entry)
            _match_loose_frames(pet_dir, ids)
            return _draft(entry), ids, f"{source}, 精灵 {pet_id}"
        if catalog is not None:
            raise ValueError(f"{source} 无精灵 {pet_id}")

    if pet_dir.parent.name == "一角鲸系" and pet_dir.name == "尼玛吉.1606":
        checked = (assets_root / "归档资料/图片配套/核对资料/宠物帧核对/无法解析动作序列帧"
                   / "7.1606/pet.sprite.yaml")
        return resolve_sprite(pet_dir, assets_root, checked)
    character_id = CHARACTERS.get(pet_dir.name) if pet_dir.parent.name == "阿布守护者系" else None
    if character_id is not None:
        source = engine / "character.sprite.yaml"
        _, doc = _load(source)
        character = _entry(doc, character_id, source)
        if character is None:
            raise ValueError(f"{source} 缺少已归档映射的角色 {character_id}")
        entry = {"id": pet_id, **{key: character[key] for key in SOUND_FIELDS}}
        for key in ("framesPerSecondByAction", *DIRECTIONS):
            entry[key] = {action: character[key][action] for action in ACTIONS.values()}
        ids = _frames(entry)
        _match_loose_frames(pet_dir, ids)
        return _draft(entry), ids, f"{source}, 角色 {character_id} 转宠物 {pet_id}"
    evidence = assets_root.parent / "原版资料" / "csa_8.0" / "逆向信息"
    if not evidence.is_dir():
        evidence = assets_root.parent / "csa_8.0" / "逆向信息"
    return _from_original(pet_dir, pet_id, evidence)
