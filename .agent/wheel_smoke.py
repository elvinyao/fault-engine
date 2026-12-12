"""Exercise the installed wheel: packaged files, the CLI, and the UI running one mitmdump."""

import asyncio
import json
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import ClientSession, ClientTimeout, web

import devtest


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def check_installation() -> None:
    package = Path(devtest.__file__).parent
    assert package.is_relative_to(sys.prefix), package
    for name in (
        "_mitmdump/fault.py",
        "ui/static/index.html",
        "ui/static/app.js",
        "ui/static/lib.js",
        "ui/static/app.css",
        "presets/snippets/action/503-retry-after.yaml",
        "presets/profiles/reverse-single.yaml",
    ):
        assert (package / name).is_file(), name


async def check_ui(data: Path) -> None:
    async def hello(_: web.Request) -> web.Response:
        return web.Response(text="upstream")

    upstream = web.Application()
    upstream.router.add_get("/{tail:.*}", hello)
    runner = web.AppRunner(upstream)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    origin = f"http://127.0.0.1:{runner.addresses[0][1]}"
    port = free_port()
    ui = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "devtest", "ui", "--data", str(data), "--port", str(port)
    )
    base = f"http://127.0.0.1:{port}"
    try:
        async with ClientSession(timeout=ClientTimeout(total=30)) as http:
            for _ in range(600):  # the first start makes the CA key
                try:
                    async with http.get(f"{base}/") as response:
                        assert "app.js" in await response.text()
                        break
                except OSError:
                    await asyncio.sleep(0.1)
            else:
                raise AssertionError("the UI did not start")
            async with http.get(f"{base}/static/app.js") as response:
                assert response.status == 200
            body = {"template": "reverse-single", "name": "smoke", "origins": [origin]}
            async with http.post(f"{base}/api/profiles", json=body) as response:
                assert response.status == 201, await response.text()
            async with http.get(f"{base}/api/rulesets/smoke") as response:
                version = (await response.json())["version"]
            ruleset = (
                "version: 2\nrules:\n  - id: fail\n    match: {path: /fail}\n"
                "    sequence: [{use: action/503-retry-after}]\n"
            )
            put = {"text": ruleset, "version": version}
            async with http.put(f"{base}/api/rulesets/smoke", json=put) as response:
                assert response.status == 200, await response.text()
            async with http.post(f"{base}/api/profiles/smoke/start", json={}) as response:
                status = await response.json()
                assert response.status == 200, status
            proxy = f"http://127.0.0.1:{status['ports'][0]}"
            async with http.get(f"{proxy}/ok") as response:
                assert await response.text() == "upstream"
            async with http.get(f"{proxy}/fail") as response:
                assert response.status == 503
            async with http.post(f"{base}/api/profiles/smoke/stop", json={}) as response:
                assert response.status == 200
    finally:
        ui.terminate()
        try:
            await asyncio.wait_for(ui.wait(), 20)
        except TimeoutError:
            ui.kill()
            await ui.wait()
        await runner.cleanup()


def check_cli(data: Path) -> None:
    def run(*args: str) -> str:
        return subprocess.run(
            [sys.executable, "-m", "devtest", *args, "--data", str(data)],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout

    run("validate")
    argv = json.loads(run("command", "smoke", "--json"))
    assert Path(argv[0]).name == "mitmdump", argv


def main() -> None:
    check_installation()
    with TemporaryDirectory() as directory:
        data = Path(directory)
        asyncio.run(check_ui(data))
        check_cli(data)
    print("wheel smoke passed")


if __name__ == "__main__":
    main()
