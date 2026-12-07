'use strict';

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function checkEditor(assetRoot, bundleDir, spriteIdText) {
  const spriteId = Number(spriteIdText);
  if (!assetRoot || !bundleDir || !/^\d+$/.test(spriteIdText) || !Number.isSafeInteger(spriteId) || spriteId < 1) {
    throw new Error('用法: node check_editor.cjs <资产根目录> <四件套目录> <精灵ID>');
  }
  const library = path.join(assetRoot, '宠物.精灵');
  // 入口沿用两层相对路径, 暂存目录的磁盘位置可以不同.
  const html = fs.readFileSync(path.join(bundleDir, 'index.html'), 'utf8');
  for (const file of ['动画编辑器.css', '动画依赖.js', '动画界面.js', '动画编辑器.js']) {
    if (!html.includes('"../../' + file + '"') || !fs.statSync(path.join(library, file)).isFile()) {
      throw new Error('展示页缺少公共资源 ' + file);
    }
  }

  // 加载展示页实际使用的离线校验器, 跟随项目的动作与事件约定.
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(library, '动画依赖.js'), 'utf8'), context);
  const {readYaml, validateDocuments, directions, petActions, audioCatalog, petFaintSoundIds} = context.PetAnimationDependencies;
  const config = readYaml(fs.readFileSync(path.join(bundleDir, 'sprite.yaml'), 'utf8'));
  if (config?.sprite?.length !== 1 || config.sprite[0].id !== spriteId) {
    throw new Error('sprite.yaml 必须只包含精灵 ' + spriteId);
  }
  const {errors} = validateDocuments('pet', {
    'pet.yaml': {format: 'sa-pet-catalog-v1', status: config.status, pet: {}},
    'pet.sprite.yaml': config,
  });
  const sprite = config.sprite[0];
  if (errors.length) {
    // 项目校验器的通用音效错误缺少帧位, 用展示页自身的声音选项定位原版事件.
    for (const [label, positions, ids, allowed] of [
      ['攻击出手', sprite.attackActionSoundFrameNumberList, sprite.attackActionSoundIdList, audioCatalog.petAttackIds],
      ['攻击命中', sprite.attackImpactFrameNumberList, sprite.attackImpactSoundIdList, audioCatalog.petImpactIds],
      ['行走', sprite.walkActionSoundFrameNumberList, sprite.walkActionSoundIdList, audioCatalog.petWalkIds],
      ['倒下', sprite.faintActionSoundFrameNumberList, sprite.faintActionSoundIdList, petFaintSoundIds ?? []],
    ]) {
      if (!Array.isArray(ids) || !Array.isArray(positions)) continue;
      ids.forEach((id, i) => {
        if (!allowed.includes(id)) errors.push(`${label}第 ${positions[i]} 帧: 编辑器未收录音效 ID ${id}.`);
      });
    }
    throw new Error(errors.join('\n'));
  }
  const sheet = JSON.parse(fs.readFileSync(path.join(bundleDir, '图集.tpsheet'), 'utf8'));
  const frameIds = new Set(sheet.textures[0].sprites.map(frame => frame.frameid));
  for (const direction of directions) {
    for (const action of petActions) {
      const missing = sprite[direction][action].find(id => !frameIds.has(id));
      if (missing !== undefined) throw new Error(direction + '.' + action + ' 缺少图集帧 ' + missing);
    }
  }

  // 静音 ID 是正式事件, 没有对应的声音文件.
  const sounds = new Map(audioCatalog.sounds.map(sound => [sound.id, sound.file]));
  const events = [
    ...sprite.attackActionSoundIdList,
    ...sprite.attackImpactSoundIdList,
    ...(sprite.walkActionSoundIdList ?? []),
    ...(sprite.faintActionSoundIdList ?? []),
  ];
  for (const id of new Set(events)) {
    if (audioCatalog.silentIds.includes(id)) continue;
    const file = sounds.get(id);
    if (!file || !fs.statSync(path.join(assetRoot, '声音资源', file), {throwIfNoEntry: false})?.isFile()) {
      throw new Error('共享声音资源缺少音效 ' + id);
    }
  }
}

try {
  checkEditor(...process.argv.slice(2));
} catch (error) {
  console.error('🔴 失败 ' + error.message);
  process.exitCode = 1;
}
