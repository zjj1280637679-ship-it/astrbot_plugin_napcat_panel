import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { link, mkdir, mkdtemp, readFile, readdir, rm, symlink, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { cacheCandidates } from './cache-recovery.mjs';
import { fetchOriginal } from './origin.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const bytes = Buffer.from('000000186674797069736f6d0000020069736f6d6d703432', 'hex');
const hash = b => createHash('md5').update(b).digest('hex');
const data = { group: '11', id: '22', elementId: '33', folder: 'Video', video: true,
  size: bytes.length, md5: hash(bytes), thumb: hash('preview') };
const uin = '123', name = data.md5 + '.mp4', guard = () => true;

async function fixture(t) {
  const base = await mkdtemp(path.join(here, '.fixture-'));
  t.after(async () => {
    assert.equal(path.dirname(base), here);
    await rm(base, { recursive: true, force: true });
  });
  const video = (account = uin) => path.join(base, account, 'nt_qq', 'nt_data', 'Video');
  async function put(file, b = bytes) {
    await mkdir(path.dirname(file), { recursive: true });
    await writeFile(file, b);
    return file;
  }
  async function list(overrides, account = uin, root = base) {
    const paths = [];
    for await (const file of cacheCandidates(root, account, { ...data, ...overrides }, guard)) paths.push(file);
    return paths;
  }
  return { base, root: video(), video, put, list };
}

test('only exact target video paths in the active account, never message-supplied paths', async t => {
  const { root, video, put, list } = await fixture(t);
  const other = await put(path.join(video('456'), '2026-12', 'Ori', name));
  for (const dir of ['Thumb', '2026-12/Thumb', '2026-12/Ori/Thumb', '2026-13/Ori', 'backup']) {
    await put(path.join(root, dir, name));
  }
  for (const file of [data.thumb + '.mp4', data.md5 + '_0.png', name + '.tmp', 'movie.mp4']) {
    await put(path.join(root, '2026-12', 'Ori', file));
  }
  const hints = { filePath: other, fileName: '../../456/nt_qq/nt_data/Video/2026-12/Ori/' + name };
  assert.deepEqual(await list(hints), []);
  const first = await put(path.join(root, '2026-12', 'Ori', name));
  const second = await put(path.join(root, '2026-11', data.md5 + '.mov'));
  assert.deepEqual(await list(hints), [first, second]);
  assert.deepEqual(await readFile(first), bytes);
});

test('rejects incomplete identity, invalid checksums, size mismatches and unsafe roots', async t => {
  const { base, root, put, list } = await fixture(t);
  await put(path.join(root, 'Ori', name));
  assert.equal((await list()).length, 1);
  for (const item of [{ group: '' }, { id: '0' }, { elementId: '../1' }, { video: false },
    { folder: 'Pic' }, { md5: '' }, { md5: '0'.repeat(32) }, { md5: '../' + data.md5 },
    { thumb: data.md5.toUpperCase() }, { size: 0 }, { size: '24' }, { size: bytes.length + 1 }]) {
    assert.deepEqual(await list(item), []);
  }
  assert.deepEqual(await list({}, '../123'), []);
  assert.deepEqual(await list({}, uin, base + '/x/..'), []);
  assert.deepEqual(await list({}, uin, '.'), []);
});

test('ignores directory junctions and multiply linked files', async t => {
  const { base, root, put, list } = await fixture(t);
  const outside = await put(path.join(base, 'other', name));
  await mkdir(root, { recursive: true });
  await symlink(path.dirname(outside), path.join(root, 'Ori'), 'junction');
  await symlink(path.dirname(outside), path.join(root, '2026-12'), 'junction');
  assert.deepEqual(await list(), []);
  await link(outside, path.join(root, name));
  assert.deepEqual(await list(), []);
});

test('limits candidate count and stops after a session change', async t => {
  const { base, root, put, list } = await fixture(t);
  for (let n = 1; n <= 6; n++) await put(path.join(root, '2026-0' + n, 'Ori', name));
  assert.equal((await list()).length, 4);
  let valid = true;
  const it = cacheCandidates(base, uin, data, () => valid);
  assert.equal((await it.next()).done, false);
  valid = false;
  await assert.rejects(it.next(), { code: 'session_changed' });
  await assert.rejects(cacheCandidates(base, uin, data, () => { throw new Error(); }).next(),
    { code: 'session_changed' });
});

test('does not descend into the 37th month or follow a linked account', async t => {
  const { base, root, put, list } = await fixture(t);
  await put(path.join(root, '2023-12', 'Ori', name));
  for (let year = 2024; year <= 2026; year++) {
    for (let month = 1; month <= 12; month++) {
      await mkdir(path.join(root, year + '-' + String(month).padStart(2, '0')));
    }
  }
  assert.deepEqual(await list(), []);
  const last = await put(path.join(root, '2024-01', 'Ori', name));
  assert.deepEqual(await list(), [last]);
  await symlink(path.join(base, uin), path.join(base, '456'), 'junction');
  assert.deepEqual(await list({}, '456'), []);
});

test('origin rejects a same-size impostor and a disguised image, then delivers valid bytes', async t => {
  const { base, root, put, list } = await fixture(t);
  const inbox = path.join(base, 'inbox');
  await mkdir(inbox);
  const previous = process.env.ASTRBOT_ARCHIVE_INBOX;
  process.env.ASTRBOT_ARCHIVE_INBOX = inbox;
  t.after(() => {
    if (previous === undefined) delete process.env.ASTRBOT_ARCHIVE_INBOX;
    else process.env.ASTRBOT_ARCHIVE_INBOX = previous;
  });
  async function copy(content, md5) {
    await put(path.join(root, '2026-12', 'Ori', md5 + '.mp4'), content);
    const [filePath] = await list({ md5 });
    assert.ok(filePath);
    const peer = { chatType: 2, peerUid: data.group };
    const element = { elementType: 5, elementId: data.elementId, videoElement: {
      fileSize: String(content.length), videoMd5: md5, thumbMd5: data.thumb, filePath,
    } };
    const message = { ...peer, msgId: data.id, elements: [element] };
    const core = { dataPath: base, selfInfo: { uin }, apis: { FileApi: { downloadMedia: async () => filePath } } };
    return fetchOriginal(core, { peer, message, element, guard, limit: 1024 });
  }
  const corrupt = Buffer.from(bytes);
  corrupt[corrupt.length - 1] ^= 1;
  await assert.rejects(copy(corrupt, data.md5), { code: 'checksum_mismatch' });
  const fake = Buffer.alloc(bytes.length);
  fake.set([0xff, 0xd8, 0xff]);
  await assert.rejects(copy(fake, hash(fake)), { code: 'invalid_media' });
  assert.deepEqual(await readdir(inbox), []);
  const result = await copy(bytes, data.md5);
  assert.deepEqual(await readFile(result.path), bytes);
  assert.equal(result.size, bytes.length);
});
