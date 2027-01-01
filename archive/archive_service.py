"""Internal panel controls and aggregate statistics. No cross-room content."""
import asyncio
import re
import sqlite3
import time
from contextlib import closing

_KINDS = ('image', 'video', 'record', 'file')
_SWITCHES = {'cache_' + k for k in _KINDS} | {'paused'}
_SIZES = {'cache_mib': (0, 16384), 'max_file_mib': (1, 512)}
_REASONS = ('unavailable', 'expired', 'over_limit', 'invalid', 'error')


def _read_room(folder):
    path = folder / 'archive.sqlite3'
    if (folder.resolve(strict=True) != folder or folder.is_junction() or folder.is_symlink()
            or path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        messages = db.execute('SELECT count(*) FROM messages').fetchone()[0]
        last = db.execute('SELECT max(ts) FROM messages').fetchone()[0]
        totals = db.execute("""SELECT kind,count(*),sum(blob IS NOT NULL AND cached_at IS NOT NULL),
            sum(blob IS NOT NULL AND cached_at IS NULL) FROM attachments GROUP BY kind""").fetchall()
        cache, pinned = db.execute("""SELECT coalesce(sum(CASE WHEN pin=0 THEN n ELSE 0 END),0),
            coalesce(sum(CASE WHEN pin=1 THEN n ELSE 0 END),0) FROM (
            SELECT max(size) AS n,max(cached_at IS NULL) AS pin FROM attachments
            WHERE blob IS NOT NULL GROUP BY blob)""").fetchone()
        pending = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cache_pending' AND type='table'").fetchone():
            pending = dict(db.execute("""SELECT kind,count(*) FROM cache_pending p JOIN attachments a
                ON p.attachment=a.id WHERE a.blob IS NULL GROUP BY kind"""))
        return messages, last or 0, totals, cache, pinned, pending


def _inventory(root):
    result = dict(rooms=0, skipped=0, messages=0, last_event=0, cache_bytes=0, pinned_bytes=0,
                  counts={k:dict(indexed=0, cached=0, pinned=0, pending=0) for k in _KINDS})
    if not root.exists():
        return result
    if root.resolve(strict=True) != root:
        raise ValueError
    for folder in root.iterdir():
        if not re.fullmatch('[a-f0-9]{64}', folder.name):
            continue
        try:
            n, t, totals, cache, pinned, pending = _read_room(folder)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            result['skipped'] += 1
            continue
        result['rooms'] += 1
        result['messages'] += n
        result['last_event'] = max(t, result['last_event'])
        result['cache_bytes'] += cache
        result['pinned_bytes'] += pinned
        for k, count, cached, kept in totals:
            if k in _KINDS:
                row = result['counts'][k]
                row['indexed'] += count
                row['cached'] += cached
                row['pinned'] += kept
                row['pending'] += pending.get(k, 0)
    return result


class ArchiveControl:
    def __init__(self, owner):
        self.owner = owner
        self.lock = asyncio.Lock()
        self.inventory_lock = asyncio.Lock()
        self.at = float('-inf')
        self.snapshot = None

    def _config(self):
        cfg = self.owner.cfg
        return dict(**{k: cfg.get(k, k != 'paused') is True for k in _SWITCHES},
                    group_archive=cfg.get('group_archive', True) is True,
                    allow_delegation=cfg.get('allow_delegation') is True,
                    cache_mib=self.owner.quota // 1048576,
                    max_file_mib=self.owner.max_bytes // 1048576)

    async def status(self):
        owner = self.owner
        if owner.closed:
            raise RuntimeError('档案库已停用')
        async with self.inventory_lock:
            if time.monotonic() - self.at >= 2:
                self.snapshot = await asyncio.to_thread(_inventory, owner.store.root)
                self.at = time.monotonic()
            data = self.snapshot
        bridge = await owner.native.probe()
        if owner.closed:
            raise RuntimeError('档案库已重载')
        inbox = owner.inbox
        counts = {k:dict(v, failed=inbox.failed.get(k,0)) for k,v in data['counts'].items()}
        return {**data, 'v':1, 'version':'3.5.0', 'bridge':bridge, 'counts':counts,
                'config':self._config(), 'running':inbox.running,
                'pending':sum(r['pending'] for r in counts.values()),
                'reasons':{k:inbox.stats.get(k,0) for k in _REASONS}}

    async def configure(self, changes):
        # No extension of room access, delegation or message handling from this surface.
        if type(changes) is not dict or not changes:
            raise ValueError('需要明确的缓存选项')
        for key, value in changes.items():
            if key in _SWITCHES and type(value) is bool:
                continue
            if key in _SIZES and type(value) is int and _SIZES[key][0] <= value <= _SIZES[key][1]:
                continue
            raise ValueError('无效的缓存选项')
        return await self._persist(changes)

    async def defaults(self, expected, defaults):
        keys = {'group_archive','allow_delegation'}
        for values in (expected, defaults):
            if type(values) is not dict or set(values)!=keys or not all(
                    type(v) is bool for v in values.values()):
                raise ValueError('需要明确确认两项群默认值')
        return await self._persist(defaults, expected)

    async def _persist(self, changes, expected=None):
        owner = self.owner
        async with self.lock:
            cfg = owner.cfg
            if owner.closed or not callable(getattr(cfg, 'save_config_async', None)):
                raise RuntimeError('档案库设置暂不可写')
            if expected is not None and any(self._config()[k] != value for k,value in expected.items()):
                raise ValueError('默认权限已变化，请刷新再确认')
            old = dict(cfg)
            try:
                if expected is not None:
                    # One small atomic config write. No await with an uncommitted grant.
                    cfg.save_config(dict(changes))
                elif not await cfg.save_config_async(dict(changes)):
                    raise RuntimeError('设置已由其他操作更新')
            except BaseException:
                for key, v in changes.items():
                    if cfg.get(key) == v:
                        if key in old:
                            cfg[key] = old[key]
                        else:
                            cfg.pop(key, None)
                raise
            owner.quota = max(0,int(cfg.get('cache_mib',512))) * 1048576
            owner.max_bytes = min(512,max(1,int(cfg.get('max_file_mib',64)))) * 1048576
            if not owner.closed:
                if changes.get('group_archive') is False:
                    await owner.inbox.prune_defaults()
                if not owner.quota or any(changes.get('cache_'+k) is False for k in _KINDS):
                    await owner.inbox.prune()
                owner.inbox.wake()
                self.at = float('-inf')
        return await self.status()
