import { lstat, opendir, realpath } from 'node:fs/promises';
import path from 'node:path';

const decimal = value => typeof value === 'string' && /^[1-9]\d{0,19}$/.test(value);
const extensions = ['.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm', '.flv', '.3gp', ''];
const MAX_ENTRIES = 128, MAX_MONTHS = 36, MAX_CANDIDATES = 4;

function session(guard) {
  try { if (guard() === true) return; } catch {}
  throw Object.assign(new Error('session_changed'), { code: 'session_changed' });
}

function localBase(base) {
  if (typeof base !== 'string' || !path.isAbsolute(base) || /^[\\/]{2}/.test(base) ||
      base.includes('\0') || base.split(/[\\/]/).includes('..') ||
      (process.platform === 'win32' && !/^[a-z]:[\\/]/i.test(base))) return false;
  const root = path.parse(base).root;
  return path.resolve(base) !== root && !base.slice(root.length).includes(':');
}

async function directory(dir, guard) {
  session(guard);
  const info = await lstat(dir).catch(() => null);
  if (!info?.isDirectory() || info.isSymbolicLink()) return false;
  const actual = await realpath(dir).catch(() => null);
  return actual !== null && !path.relative(dir, actual);
}

// Enumerate only the first level for month names. Never list the contents of Ori.
async function months(root, guard) {
  session(guard);
  const dir = await opendir(root, { bufferSize: 16 }).catch(() => null);
  if (!dir) return [];
  const names = [];
  try {
    for (let i = 0; i < MAX_ENTRIES; i++) {
      session(guard);
      const entry = await dir.read().catch(() => null);
      if (!entry) break;
      if (entry.isDirectory() && !entry.isSymbolicLink() &&
          /^20\d\d-(0[1-9]|1[012])$/.test(entry.name)) names.push(entry.name);
    }
  } finally { await dir.close().catch(() => {}); }
  return names.sort().reverse().slice(0, MAX_MONTHS);
}

// Call only with describe()'s validated group message. This is a path prefilter.
// Each result MUST go through localCopy (sourceFile, size, magic and body MD5).
export async function* cacheCandidates(base, uin, data, guard) {
  session(guard);
  if (!decimal(uin) || !decimal(data?.group) || !decimal(data.id) || !decimal(data.elementId) ||
      data.video !== true || data.folder !== 'Video' || !Number.isSafeInteger(data.size) ||
      data.size <= 0 || typeof data.md5 !== 'string' || !/^[a-f0-9]{32}$/i.test(data.md5) ||
      /^0+$/.test(data.md5) || !localBase(base)) return;
  const md5 = data.md5.toLowerCase(), size = data.size;
  if (typeof data.thumb === 'string' && data.thumb.toLowerCase() === md5) return;

  let root = path.resolve(base);
  if (!await directory(root, guard)) return;
  for (const segment of [uin, 'nt_qq', 'nt_data', 'Video']) {
    root = path.join(root, segment);
    if (!await directory(root, guard)) return;
  }
  let count = 0;
  for (const month of ['', ...await months(root, guard)]) {
    const parent = path.join(root, month);
    if (month && !await directory(parent, guard)) continue;
    for (const dir of [path.join(parent, 'Ori'), parent]) {
      if (!await directory(dir, guard)) continue;
      for (const ext of extensions) {
        session(guard);
        const file = path.join(dir, md5 + ext);
        const info = await lstat(file).catch(() => null);
        if (!info?.isFile() || info.isSymbolicLink() || info.nlink !== 1 || info.size !== size) continue;
        const actual = await realpath(file).catch(() => null);
        if (!actual || path.relative(file, actual)) continue;
        session(guard);
        yield file;
        session(guard);
        if (++count >= MAX_CANDIDATES) return;
      }
    }
  }
  session(guard);
}
