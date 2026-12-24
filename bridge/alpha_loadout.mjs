// The skills and modules AlphaArk was trained with, read from the pinned upstream source.
import { existsSync, readFileSync } from 'node:fs';

const bundled = new URL('../engines/alpha-ark/', import.meta.url);
const base = existsSync(bundled) ? bundled : new URL('../.local/alpha-ark/', import.meta.url);
const readJson = path => JSON.parse(readFileSync(new URL(path, base), 'utf8'));

export const trainedLoadout = () => readJson('training/econ/versions/v3_1_1/loadout.json');
// The pool file counts skills from 1.
export const trainedSquad = () => Object.fromEntries(readJson('data/pool/diy_pool.json').pool.map(p =>
  [p.charId, { charId: p.charId, skillIndex: p.skill - 1, uniEquipId: p.module }]));
