// Export the engine's catalogue (server/data.js getData(), `--version act3autochess@V3_1_2`) for the Python harness: assets/static/data/catalog-newsim.json.
// The Python side (harness/catalog.py) ports the GameData accessors it needs on top of this; the derived lists whose
// order matters (gd.bondIds, gd.bandIds()) and the mode constants are exported as the engine computes them.
// assets/static is the ArkHarness-static submodule. Commit a new catalogue there.
//
//   node tools/export_catalog.mjs [engine-root] [--version act3autochess@V3_1_2]
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { writeFileSync, mkdirSync } from 'node:fs';
import { createHash } from 'node:crypto';

const root = resolve(process.argv[2] || process.env.ARK_ENGINE || 'E:/ArkHarness-engine/sp-label');
const imp = (p) => import(pathToFileURL(`${root}/${p}`).href);
const version = process.argv.indexOf('--version');
if (version < 0) process.argv.push('--version', process.env.ARK_ENGINE_VERSION || 'act3autochess@V3_1_2');
await imp('tools/versions/runtime.mjs');
const { getData } = await imp('server/data.js');
const { GameData } = await imp('server/match/gamedata.js');
const { DEFAULT_VERSION } = await imp('shared/versions.js');

const data = getData({ log: { warn() {}, error() {}, info() {} } });
const modeId = 'mode_single_20';
const gd = new GameData(data, modeId);
const raw = Object.fromEntries(Object.entries(data).filter(([k]) => k !== 'backups'));
const newsim = data.config.version?.id === 'act3autochess@V3_1_2';
const keys = (table) => Object.keys(raw[table] || {}).sort();
const pieces = [...new Set(keys('chess').map((id) => gd.baseIdOf(id)))].sort();
const pieceKeys = [...new Set([...pieces, ...keys('items'), ...keys('tokens')])];
const vocab = [DEFAULT_VERSION, pieceKeys, keys('enemies'), keys('bands').slice(0, newsim ? 61 : 40),
  keys('bonds'), keys('bosses'), 'obs3'];
const hash = (payload) => createHash('sha256').update(JSON.stringify(payload)).digest('hex').slice(0, 12);
const vocabHash = hash(vocab);
const dataId = `${DEFAULT_VERSION}-${vocabHash}`;
const upperDataId = `${DEFAULT_VERSION}-${hash([...vocab, 'v8'])}`;
if (newsim && (dataId !== 'act2autochess-d87e59f85a0b' || upperDataId !== 'act2autochess-5a8178dd043f')) {
  throw new Error(`V3_1_2 vocab mismatch: ${dataId}, ${upperDataId}`);
}
const out = {
  defaultVersion: DEFAULT_VERSION, modeId,
  derived: {
    bondIds: gd.bondIds, bandIds: gd.bandIds(), modeInactiveBonds: [...gd.modeInactiveBonds],
    regulationBondDraw: gd.regulationBondDraw, isSolo: gd.isSolo, difficulty: gd.difficulty,
    lastRound: gd.lastRound, bossRound: gd.bossRound, hiddenRound: gd.hiddenRound, maxShopLevel: gd.maxShopLevel,
    benchSize: gd.benchSize, tempSize: gd.tempSize, deployCap: gd.deployCap, defaultStartLp: gd.defaultStartLp,
    spRounds: gd.spRounds(), vocabHash, dataId, ...(newsim ? { upperDataId } : {}),
  },
  raw,
};
mkdirSync(new URL('../assets/static/data/', import.meta.url), { recursive: true });
const name = newsim ? 'catalog-newsim.json' : 'catalog.json';
const file = new URL(`../assets/static/data/${name}`, import.meta.url);
writeFileSync(file, JSON.stringify(out));
console.log(`wrote assets/static/data/${name}; dataId ${dataId}${newsim ? `; upper dataId ${upperDataId}` : ''}`);
