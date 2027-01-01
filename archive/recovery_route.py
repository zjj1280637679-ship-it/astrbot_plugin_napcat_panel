"""Rebind a pending item to the same live QQ connection. No synthetic chat is dispatched."""
import asyncio
import contextvars
import hashlib
import json
import re
from datetime import datetime
from types import SimpleNamespace

from . import NAME, qq, roaming
from .store import _bind_sequence

_LEGACY = 'astrbot_plugin_qq_archive'


def route_for(event, scope):
    if not scope or qq.scope_of(event) != scope:
        return None
    room = qq._room(event)
    # Persist just the trusted address. Never persist the event, client, URL or media path.
    return dict(room._asdict(), session=str(getattr(getattr(event, 'session', None),
                                                  'session_id', room.peer)))


def _binding(scope, route):
    if not isinstance(route, dict) or set(route) != {'platform', 'bot', 'kind', 'peer', 'session'}:
        raise PermissionError
    room = qq._Room(*(route[k] for k in qq._Room._fields))
    if (not all(isinstance(x, str) for x in route.values())
            or not room.platform.strip() or ':' in room.platform or room.kind not in ('group', 'private')
            or not all(re.fullmatch(r'[1-9]\d{0,18}', n, re.ASCII) for n in (room.peer, room.bot))
            or hashlib.sha256(json.dumps(room).encode()).hexdigest() != scope):
        raise PermissionError
    suffix = route['session']
    if suffix != room.peer and not (room.kind == 'group' and
            re.fullmatch(r'[1-9][0-9]{0,18}_' + room.peer, suffix)):
        raise PermissionError
    return room


def enabled_plugins(owner, umo):
    cfg = owner.context.get_config(umo=umo)
    if not isinstance(cfg, dict):
        return []
    # An explicit opt-out on a migrated profile still takes precedence.
    disabled = cfg.get('disabled_plugins') or ()
    if not isinstance(disabled, (tuple, list, set)) or NAME in disabled or _LEGACY in disabled:
        return []
    enabled = cfg.get('plugin_set', ['*'])
    return enabled if isinstance(enabled, list) else []


def permitted(owner, event):
    umo = getattr(event, 'unified_msg_origin', None)
    if not umo:
        room = qq._room(event)
        session = getattr(getattr(event, 'session', None), 'session_id', room.peer)
        category = 'GroupMessage' if room.kind == 'group' else 'FriendMessage'
        umo = f'{room.platform}:{category}:{session}'
    # An in-flight tool may retain the old request snapshot after profile changes.
    active = contextvars.Context().run(enabled_plugins, owner, umo)
    return '*' in active or NAME in active


class _Receipt:
    """A read-only attachment lookup context. No send(), pipeline or model access."""

    def __init__(self, owner, room, session, info, client, ws):
        self.owner, self.room, self.bot, self.ws = owner, room, client, ws
        self.type = SimpleNamespace(value='GroupMessage' if room.kind == 'group' else 'FriendMessage')
        self.unified_msg_origin = f'{room.platform}:{self.type.value}:{session}'
        self.sender = qq._id(info['sender'])
        self.message_obj = SimpleNamespace(message_id=qq._id(info['mid'], message=True), raw_message=None)

    def live(self):
        platform = self.owner.context.get_platform_inst(self.room.platform)
        return (not self.owner.closed and getattr(platform, 'bot', None) is self.bot
                and self.bot._wsr_api_clients.get(self.room.bot) is self.ws)

    @property
    def plugins_name(self):
        # QQArchive.check calls this again before committing a download.
        if not self.live():
            return []
        return enabled_plugins(self.owner, self.unified_msg_origin)

    def get_platform_name(self): return 'aiocqhttp'
    def get_platform_id(self): return self.room.platform
    def get_self_id(self): return self.room.bot
    def get_sender_id(self): return self.sender
    def get_message_type(self): return self.type
    def get_group_id(self): return self.room.peer if self.room.kind == 'group' else ''

    async def read(self, action, **params):
        if not self.live():
            raise LookupError
        result = await qq._call(self, self.room, action, **params)
        if not self.live():
            raise LookupError
        return result


