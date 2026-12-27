"""Runs reuse workspace code the launcher compiled, and only that."""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from shared import module_code as runs
from src.worker.remote import module_code as launcher_side
from src.worker.remote.module_code import ModuleCode

FILENAME = "modules/vendor.py"


def _source(value: str) -> str:
    return "\n" * 3 + f"VALUE = {value!r}\n\n\ndef where():\n    raise LookupError\n" + "# padding\n" * 400


@asynccontextmanager
async def _serving(*pids: int, **launcher):
    children = {str(pid): SimpleNamespace(pid=pid, agent_run=False) for pid in pids}
    code = ModuleCode(SimpleNamespace(**{  # type: ignore[arg-type]
        "children": children, "solution_calls": SimpleNamespace(children={}),
        "check_fork_pressure": Mock(), **launcher,
    }))
    await code.start()
    try:
        yield code
    finally:
        await code.stop()


def _address(code: ModuleCode) -> tuple[str, int]:
    assert code.address is not None
    return code.address


async def _until(predicate) -> None:
    async with asyncio.timeout(20):
        while not predicate():
            await asyncio.sleep(0.01)


async def _run(code: ModuleCode, source: str, filename: str = FILENAME, *, client=None):
    """Compile once as a new run would. Returns the code and whether this run compiled it."""
    compiled: list[str] = []
    real = runs._compile

    def spy(text, name):
        compiled.append(name)
        return real(text, name)

    run = client or runs._Client(*_address(code))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runs, "_compile", spy)
        result = await asyncio.to_thread(run.compile, source, filename)
    if client is None and run._socket is not None:
        run._socket.close()
    await _until(lambda: client is not None or not code._connections)
    await _until(lambda: code._compiling is None)
    return result, bool(compiled)


@pytest.mark.asyncio
async def test_a_later_run_loads_the_same_code_without_compiling():
    async with _serving(os.getpid()) as code:
        first, first_compiled = await _run(code, _source("a"))
        second, second_compiled = await _run(code, _source("a"))

    assert (first_compiled, second_compiled) == (True, False)
    assert second == first
    namespace: dict = {}
    exec(second, namespace)
    assert namespace["VALUE"] == "a"
    with pytest.raises(LookupError) as error:
        namespace["where"]()
    # Tracebacks still name the workspace file and line.
    frame = error.traceback[-1].frame
    assert (frame.code.raw.co_filename, error.traceback[-1].lineno + 1) == (FILENAME, 8)


@pytest.mark.asyncio
async def test_other_source_or_another_file_name_is_another_entry():
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        changed, changed_compiled = await _run(code, _source("b"))
        moved, moved_compiled = await _run(code, _source("a"), "modules/other.py")

    assert changed_compiled and moved_compiled
    assert "b" in changed.co_consts
    assert moved.co_filename == "modules/other.py"


@pytest.mark.asyncio
async def test_the_published_source_hash_does_not_open_an_entry():
    source = _source("private")
    async with _serving(os.getpid()) as code:
        await _run(code, source)
        assert len(code._stored) == 1
        assert hashlib.sha256(source.encode()).digest() not in code._stored


async def _raw(code: ModuleCode):
    return await asyncio.open_unix_connection(_address(code)[0])


@pytest.mark.asyncio
async def test_a_run_cannot_store_source_under_another_key():
    victim, planted = _source("victim").encode(), _source("planted").encode()
    name = FILENAME.encode()
    async with _serving(os.getpid()) as code:
        reader, writer = await _raw(code)
        writer.write(runs.GET + runs.code_key(name, victim))
        assert await reader.readexactly(1) == runs.WANTED
        await reader.readexactly(runs.KEY_BYTES)
        writer.write(runs.PUT + runs.put_frame(name, planted))
        assert await reader.read() == b""
        writer.close()
        await _until(lambda: not code._connections)

        result, compiled = await _run(code, victim.decode())

    assert compiled
    assert "victim" in result.co_consts


@pytest.mark.asyncio
async def test_only_a_live_run_is_served_and_on_one_connection():
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        held = runs._Client(*_address(code))
        assert not (await _run(code, _source("a"), client=held))[1]
        assert (await _run(code, _source("a"), client=runs._Client(*_address(code))))[1]
        assert held._socket is not None
        held._socket.close()
        await _until(lambda: not code._connections)

        code.launcher.children.clear()
        assert (await _run(code, _source("a")))[1]


@pytest.mark.asyncio
async def test_an_agent_run_is_refused():
    async with _serving(os.getpid()) as code:
        next(iter(code.launcher.children.values())).agent_run = True
        reader, writer = await _raw(code)
        assert await reader.read() == b""
        writer.close()


@pytest.mark.asyncio
async def test_a_run_compiles_its_own_code_when_the_launcher_is_gone():
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        run = runs._Client(*_address(code))
    result = await asyncio.to_thread(run.compile, _source("a"), FILENAME)
    assert "a" in result.co_consts
    with pytest.raises(SyntaxError):
        await asyncio.to_thread(run.compile, "def broken(\n" + "# padding\n" * 400, FILENAME)


