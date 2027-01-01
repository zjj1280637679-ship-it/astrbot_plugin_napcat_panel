import { cacheCandidates } from './cache-recovery.mjs';
import { createHash, randomBytes } from 'node:crypto';
import { constants } from 'node:fs';
import { lstat, open, realpath, unlink } from 'node:fs/promises';
import dns from 'node:dns/promises';
import https from 'node:https';
import { isIPv4 } from 'node:net';
import { checkServerIdentity } from 'node:tls';
import path from 'node:path';

class MediaError extends Error {
  constructor(code) { super(code); this.code = code; }
}
function check(ok, code) {
  if (!ok) throw new MediaError(code);
}
function assertSession(guard) {
  let valid = false;
  try { valid = guard() === true; } catch {}
  check(valid, 'session_changed');
}

const types = new Map([
  [5, ['videoElement', 'videoMd5', 'Video']],
  [2, ['picElement', 'md5HexStr', 'Pic']],
  [3, ['fileElement', 'fileMd5', 'File']],
]);
const decimal = x => typeof x === 'string' && /^[1-9]\d{0,19}$/.test(x);
const checksum = x => typeof x === 'string' && /^[\da-f]{32}$/i.test(x) ? x.toLowerCase() : '';

function describe(peer, message, element, limit) {
  const group = peer?.peerUid;
  check(decimal(group) && peer.chatType === 2 && message?.chatType === 2 &&
    String(message.peerUid) === group &&
    [peer.guildId, message.guildId, message.recallTime].every(id => id == null || id === '' || String(id) === '0') &&
    [peer.peerUin, message.peerUin].every(id => id == null || String(id) === '0' || String(id) === group) &&
    decimal(message.msgId) && decimal(element?.elementId) && Array.isArray(message.elements) &&
    message.elements.includes(element) &&
    message.elements.filter(e => e?.elementId === element.elementId).length === 1, 'not_found');
  const [field, md5Key, folder] = types.get(element.elementType) ?? [];
  const media = element[field];
  check(field && media && !element.isFlashPic && !media.isFlashPic, 'unsupported');
  const size = Number(media.fileSize ?? 0);
  const md5 = checksum(media[md5Key]);
  check(Number.isSafeInteger(limit) && limit > 0, 'unavailable');
  check(Number.isSafeInteger(size) && size >= 0 && (size || md5), 'invalid_media');
  check(!media[md5Key] || md5, 'invalid_media');
  check(size <= limit, 'too_large');
  const video = folder === 'Video';
  check(!video || (size > 0 && md5 && !/^0+$/.test(md5)), 'invalid_media');
  return { group, id: message.msgId, elementId: element.elementId, size, md5, folder,
    video, filePath: video && media.filePath, uuid: video && media.fileUuid,
    thumb: checksum(media.thumbMd5), thumbnailSize: Number(media.thumbSize ?? media.thumbFileSize) };
}