def _link_existing(store, scope, info, msg):
    # Never inject neighbouring history, overwrite message text or resurrect a deletion.
    with store._db(scope, True) as (db, _):
        row = db.execute("""SELECT m.seq FROM attachments a JOIN messages m ON m.seq=a.parent
            JOIN qq_seq q ON q.parent=m.seq WHERE a.id=? AND a.pos=? AND m.mid=? AND
            m.ts=? AND m.sender=? AND q.real_seq=? AND a.kind=? AND a.name=?""",
            (info['id'], info['index'], info['mid'], msg['ts'], msg['sender'],
             msg['real_seq'], info['kind'], info['name'])).fetchone()
        if row is None:
            raise PermissionError
        _bind_sequence(db, row[0], msg)


async def _native(owner, event, scope, info):
    """NapCat's short ID table is volatile. Resolve only this exact original by group sequence."""
    seq = info.get('real_seq')
    if (not seq or not event.get_group_id() or info['kind']=='record'
            or not owner.native.available() or not 0 < int(seq) < 0xffffffff):
        return None
    ids = dict(self_id=event.room.bot, group_id=event.room.peer)
    day = datetime.fromtimestamp(info['ts'], roaming._ZONE).date().isoformat()
    out = await owner.native.request('/search', dict(
        **ids, date=day, kind='all', limit=1, before_seq=str(int(seq)+1), sender_id=event.sender))
    if not event.live() or not out.get('ok') or not out.get('items'):
        return None
    if any(out.get(k)!=v for k,v in ids.items()) or len(out['items'])!=1:
        raise PermissionError
    msg = roaming._message(out['items'][0], day, ids)
    if msg['real_seq'] != seq:
        return None
    if (msg['ts'] != info['ts'] or msg['sender'] != event.sender
            or info['index'] >= len(msg['attachments'])):
        raise PermissionError
    att = msg['attachments'][info['index']]
    if att['kind'] != info['kind'] or att['name'] != info['name']:
        raise PermissionError
    # Identity only, no OneBot media fields. Download uses the verified native reference.
    event.message_obj.raw_message = dict(**ids, message_type='group', user_id=msg['sender'],
                                         message_id=info['mid'], time=msg['ts'], message=[])
    owner.check(event, scope)
    await asyncio.to_thread(_link_existing, owner.store, scope, info, msg)
    owner.check(event, scope)
    return event


async def resume_event(owner, scope, route, info):
    """None means retry when connected. A definite scope or permission conflict is terminal."""
    room = _binding(scope, route)
    lookup = getattr(owner.context, 'get_platform_inst', None)
    platform = lookup(room.platform) if lookup else None
    if not platform or owner.closed:
        return None
    meta = platform.meta()
    if meta.id != room.platform or meta.name != 'aiocqhttp':
        raise PermissionError
    client = getattr(platform, 'bot', None)
    ws = getattr(client, '_wsr_api_clients', {}).get(room.bot)
    if ws is None:
        return None
    event = _Receipt(owner, room, route['session'], info, client, ws)
    enabled = event.plugins_name
    if ('*' not in enabled and NAME not in enabled) or owner.modes.get(scope,
            owner.cfg.get('group_archive', True) and room.kind=='group') == 0:
        raise PermissionError
    try:
        async with asyncio.timeout(18):
            if str((await event.read('get_login_info')).get('user_id')) != room.bot:
                raise PermissionError
            if room.kind=='group':
                member = await event.read('get_group_member_info', group_id=room.peer,
                                          user_id=room.bot, no_cache=True)
                if (str(member.get('group_id')) != room.peer or str(member.get('user_id')) != room.bot):
                    raise PermissionError
            try:
                raw = await event.read('get_msg', message_id=int(info['mid']))
            except LookupError:
                if not event.live():
                    return None
                return await _native(owner, event, scope, info)
            qq._verify(room, raw, info['mid'])
            msg = qq._parse(raw)[0]
            if (msg['sender'] != event.sender or msg['ts'] != info['ts'] or
                    (info.get('real_seq') and msg.get('real_seq') != info['real_seq'])):
                raise PermissionError
            qq._select(raw, info)
            event.message_obj.raw_message = raw
            owner.check(event, scope)
            return event
    except (TimeoutError, LookupError):
        return None
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise PermissionError from exc