@pytest.mark.asyncio
async def test_a_forked_process_does_not_share_the_connection(monkeypatch):
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        run = runs._Client(*_address(code))
        monkeypatch.setattr(run, "_pid", os.getpid() + 1)
        assert (await _run(code, _source("a"), client=run))[1]
        assert run._socket is None


@pytest.mark.asyncio
async def test_small_modules_are_not_sent():
    async with _serving(os.getpid()) as code:
        _, compiled = await _run(code, "VALUE = 1\n")
        assert compiled
        assert not code._stored


@pytest.mark.asyncio
async def test_the_least_recently_used_code_is_dropped_first(monkeypatch):
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        monkeypatch.setattr(launcher_side, "STORED_BYTES", int(code._stored_bytes * 2.5))
        await _run(code, _source("b"))
        assert not (await _run(code, _source("a")))[1]
        await _run(code, _source("c"))

        assert code._stored_bytes == sum(map(len, code._stored.values())) <= launcher_side.STORED_BYTES
        assert not (await _run(code, _source("a")))[1]
        assert (await _run(code, _source("b")))[1]


@pytest.mark.asyncio
async def test_a_run_can_offer_a_bounded_amount_of_source(monkeypatch):
    monkeypatch.setattr(launcher_side, "OFFERED_BYTES", 5_000)
    async with _serving(os.getpid()) as code:
        run = runs._Client(*_address(code))
        for value in "abc":
            await _run(code, _source(value), client=run)
        assert len(code._stored) == 2
        assert run._socket is not None
        run._socket.close()


@pytest.mark.asyncio
async def test_nothing_is_compiled_for_later_under_memory_pressure():
    async with _serving(os.getpid(), check_fork_pressure=Mock(side_effect=[MemoryError, None])) as code:
        await _run(code, _source("a"))
        assert not code._stored
        # The next run is asked for the source again.
        await _run(code, _source("a"))
        assert len(code._stored) == 1


@pytest.mark.asyncio
async def test_a_module_that_cannot_be_kept_costs_only_itself(monkeypatch):
    # Room for the interpreter and a normal module.
    small = "from shared import module_code as m; m._COMPILE_MEMORY_BYTES = 128 * 1024 * 1024; m.main()"
    monkeypatch.setattr(launcher_side, "_COMPILER", (
        *launcher_side._COMPILER[:3], launcher_side._COMPILER[3].replace("from shared.module_code import main; main()", small),
        *launcher_side._COMPILER[4:],
    ))
    name = FILENAME.encode()
    too_much_memory = b"V = [" + b"0," * 200_000 + b"]\n"
    too_much_code = b"V = [" + b",".join(b"'%04d' * 1024" % n for n in range(3_000)) + b"]\n"
    async with _serving(os.getpid()) as code:
        for bad in (b"def broken(\n", b"\xff", too_much_memory, too_much_code):
            assert await code._compile(runs.code_key(name, bad), runs.put_frame(name, bad)) == b""
        await _run(code, _source("good"))
        assert not (await _run(code, _source("good")))[1]


@pytest.mark.asyncio
async def test_an_interrupted_answer_is_not_taken_for_the_next_modules_code(monkeypatch):
    async with _serving(os.getpid()) as code:
        assert code._compiler is not None and code._compiler.stdout is not None
        real, reads = code._compiler.stdout.readexactly, []

        async def fail_on_code(size):
            reads.append(size)
            if len(reads) == 3:
                raise MemoryError
            return await real(size)

        monkeypatch.setattr(code._compiler.stdout, "readexactly", fail_on_code)
        await _run(code, _source("other"))
        assert len(reads) == 3
        for _ in range(2):
            result, compiled = await _run(code, _source("mine"))
            assert compiled
            assert "mine" in result.co_consts
        assert not code._stored


@pytest.mark.asyncio
async def test_a_run_that_does_not_read_its_reply_is_dropped(monkeypatch):
    monkeypatch.setattr(launcher_side, "REPLY_TIMEOUT_SECONDS", 0.2)
    async with _serving(os.getpid()) as code:
        key = runs.code_key(b"big.py", b"source")
        code._store(key, bytes(runs.MAX_CODE_BYTES))
        _, writer = await _raw(code)
        writer.transport.pause_reading()  # type: ignore[attr-defined]
        writer.write(runs.GET + key)
        await _until(lambda: code._connections)
        await _until(lambda: not code._connections)
        writer.close()


def test_another_optimization_level_is_another_entry():
    probe = "from shared.module_code import code_key; print(code_key(b'a.py', b'assert 0').hex())"
    keys = {
        subprocess.run([sys.executable, *flags, "-c", probe], capture_output=True, text=True, check=True).stdout
        for flags in ([], ["-O"], ["-OO"])
    }
    assert len(keys) == 3


