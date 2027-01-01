"""Local integration of the panel, archive engine and settings, without any other plugin."""
import asyncio
import contextlib
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch


async def check_retained_tools(owner):
    from astrbot.core.agent.tool import FunctionTool, ToolSet
    from astrbot_plugin_napcat_panel.archive.tools import _Tool

    # Same qualified type as a pre-reload instance, different class identity.
    previous = type("_Tool", (FunctionTool,), {"__module__": _Tool.__module__})
    event = NS(is_admin=lambda: False, get_group_id=lambda: "201")
    for name in ("archive_search", "search_qq_chat_history"):
        spec = dict(name=name, description="test", parameters={})
        stale = previous(**spec)
        wrapped = FunctionTool(**spec)
        wrapped._wrapped = stale
        for carried in (stale, wrapped):
            req = NS(func_tool=ToolSet([carried]), conversation=None)
            with patch.object(owner, "access", return_value=("next-room", 1)):
                await owner.on_request(event, req)
            current = req.func_tool.get_tool("search_qq_chat_history")
            assert current is not carried and current._scope == "next-room"
            assert req.func_tool.get_tool("archive_search") is None
            await owner.on_request(NS(), req)
            assert req.func_tool.empty()
        other = FunctionTool(**spec)
        req = NS(func_tool=ToolSet([other]), conversation=None)
        with patch.object(owner, "access", return_value=("next-room", 1)):
            await owner.on_request(event, req)
        assert req.func_tool.get_tool(name) is other and req.func_tool.names().count(name) == 1
        await owner.on_request(NS(), req)
        assert req.func_tool.get_tool(name) is other and req.func_tool.names() == [name]


