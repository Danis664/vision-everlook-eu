const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const lua = require('luaparse');

const folder = __dirname;
const fixed = require('../fixed-dungeon-routes.json').dungeons;
const fdt = path.join(folder, 'mob-fdt-src', 'ForeverDungeonTools');
const classicNotice = 'Vision adaptation dated 2026-11-28: the selected factual mob records were transformed into a separate JSON data file. The output inverts each documented UiMap transform, removes encounters and out-of-frame points, and includes only floors with the same Blizzard UiMap ID and available artwork. See build-mob-overlay.cjs for the conversion.';
const classicSources = {
  'blackfathom-deeps': 'Blackfathom.lua',
  deadmines: 'Deadmines.lua',
  'ragefire-chasm': 'Ragefire.lua',
  'shadowfang-keep': 'Shadowfang.lua',
  stockade: 'Stockade.lua',
  'wailing-caverns': 'WailingCaverns.lua',
};

function luaValue(node) {
  switch (node.type) {
    case 'TableConstructorExpression': {
      const value = {};
      let index = 1;
      for (const field of node.fields) {
        const key = field.type === 'TableKeyString' ? field.key.name :
          field.type === 'TableKey' ? luaValue(field.key) : index++;
        value[key] = luaValue(field.value);
      }
      return value;
    }
    case 'StringLiteral':
      return JSON.parse(node.raw);
    case 'NumericLiteral':
    case 'BooleanLiteral':
    case 'NilLiteral':
      return node.value;
    case 'UnaryExpression':
      assert.equal(node.operator, '-');
      return -luaValue(node.argument);
    case 'IndexExpression':
    case 'Identifier':
    case 'MemberExpression':
      return null;
    default:
      throw new Error(`Unsupported field ${node.type}`);
  }
}

function sourceData(filename) {
  const contents = fs.readFileSync(path.join(fdt, 'Classic', filename), 'utf8');
  const fields = new Map();
  for (const statement of lua.parse(contents).body) {
    if (statement.type !== 'AssignmentStatement') continue;
    const lhs = statement.variables[0];
    if (lhs.type === 'IndexExpression') fields.set(lhs.base.identifier?.name, statement.init[0]);
  }
  const map = fields.get('mapInfo').fields.find(field => field.key?.name === 'uiMapToMap').value;
  return {
    frameBySublevel: Object.fromEntries(Object.entries(luaValue(map)).map(([floorId, frame]) => [
      frame.sublevel, { ...frame, floorId },
    ])),
    enemies: fields.get('dungeonEnemies').fields.map(field => luaValue(field.value)),
  };
}

const rounded = number => Number(number.toFixed(5));
const inFrame = number => Number.isFinite(number) && number >= 0 && number <= 1;
const dungeons = {};
const rejected = [];
const diagnoses = {};

for (const [slug, filename] of Object.entries(classicSources)) {
  const { frameBySublevel, enemies } = sourceData(filename);
  const layers = dungeons[slug] = {};
  const bossesInFixed = new Set(fixed[slug].floors.flatMap(floor => floor.bosses.map(boss => boss.npc)).filter(Boolean));
  diagnoses[slug] = [];
  for (const mob of enemies) {
    assert(Number.isInteger(mob.id) && mob.id > 0 && mob.name, `${slug}: invalid source NPC`);
    for (const spot of Object.values(mob.clones || {})) {
      const frame = frameBySublevel[spot.sublevel];
      assert(frame && frame.ax !== 0 && frame.ay !== 0, `${slug}: unmapped sublevel ${spot.sublevel}`);
      const floor = fixed[slug].floors.find(candidate => candidate.id === Number(frame.floorId));
      assert(floor?.image, `${slug}: missing source-matched image ${frame.floorId}`);
      const x = (spot.x - frame.bx) / frame.ax;
      const y = (spot.y - frame.by) / frame.ay;
      if (mob.isBoss || bossesInFixed.has(mob.id)) {
        const match = floor.bosses.find(boss => boss.npc === mob.id);
        if (match) diagnoses[slug].push(rounded(Math.hypot(match.x - x, match.y - y)));
        continue;
      }
      if (!inFrame(x) || !inFrame(y)) {
        rejected.push({ slug, floor: frame.floorId, npc: mob.id, x, y });
        continue;
      }
      const layer = layers[frame.floorId] ??= { classic: [] };
      layer.classic.push({ npc: mob.id, name: mob.name, x: rounded(x), y: rounded(y),
        ...(spot.g > 0 ? { pack: spot.g } : {}), ...(mob.creatureType ? { type: mob.creatureType } : {}),
        ...(Number.isFinite(mob.level) ? { level: mob.level } : {}),
        ...(Number.isFinite(mob.displayId) ? { display: mob.displayId } : {}) });
    }
  }
}

const overlay = {
  version: 1,
  sources: {
    classic: {
      label: 'Classic-Referenz',
      source: 'https://www.curseforge.com/wow/addons/forever-dungeon-tools-fdt/files/9416030',
      upstream: 'https://github.com/cmangos/classic-db',
      license: 'GPL-2.0-only',
      release: '1.0.1 (2026-11-03)',
      note: 'Historische Classic-Spawns. Auf Karten mit identischer Blizzard-UiMap-ID projiziert. Positionen und Gruppen können in Forever abweichen.',
      projection: 'Invert the addon’s per-UiMap frame: x=(clone.x-bx)/ax; y=(clone.y-by)/ay. Both coordinates normalized to the top-left of the Blizzard floor image.',
    },
  },
  dungeons,
};

const floors = Object.values(dungeons).flatMap(Object.values);
const markers = floors.flatMap(floor => floor.classic);
assert.equal(Object.keys(dungeons).length, 6);
assert(markers.length >= 900 && markers.every(marker => inFrame(marker.x) && inFrame(marker.y)));
fs.writeFileSync(path.join(folder, 'mob-overlay.json'), `${JSON.stringify(overlay)}\n`, 'utf8');
fs.copyFileSync(path.join(fdt, 'LICENSE'), path.join(folder, 'mob-overlay-LICENSE.txt'));
const sourceNotice = fs.readFileSync(path.join(fdt, 'NOTICE'), 'utf8').trimEnd();
fs.writeFileSync(path.join(folder, 'mob-overlay-NOTICE.txt'), `${sourceNotice}\n\n${classicNotice}\n`, 'utf8');
console.log(JSON.stringify({ classicDungeons: Object.keys(dungeons).length, classicFloors: floors.length,
  classicMarkers: markers.length, rejectedOutOfBounds: rejected.length, rejected,
  referenceBossDelta: diagnoses }, null, 2));
