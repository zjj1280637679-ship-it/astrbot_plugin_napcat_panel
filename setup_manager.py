"""Clean installs. Never adopt a discovered program, installer or cache."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import tempfile
from pathlib import Path
from typing import Any

from aiohttp import web

from . import portable_install as installer
from . import release_source as releases
from .archive_entry import configure_archive_entry


UPLOAD_TIMEOUT = 180


class SetupManager:
    def __init__(self, root: Path):
        self.root = root
        self.choices: list[dict[str, Any]] = []
        self.job: dict[str, Any] = {"phase": "idle"}
        self._catalog_lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.version = ""
        self.shell: Path | None = None
        self._restore()

    def _restore(self) -> None:
        """Only a matching pair of receipts can select a completed deployment."""
        try:
            record = self.root / "active.json"
            if record.resolve() != record or record.stat().st_size > 1024:
                return
            raw = record.read_bytes()
            state = json.loads(raw)
            if not isinstance(state, dict) or state.get("schema") != 1:
                return
            build = state["build"]
            if not re.fullmatch(r"[a-f0-9]{16}", build) or not releases.TAG.fullmatch(state["version"]):
                return
            shell = self.root / "runs" / build
            proof = shell / ".cat-install.json"
            if proof.resolve() != proof or proof.stat().st_size != len(raw) or proof.read_bytes() != raw:
                return
            if installer.valid_shell(shell):
                self.version, self.shell = state["version"], shell
        except (OSError, TypeError, ValueError, KeyError, RuntimeError):
            return

    @property
    def busy(self) -> bool:
        return bool(self.task and not self.task.done())

    @property
    def installing(self) -> bool:
        return self.busy and self.job["phase"] == "installing"

    async def catalog(self) -> dict:
        async with self._catalog_lock:
            reply = await releases.discover()
            self.choices = reply["choices"]
            return {
                "ok": True, "windows": os.name == "nt",
                "upload_sizes": releases.offline_choice()["sizes"],
                "official_status": reply["official_status"], "note": reply["note"],
                "choices": [
                    {k: choice[k] for k in ("source", "version", "size", "qq_source")}
                    for choice in (*self.choices, releases.recovery_choice())
                ],
            }

    def _check(self) -> None:
        if self.busy:
            raise ValueError("当前任务还在进行，请勿重复提交。")
        if os.name != "nt":
            raise ValueError("目前仅支持在 Windows 上安装便携版。")

    def submit(self, data: dict) -> dict:
        self._check()
        if not isinstance(data, dict) or set(data) != {"action", "source", "version", "qq_source"}:
            raise ValueError("请重新选择安装来源。")
        choice = next((c for c in self.choices
                       if all(c[k] == data[k] for k in ("source", "version", "qq_source"))), None)
        if choice is None or data["action"] != "install":
            raise ValueError("可用版本或来源有变化，请重新检查。")
        return self._begin(choice)

    def submit_offline(self, request: web.Request, *, recovery: bool = False) -> asyncio.Event:
        self._check()
        choice = releases.recovery_choice() if recovery else releases.offline_choice()
        expected = choice["sizes"][releases.QQ] if recovery else choice["size"]
        if request.content_type != "multipart/form-data" or not request.content_length or not (
            expected < request.content_length <= expected + 65536
        ):
            if recovery:
                raise ValueError("请只选择配套的 QQ 9.9.33.52230 x64 原版安装包。")
            raise ValueError("请一次选择完整的三份原始安装包。")
        received = asyncio.Event()
        self._begin(choice, request, received)
        self.task.add_done_callback(lambda _: received.set())
        return received

    def _begin(self, choice: dict, request: web.Request | None = None,
               received: asyncio.Event | None = None) -> dict:
        self.job = {"phase": "preparing", "source": choice["source"], "version": choice["version"],
                    "qq_source": choice["qq_source"], "done": 0, "total": choice["size"]}
        self.task = asyncio.create_task(self._run(choice, request, received))
        self.task.add_done_callback(self._finished)
        return {"ok": True, "job": self.job.copy()}

    def _finished(self, task: asyncio.Task) -> None:
        if task is self.task and task.cancelled():
            self.job.update(phase="error", error="任务已中断，请重新选择。")

    async def _receive(self, request: web.Request, choice: dict, stage: Path) -> None:
        """Only fixed installer field names are accepted. No client paths are used."""
        self.job.update(phase="verifying")
        recovery = choice["source"] == "recovery"
        missing = {releases.QQ} if recovery else set(choice["sizes"])
        reader = await request.multipart()
        async for item in reader:
            name = getattr(item, "name", None)
            if name not in missing:
                if recovery:
                    raise ValueError("备用源只接受一份 QQ 原版安装包。")
                raise ValueError("请一次提供 QQ 安装程序和两个不同的 NapCat 原包。")
            missing.remove(name)
            digest, size = hashlib.sha256(), 0
            with (stage / name).open("xb") as f:
                while part := await item.read_chunk(256 * 1024):
                    size += len(part)
                    if size > choice["sizes"][name]:
                        raise ValueError(f"{name} 文件过大。")
                    digest.update(part)
                    await asyncio.to_thread(f.write, part)
                    self.job["done"] += len(part)
            if size != choice["sizes"][name] or digest.hexdigest() != choice["digests"][name]:
                raise ValueError(f"{name} 与支持版本的 SHA-256 不符。")
        if missing:
            raise ValueError("缺少安装文件 " + "、".join(sorted(missing)))

    def _publish(self, choice: dict, stage: Path) -> None:
        runs = self.root / "runs"
        if runs.resolve() != runs:
            raise ValueError("安装目录指向其他位置，已停止。")
        runs.mkdir(exist_ok=True)
        build = secrets.token_hex(8)
        version = choice["version"]
        dest = runs / build
        if dest.resolve() != dest or not releases.TAG.fullmatch(version):
            raise ValueError("安装路径异常。")
        result = installer.install(stage, stage / "QQ.exe", dest, version, digests=choice["digests"])
        if result != dest or not installer.valid_shell(result):
            raise ValueError("安装结果不完整，旧版本仍保留。")
        # Prepare only the verified local entry. No client, listener or login
        # starts here. The launcher rechecks the complete tree before use.
        nd = installer.shell_core(result)
        if nd is not None and version.lstrip("v") == "4.18.42":
            configure_archive_entry({}, nd, self.root.parent)
        state = {"schema": 1, "version": version, "build": build, "source": choice["source"],
                 "qq_source": choice["qq_source"]}
        payload = json.dumps(state).encode("ascii")
        with (dest / ".cat-install.json").open("xb") as proof:
            proof.write(payload)
        tmp = self.root / (".active-" + build)
        try:
            with tmp.open("xb") as handle:
                handle.write(payload)
            tmp.replace(self.root / "active.json")
        finally:
            tmp.unlink(missing_ok=True)
        self.shell, self.version = dest, version

    async def _run(self, choice: dict, request: web.Request | None, received: asyncio.Event | None):
        def progress(done, total):
            self.job.update(phase="downloading", done=done, total=total)
        try:
            if self.root.resolve() != self.root:
                raise ValueError("猫窝数据目录异常。")
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.root, prefix=".job-") as tmp:
                stage = Path(tmp)
                if request is None:
                    progress(0, choice["size"])
                    await releases.obtain(choice, stage, progress)
                else:
                    try:
                        async with asyncio.timeout(UPLOAD_TIMEOUT):
                            await self._receive(request, choice, stage)
                    except TimeoutError:
                        raise ValueError("提交安装包超时，请重新选择。") from None
                    # Once the entire body is verified, the HTTP handler can leave.
                    received.set()
                    if choice["source"] == "recovery":
                        await releases.obtain_recovery(choice, stage, progress)
                self.job.update(phase="installing", done=choice["size"])
                await asyncio.to_thread(self._publish, choice, stage)
                self.job.update(phase="installed")
        except (ValueError, RuntimeError) as exc:
            self.job.update(phase="error", error=str(exc)[:260])
        except OSError:
            self.job.update(phase="error", error="无法完成读写，请检查空间和文件占用。")
        except Exception:
            self.job.update(phase="error", error="安装中断。请重新检查版本，并从头安装。")