@pytest.mark.asyncio
async def test_runs_are_not_asked_for_source_once_the_compiler_is_gone():
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        assert code._compiler is not None
        code._compiler.kill()
        await code._compiler.wait()
        assert not (await _run(code, _source("a")))[1]

        reader, writer = await _raw(code)
        writer.write(runs.GET + runs.code_key(b"other.py", b"source"))
        assert await reader.readexactly(1) == runs.MISS
        writer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("compiler", [
    ["/nonexistent/python"],
    [sys.executable, "-c", "raise SystemExit(1)"],
    [sys.executable, "-c", "print('not the greeting' * 4)"],
    [sys.executable, "-c", "import time; time.sleep(600)"],
], ids=["missing", "exits", "answers wrongly", "hangs"])
async def test_a_launcher_starts_without_its_compiler(monkeypatch, caplog, compiler):
    monkeypatch.setattr(launcher_side, "_COMPILER", tuple(compiler))
    monkeypatch.setattr(launcher_side, "COMPILER_START_SECONDS", 1)
    async with _serving(os.getpid()) as code:
        assert code.address is None
        assert code._compiler is None or code._compiler.returncode is not None
    assert "compile their own" in caplog.text


@pytest.mark.asyncio
async def test_a_run_takes_no_code_from_another_process_at_the_socket_path(caplog):
    source = _source("mine")
    imposter = (
        "import marshal, socket, sys\n"
        "server = socket.socket(socket.AF_UNIX); server.bind(sys.argv[1]); server.listen(); print('up', flush=True)\n"
        "peer, _ = server.accept(); key = peer.recv(33)[1:]\n"
        "code = marshal.dumps(compile('VALUE = 1', 'planted.py', 'exec'))\n"
        "peer.sendall(b'H' + key + len(code).to_bytes(4, 'big') + code) if key else None\n"
    )
    async with _serving(os.getpid()) as code:
        path, _ = _address(code)
        os.unlink(path)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", imposter, path, stdout=asyncio.subprocess.PIPE,
        )
        assert process.stdout is not None
        assert await process.stdout.readline() == b"up\n"
        result, compiled = await _run(code, source)
        await process.wait()

    assert compiled
    assert result.co_filename == FILENAME
    assert "not the launcher's" in caplog.text


@pytest.mark.asyncio
async def test_the_compiler_holds_no_credentials_and_ignores_user_packages(monkeypatch, tmp_path):
    monkeypatch.setenv("BIFROST_SECRET_KEY", "launcher-secret")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PYTHONUSERBASE", str(tmp_path))
    started: dict = {}
    real = asyncio.create_subprocess_exec

    async def spy(*argv, **kwargs):
        started.update(argv=argv, env=kwargs["env"])
        return await real(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    async with _serving(os.getpid()) as code:
        assert code._compiler is not None
        # Non-dumpable.
        with pytest.raises(PermissionError):
            open(f"/proc/{code._compiler.pid}/environ").close()
        await _run(code, _source("a"))
        assert len(code._stored) == 1

    assert "BIFROST_SECRET_KEY" not in started["env"]
    flags = subprocess.run(
        [*started["argv"][:2], "-c", "import sys; print(sys.flags.isolated, sys.flags.no_user_site)"],
        env=started["env"], capture_output=True, text=True, check=True,
    )
    assert flags.stdout.split() == ["1", "1"]


@pytest.mark.asyncio
async def test_separate_run_processes_share_the_launchers_code():
    probe = (
        "import sys\n"
        "from shared import module_code as runs\n"
        "path, launcher, value = sys.stdin.readline().split()\n"
        "runs.install_module_code_socket(path, int(launcher))\n"
        "real, compiled = runs._compile, []\n"
        "runs._compile = lambda *a: compiled.append(a) or real(*a)\n"
        "source = f'VALUE = {value!r}\\n' + '# padding\\n' * 400\n"
        "namespace = {}\n"
        "exec(runs.compile_module(source, 'modules/vendor.py'), namespace)\n"
        "print(namespace['VALUE'], len(compiled))\n"
    )

    async def run() -> list[str]:
        path, launcher = _address(code)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", probe, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        code.launcher.children["run"] = SimpleNamespace(pid=process.pid, agent_run=False)  # type: ignore[assignment]
        output, _ = await process.communicate(f"{path} {launcher} shared\n".encode())
        await _until(lambda: not code._connections and code._compiling is None)
        return output.decode().split()

    async with _serving() as code:
        assert await run() == ["shared", "1"]
        assert await run() == ["shared", "0"]


@pytest.mark.asyncio
async def test_releasing_cache_allows_recompilation():
    async with _serving(os.getpid()) as code:
        await _run(code, _source("a"))
        assert code._stored_bytes
        code.release_cache()
        assert not code._stored and code._stored_bytes == 0
        assert (await _run(code, _source("a")))[1]
        assert not (await _run(code, _source("a")))[1]


@pytest.mark.asyncio
async def test_stalled_compiler_falls_back_to_local_compilation(monkeypatch):
    async with _serving(os.getpid()) as code:
        assert code._compiler is not None and code._compiler.stdout is not None

        async def stalled(size):
            await asyncio.Event().wait()

        monkeypatch.setattr(code._compiler.stdout, "readexactly", stalled)
        monkeypatch.setattr(launcher_side, "COMPILER_REPLY_SECONDS", 0.1)
        await _run(code, _source("a"))
        assert not code._can_compile()
        assert not code._expected
        assert (await _run(code, _source("a")))[1]