async def verify(root, long_paths):
    from aiohttp.test_utils import TestClient, TestServer
    from astrbot.core import db_helper
    from astrbot_plugin_napcat_panel.main import NapCatPanelPlugin
    from astrbot_plugin_napcat_panel.archive.settings import LEGACY
    from astrbot_plugin_napcat_panel.uninstall import _unlink_long_blobs

    assert Path(db_helper.db_path).resolve().is_relative_to(root)
    await db_helper.initialize()
    ctx = NS(add_llm_tools=Mock())
    panel = NapCatPanelPlugin(ctx)
    normal = panel.setup.root
    short = root / 'd' / 'a'
    assert normal.resolve().is_relative_to(root) and short.resolve().is_relative_to(root)
    panel.setup.root = short
    sample_ids = {}

    def move_test_item(source, target):
        assert source.resolve(strict=True).is_relative_to(root)
        assert target.resolve().is_relative_to(root) and not target.exists()
        target.parent.mkdir(parents=True,exist_ok=True)
        source.rename(target)

    headers = {"Host":"127.0.0.1:8131","X-NapCat-Ctrl-Token":panel._ctrl_token,"Origin":"null"}
    async def request(delta=None):
        if delta:
            response=await client.post("/_ncpanel/archive",json=delta,headers=headers)
        else:
            response=await client.get("/_ncpanel/archive",headers=headers)
        assert response.status==200
        data=await response.json()
        assert "secret" not in json.dumps(data)
        return data.get("archive")

    try:
        for turn in range(2):
            if turn:
                panel=NapCatPanelPlugin(ctx)
                panel.setup.root=short
            async with TestClient(TestServer(panel._build_control_app())) as client:
                if turn:
                    stale = await client.get("/_ncpanel/archive",headers=headers)
                    assert stale.status == 401
                    headers["X-NapCat-Ctrl-Token"]=panel._ctrl_token
                assert not await request()
                if turn and long_paths:
                    # Simulate a short-path archive from an earlier release. No real settings.
                    legacy = normal.parent / LEGACY
                    for name in ("rooms", "rooms.json"):
                        move_test_item(short/"archive"/name, legacy/name)
                    move_test_item(short/"archive/settings.json",normal.parent.parent/"config"/(LEGACY+"_config.json"))
                    panel.setup.root = normal
                await panel._init_archive()
                owner = panel.archive_engine
                await panel._init_archive()
                assert owner is panel.archive_engine
                if not turn:
                    for scope in ("room-a","room-b"):
                        row=owner.store.ingest(scope,dict(mid="4321",sender="321",nick="secret",
                           text="secret",ts=123456,attachments=[dict(kind="file",name="secret")]))
                        sample_ids[scope] = row["attachments"][0]["id"]
                        owner.store.save(scope,sample_ids[scope],b"secret",cached=True)
                    owner._set("secret",1)
                try:
                    assert owner.modes["secret"] == 1
                    await check_retained_tools(owner)
                    paths=[owner.store.blob(scope,key) for scope,key in sample_ids.items()]
                    assert len(set(paths)) == 2 and all(path.read_bytes()==b"secret" for path in paths)
                    if turn and long_paths:
                        assert all(len(str(path)) > 260 for path in paths)
                    data=await request()
                    assert data["bridge"]==dict(state="waiting",last_ok=0,methods=[])
                    assert data["rooms"]==2 and data["messages"]==2 and data["cache_bytes"]==12
                    assert data["counts"]["file"]["cached"]==2
                    assert data["config"]["cache_record"] is (turn==0)
                    assert data["config"]["paused"] is (turn==1)
                    assert data["config"]["cache_mib"]==(512 if not turn else 210)
                    assert data["config"]["allow_delegation"] is (turn==1)
                    if not turn:
                        changed=await request({"paused":True,"cache_mib":210,"cache_record":False})
                        assert changed["config"]["paused"] is True
                        assert changed["config"]["cache_record"] is False
                        assert changed["config"]["cache_mib"]==210
                        assert changed["config"]["group_archive"]==data["config"]["group_archive"]
                        assert changed["config"]["allow_delegation"]==data["config"]["allow_delegation"]
                        policy=dict(expected=dict(group_archive=True,allow_delegation=False),
                                    defaults=dict(group_archive=True,allow_delegation=True))
                        changed=await request(policy)
                        assert changed["config"]["allow_delegation"]
                        assert owner.modes["secret"]==1
                        stale=await client.post("/_ncpanel/archive",json=policy,headers=headers)
                        assert stale.status==409
                    else:
                        changed=await request({"paused":False})
                        assert not changed["config"]["paused"]
                        assert changed["config"]["allow_delegation"] and owner.modes["secret"]==1
                    if turn and long_paths:
                        row=owner.store.ingest("room-b",dict(mid="4530",sender="321",nick="secret",
                           text="secret new",ts=123459,attachments=[dict(kind="file",name="new.txt")]))
                        key=row["attachments"][0]["id"]
                        owner.store.save("room-b",key,b"new original",cached=True)
                        path=owner.store.blob("room-b",key)
                        assert len(str(path)) > 260 and path.read_bytes()==b"new original"
                        owner.store.forget("room-b",key)
                        assert not path.exists()
                finally:
                    await panel.terminate()
                if turn and long_paths and os.name == "nt":
                    _unlink_long_blobs(normal)
                    assert all(not path.exists() for path in paths)
                    assert all((path.parent / "archive.sqlite3").is_file() for path in paths)
                closing = await client.get("/_ncpanel/archive",headers=headers)
                assert closing.status == 503
    finally:
        if panel.archive_engine is not None:
            await panel.terminate()
        if (normal/"archive/rooms").is_dir():
            move_test_item(normal/"archive/rooms",root/"final")
        await db_helper.engine.dispose()


def offline(event,args):
    if event in ("subprocess.Popen","os.startfile","os.system"):
        raise PermissionError("Only test processes")
    if event=="socket.connect" and (args[1][0] not in ("127.0.0.1","::1") or args[1][1] in (6099,6185,6199,8131)):
        raise PermissionError("No external connections")


if __name__=="__main__":
    here=Path(__file__).resolve().parent
    host=Path(sys.argv[1]).resolve()
    assert sys.flags.isolated and sys.flags.dont_write_bytecode and __debug__
    sys.addaudithook(offline)
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(dir=here,prefix="a-") as tmp:
        folder=Path(tmp)
        assert folder.resolve()==folder and folder.parent==here
        os.environ.update(ASTRBOT_ROOT=tmp,ASTRBOT_RELOAD="0",TEMP=tmp,TMP=tmp)
        os.chdir(tmp)
        sys.path[:0]=[str(here.parents[1]),str(host)]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(verify(folder, "--long" in sys.argv[2:]))
        finally:
            os.chdir(here)
    assert not folder.exists()
    if "--long" in sys.argv[2:]:print("OK: old blob reads, new save/read and removal beyond 260 characters")
    print("OK: authenticated panel, embedded archive, two synthetic rooms, config write + reload, no raw data")