// A QQ cache hint and a native download callback must pass exactly the same checks.
function local(p) {
  check(typeof p === 'string' && path.isAbsolute(p) && !/^[\\/]{2}/.test(p) &&
    !p.includes('\0') && !p.slice(path.parse(p).root.length).includes(':') &&
    !p.split(/[\\/]/).includes('..') && path.resolve(p) !== path.parse(p).root, 'invalid_path');
  if (process.platform === 'win32') check(/^[a-z]:[\\/]/i.test(p), 'invalid_path');
  return path.resolve(p);
}
async function directory() {
  const dir = local(process.env.ASTRBOT_ARCHIVE_INBOX);
  const info = await lstat(dir);
  check(info.isDirectory() && !info.isSymbolicLink() && !path.relative(dir, await realpath(dir)), 'invalid_path');
  return dir;
}
async function sourceFile(file, root, uin, folder) {
  const input = local(file);
  check(decimal(uin), 'session_changed');
  const location = path.join(uin, 'nt_qq', 'nt_data', folder);
  const base = local(root);
  const relative = path.relative(path.join(base, location), input);
  check(relative && !path.isAbsolute(relative) && !relative.startsWith('..') &&
    !/(?:^|[\\/])(?:thumb|thumbnail|thumbs)(?:[\\/]|$)/i.test(relative), 'invalid_path');
  let current = base;
  for (const part of path.join(location, relative).split(path.sep).slice(0,-1)) {
    current = path.join(current, part);
    const ancestor = await lstat(current);
    check(ancestor.isDirectory() && !ancestor.isSymbolicLink(), 'invalid_path');
  }
  const info = await lstat(input);
  check(info.isFile() && !info.isSymbolicLink() && info.nlink === 1, 'invalid_path');
  const canonical = await realpath(input);
  check(!path.relative(path.join(await realpath(base), location, relative), canonical), 'invalid_path');
  const handle = await open(canonical, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
  try {
    const stat = await handle.stat();
    check(stat.isFile() && stat.dev === info.dev && stat.ino === info.ino, 'invalid_path');
    return { handle, stat };
  } catch (e) { await handle.close(); throw e; }
}

function extension(bytes, kind) {
  const tag = (i,n) => bytes.toString('latin1',i,i+n);
  let video, image;
  if (tag(4,4) === 'ftyp') {
    const brand = tag(8,4);
    if (/^(avif|avis|heic|heix|mif1|msf1)$/.test(brand)) image = brand.startsWith('avi') ? 'avif' : 'heic';
    else if (/^(isom|iso[2-9]|mp4[12]|avc1|M4V |MSNV|dash|3gp\w|qt  )$/.test(brand)) video = brand === 'qt  ' ? 'mov' : 'mp4';
  } else if (tag(0,4) === 'RIFF' && tag(8,4) === 'AVI ') video = 'avi';
  else if (tag(0,4) === '\x1aE\xdf\xa3') video = tag(0,256).includes('webm') ? 'webm' : 'mkv';
  else if (tag(0,4) === 'FLV\x01') video = 'flv';
  else if (tag(0,3) === '\xff\xd8\xff') image = 'jpg';
  else if (tag(0,8) === '\x89PNG\r\n\x1a\n') image = 'png';
  else if (/^GIF8[79]a$/.test(tag(0,6))) image = 'gif';
  else if (tag(0,4) === 'RIFF' && tag(8,4) === 'WEBP') image = 'webp';
  else if (tag(0,2) === 'BM') image = 'bmp';
  check((kind !== 'Video' || video) && (kind !== 'Pic' || image), 'invalid_media');
  return video || image || (tag(0,5) === '%PDF-' ? 'pdf' : 'bin');
}

async function bounded(task, ms) {
  let timer;
  try {
    return await Promise.race([task,new Promise((_, reject) => {
      timer = setTimeout(() => reject(new MediaError('timeout')), ms);
    })]);
  } finally { clearTimeout(timer); }
}

// QQNT has separate automatic and history/manual policies. Subscribe before
// starting the download. Share only the path lookup, never another call's copy.
const inFlight = new WeakMap();
const zero = x => x === 0 || x === '0';
async function historyDownload(core, { group, id, elementId, size }, uin) {
  const events = core.eventWrapper;
  const owner = core.context?.session ?? events;
  let jobs = inFlight.get(owner);
  if (!jobs) inFlight.set(owner, jobs = new Map());
  const key = [uin, group, id, elementId].join('/');
  if (jobs.has(key)) return jobs.get(key);

  // QQNT can deliver the completion before the service ACK. Filter failures by
  // identity too, then evaluate status so a real failure does not become a timeout.
  const agrees = (x, expected) => !x || zero(x) || String(x) === expected;
  const matches = d => String(d?.msgId) === id && String(d?.msgElementId) === elementId &&
    agrees(d.peerUid,group) && agrees(d.commonFileInfo?.peerUid,group) &&
    agrees(d.commonFileInfo?.msgId,id) && agrees(d.commonFileInfo?.elemId,elementId) &&
    [d.chatType,d.commonFileInfo?.chatType].every(x => x == null || zero(x) || String(x) === '2') &&
    (d.thumbSize == null || zero(d.thumbSize));
  const timeout = 30000;
  const pending = (async () => {
    const [ack, d] = await bounded(events.callNormalEventV2(
      'NodeIKernelMsgService/downloadRichMedia',
      'NodeIKernelMsgListener/onRichMediaDownloadComplete',
      [{ fileModelId:'0', downSourceType:3, downloadSourceType:3, triggerType:0,
        msgId:id, chatType:2, peerUid:group, elementId, thumbSize:0, downloadType:1, filePath:'' }],
      () => true, matches, 1, timeout
    ), timeout + 100);
    check((ack?.result == null || zero(ack.result)) && matches(d), 'download_failed');
    const status = d.trasferStatus ?? d.transferStatus;
    if (!zero(d.fileErrCode) || (d.fileSrvErrCode != null && !zero(d.fileSrvErrCode)) ||
        (status != null && String(status) !== '4')) {
      // This callback has settled. A later ordinary download is safe to try.
      throw Object.assign(new MediaError('download_failed'), {completed:true});
    }
    check(d.fileDownType == null || String(d.fileDownType) === '1', 'download_failed');
    // A verified successful QQNT callback can carry totalSize="0".
    check(!d.totalSize || zero(d.totalSize) || String(d.totalSize) === String(size), 'size_mismatch');
    return d.filePath;
  })().catch(e => {
    if (e instanceof MediaError) throw e;
    throw new MediaError(/超时|timeout|timed out/i.test(e?.message) ? 'timeout' : 'download_failed');
  }).finally(() => jobs.delete(key));
  jobs.set(key, pending);
  return pending;
}

async function download(api, data, ms) {
  check(typeof api?.downloadMedia === 'function', 'unsupported');
  try {
    // No sourcePath or thumbPath, no force deletion. QQ resolves msgId + elementId.
    const file = await bounded(api.downloadMedia(data.id, 2, data.group, data.elementId, '', '', ms, false), ms);
    check(file, 'download_failed');
    return file;
  } catch (e) {
    if (/超时|timeout|timed out/i.test(e?.message)) throw new MediaError('timeout');
    if (/文件已过期|视频已过期|file (?:has )?expired/i.test(e?.message)) throw new MediaError('expired');
    throw new MediaError('download_failed');
  }
}

async function* cache(file, base, uin, data, limit) {
  const { handle, stat } = await sourceFile(file, base, uin, data.folder);
  try {
    check(stat.size <= limit, 'too_large');
    check(stat.size > 0 && (!data.size || data.size === stat.size), 'size_mismatch');
    check(data.md5 || stat.size !== data.thumbnailSize, 'invalid_media');
    const buffer = Buffer.allocUnsafe(Math.min(stat.size, 256 * 1024));
    for (let pos = 0; pos < stat.size;) {
      const { bytesRead } = await handle.read(buffer, 0, Math.min(buffer.length, stat.size-pos), pos);
      check(bytesRead > 0, 'size_mismatch');
      yield buffer.subarray(0, bytesRead);
      pos += bytesRead;
    }
    const after = await handle.stat();
    check(after.size === stat.size && after.mtimeMs === stat.mtimeMs, 'size_mismatch');
  } finally { await handle.close(); }
}

// FileApi routes non-group UUIDs to the private video API. Read only FileId field 4.
function groupVideoId(uuid) {
  if (typeof uuid !== 'string' || !/^[a-zA-Z0-9_+/-]{1,2048}={0,2}$/.test(uuid)) return false;
  const bytes = Buffer.from(uuid, 'base64url');
  let i = 0, appid;
  function number() {
    let n = 0;
    for (let k = 0; i < bytes.length && k < 10; ++k) {
      const b = bytes[i++];
      n += (b & 127) * 128 ** k;
      if (b < 128) return n;
    }
    return -1;
  }
  while (i < bytes.length) {
    const tag = number();
    if (tag < 8 || tag > 0xffffffff) return false;
    if ((tag >>> 3) === 4) {
      if (tag !== 32 || appid != null) return false;
      appid = number();
    } else if ((tag & 7) === 0) {
      if (number() < 0) return false;
    } else if ((tag & 7) === 2) {
      const n = number();
      if (n < 0 || n > bytes.length-i) return false;
      i += n;
    } else if ((tag & 7) === 1 || (tag & 7) === 5) i += (tag & 7) === 1 ? 8 : 4;
    else return false;
  }
  return appid === 1415 && i === bytes.length;
}

// Exact QQ media hosts only. Never forward cookies, follow redirects or use an IP from a URL.
const QQ_MEDIA = new Set(['multimedia.nt.qq.com.cn', 'multimedia.nt.qq.com', 'grouptalk.c2c.qq.com']);
function videoUrl(raw) {
  if (typeof raw !== 'string' || raw.length > 8192 || !/^https:\/\/[a-z0-9.-]+(?::443)?\//i.test(raw) ||
      /[\x00-\x20\\#\x7f]/.test(raw)) return;
  let u;
  try { u = new URL(raw); } catch { return; }
  if (!QQ_MEDIA.has(u.hostname) || u.protocol !== 'https:' || u.port || u.username || u.password) return;
  if (u.searchParams.getAll('appid').some(x => x !== '1415')) return;
  return u;
}
function publicIPv4(address) {
  if (!isIPv4(address)) return false;
  const [a,b,c] = address.split('.').map(Number);
  return a > 0 && a < 224 && a !== 10 && a !== 127 &&
    !(a === 100 && b >= 64 && b <= 127) && !(a === 169 && b === 254) &&
    !(a === 172 && b >= 16 && b <= 31) && !(a === 192 && (b === 0 || b === 168 || b === 88 && c === 99)) &&
    !(a === 198 && (b === 18 || b === 19 || b === 51 && c === 100)) && !(a === 203 && b === 0 && c === 113);
}
async function* remote(url, data, guard, budget) {
  const started = performance.now();
  assertSession(guard);
  const host = url.hostname;
  let address;
  try {
    ({address} = await bounded(dns.lookup(host, { family:4 }), Math.min(2500, budget)));
  } catch (e) {
    // QQ's embedded runtime can stall in OS lookup. Only on timeout, ask the
    // system-configured DNS resolver asynchronously for the same QQ hostname.
    // An explicit denial or a non-public address is never retried here.
    const left = budget - (performance.now() - started);
    if (e?.code !== 'timeout' || left < 500) throw e;
    assertSession(guard);
    const entries = await bounded(dns.resolve4(host), Math.min(5500, left));
    check(entries.length && entries.every(publicIPv4), 'download_failed');
    address = entries[0];
  }
  check(publicIPv4(address), 'download_failed');
  assertSession(guard);
  // Bind the TCP target to the checked address and TLS identity to the approved host.
  const abort = new AbortController();
  let request, response;
  const timer = setTimeout(() => {
    abort.abort();
    response?.destroy();
    request?.destroy();
  }, Math.min(24000, budget - (performance.now()-started)));
  try {
    response = await new Promise((resolve, reject) => {
      // Some embedded HTTP implementations don't emit 'error' on abort.
      abort.signal.addEventListener('abort', () => reject(new MediaError('timeout')), {once:true});
      request = https.get({
        hostname:address, port:443, servername:host, agent:false, rejectUnauthorized:true,
        checkServerIdentity:(_name, cert) => checkServerIdentity(host, cert),
        headers:{ Host:host, 'Accept-Encoding':'identity' },
        path:url.pathname + url.search, signal:abort.signal,
      }, res => {
        if (abort.signal.aborted) res.destroy();
        else resolve(res);
      });
      request.once('error',reject);
    });
    check(response.statusCode === 200 && (response.headers['content-encoding'] ?? 'identity') === 'identity', 'download_failed');
    const length = response.headers['content-length'];
    check(length == null || String(data.size) === length, 'size_mismatch');
    yield* response;
    check(!abort.signal.aborted, 'timeout');
    check(response.complete, 'download_failed');
  } catch (e) {
    if (e instanceof MediaError) throw e;
    throw new MediaError(abort.signal.aborted ? 'timeout' : 'download_failed');
  } finally {
    clearTimeout(timer);
    response?.destroy();
    request?.destroy();
  }
}

async function deliver(chunks, data, inbox, limit, guard) {
  let dst, created, complete = false, size = 0, name, prefix;
  try {
    const hash = createHash('md5'); // QQ media checksum, not an authorization credential.
    for await (let chunk of chunks) {
      assertSession(guard);
      size += chunk.length;
      check(size <= limit, 'too_large');
      check(!data.size || size <= data.size, 'size_mismatch');
      hash.update(chunk);
      if (!dst) {
        if (prefix) chunk = Buffer.concat([prefix, chunk]);
        if (size < Math.min(16, data.size || 1)) { prefix = Buffer.from(chunk); continue; }
        name = randomBytes(16).toString('hex') + '.' + extension(chunk, data.folder);
        check(await directory() === inbox, 'invalid_path');
        assertSession(guard);
        created = path.join(inbox, name);
        dst = await open(created, 'wx', 0o600);
      }
      await dst.writeFile(chunk);
    }
    check(dst && size && (!data.size || size === data.size), 'size_mismatch');
    const md5 = hash.digest('hex');
    check(!data.thumb || data.thumb !== md5, 'invalid_media');
    check(!data.md5 || md5 === data.md5, 'checksum_mismatch');
    check((await dst.stat()).size === size, 'size_mismatch');
    await dst.close();
    check(await directory() === inbox, 'invalid_path');
    assertSession(guard);
    complete = true;
    return { path:created, size, name };
  } finally {
    if (!complete && dst) {
      await dst.close().catch(() => {});
      await unlink(created).catch(() => {});
    }
  }
}

export async function fetchOriginal(core, { peer, message, element, limit, guard }) {
  try {
    assertSession(guard);
    const started = performance.now();
    const data = describe(peer, message, element, limit);
    const uin = String(core?.selfInfo?.uin);
    const base = core.dataPath, api = core.apis?.FileApi;
    const inbox = await directory();
    const localCopy = file => deliver(cache(file, base, uin, data, limit), data, inbox, limit, guard);
    async function fromCache() {
      const tryPath = async file => {
        assertSession(guard);
        try { return await localCopy(file); }
        catch (e) { if (e?.code === 'session_changed') throw e; }
      };
      if (data.filePath) {
        const copy = await tryPath(data.filePath);
        if (copy) return copy;
      }
      if (data.video) {
        try {
          for await (const file of cacheCandidates(base, uin, data, guard)) {
            if (file === data.filePath) continue;
            const copy = await tryPath(file);
            if (copy) return copy;
          }
        } catch (e) { if (e?.code === 'session_changed') throw new MediaError(e.code); }
      }
    }
    const cached = await fromCache();
    if (cached) return cached;
    assertSession(guard);

    const target = { chatType:2, peerUid:data.group, guildId:'0' };
    const attempts = [];
    if (data.video) {
      const session = core.context?.session;
      if (typeof session?.getRichMediaService === 'function') attempts.push(async () => {
        const reply = await session.getRichMediaService().getVideoPlayUrlV2(
          target, data.id, data.elementId, 0, {downSourceType:1, triggerType:0});
        return zero(reply?.result) ? reply.urlResult?.domainUrl : [];
      });
      if (typeof api?.getVideoUrl === 'function') attempts.push(
        () => api.getVideoUrl(target, data.id, data.elementId));
      if (typeof api?.getVideoUrlPacket === 'function' && groupVideoId(data.uuid)) {
        attempts.push(async () => [{url:await api.getVideoUrlPacket(data.group,data.uuid,4000)}]);
      }
    }
    const history = data.video && typeof core.eventWrapper?.callNormalEventV2 === 'function';
    let failure;
    try {
      const file = history
        ? await historyDownload(core, data, uin)
        : await download(api, data, attempts.length ? 20000 : 60000);
      assertSession(guard);
      if (!file) {
        const restored = await fromCache();
        if (restored) return restored;
        throw new MediaError('download_failed');
      }
      return await localCopy(file);
    } catch (e) {
      assertSession(guard);
      if (['session_changed','expired','too_large'].includes(e?.code)) throw e;
      failure = e instanceof MediaError ? e : new MediaError('download_failed');
    }
    const tryOrdinary = history && failure.completed && typeof api?.downloadMedia === 'function';
    // Keep enough time for the caller to validate and consume the copy.
    const used = new Set();
    const remaining = () => 68500 - (performance.now() - started);
    for (const resolve of attempts) {
      assertSession(guard);
      if (remaining() < 1000) break;
      try {
        const candidates = await bounded(resolve(), Math.min(9000, remaining()));
        assertSession(guard);
        if (!Array.isArray(candidates)) continue;
        let tries = 0;
        for (const candidate of candidates.slice(0, 4)) {
          const url = videoUrl(candidate?.url);
          if (tries >= 2 || remaining() < 1000) break;
          if (!url || used.has(url.href)) continue;
          tries++;
          used.add(url.href);
          try {
            return await deliver(remote(url,data,guard,remaining()),data,inbox,limit,guard);
          } catch (e) {
            assertSession(guard);
            if (e?.code === 'session_changed') throw e;
            if (e instanceof MediaError) failure=e;
          }
        }
      } catch (e) {
        if (e?.code === 'session_changed') throw e;
        if (e instanceof MediaError) failure=e;
      }
    }
    assertSession(guard);
    // Preserve the pre-0.1.1 route after a definite negative history callback.
    // Never start another native download on an unresolved or timed-out one.
    if (tryOrdinary && remaining() > 1000) {
      try {
        const file = await download(api, data, Math.min(remaining(), 15000));
        assertSession(guard);
        return await localCopy(file);
      } catch (e) {
        assertSession(guard);
        if (e?.code !== 'download_failed') throw e;
      }
    }
    throw failure;
  } catch (e) {
    if (e instanceof MediaError) throw e;
    throw new MediaError('unavailable');
  }
}
