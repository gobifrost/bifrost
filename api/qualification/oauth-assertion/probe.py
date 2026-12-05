"""Synthetic deployment-bound OAuth assertion spike. Run from the host with Docker."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ASSERTION_FILE = Path("/run/bifrost-oauth-spike/current.jwt")
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MockTokenEndpoint(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        fields = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "/unexpected")
            self.end_headers()
            return
        assertion = fields.get("client_assertion", [""])[0]
        valid = (
            self.path == "/token"
            and fields
            == {
                "grant_type": ["client_credentials"],
                "client_id": ["synthetic-client"],
                "client_assertion_type": [ASSERTION_TYPE],
                "client_assertion": [assertion],
            }
            and assertion.startswith("fixture-")
        )
        self.send_response(200 if valid else 400)
        self.end_headers()
        self.wfile.write(
            json.dumps({"access_token": "issued-for-" + assertion}).encode()
        )


def exchange(registered_endpoint: str, endpoint: str) -> str:
    if endpoint != registered_endpoint:
        raise ValueError("Endpoint does not match registration")
    form = urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": "synthetic-client",
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": ASSERTION_FILE.read_text(),
        }
    ).encode()
    request = Request(endpoint, data=form)
    with build_opener(NoRedirect).open(request, timeout=5) as response:
        return json.load(response)["access_token"]


def trusted_runtime() -> None:
    with ThreadingHTTPServer(("127.0.0.1", 0), MockTokenEndpoint) as listener:
        thread = Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{listener.server_port}"
        endpoint = f"{origin}/token"
        try:
            assert exchange(endpoint, endpoint) == "issued-for-fixture-one"
            print("Initial exchange passed", flush=True)
            assert sys.stdin.readline().strip() == "rotated"
            assert exchange(endpoint, endpoint) == "issued-for-fixture-two"
            print("Exchange after atomic replacement passed", flush=True)
            try:
                exchange(endpoint, f"{origin}/unexpected")
            except ValueError:
                print("Endpoint override rejected", flush=True)
            else:
                raise AssertionError("Endpoint override reached HTTP")
            redirect = f"{origin}/redirect"
            try:
                exchange(redirect, redirect)
            except HTTPError as exc:
                assert exc.code == 307
                print("Redirect blocked", flush=True)
            else:
                raise AssertionError("Redirect followed")
            assert sys.stdin.readline().strip() == "removed"
            try:
                exchange(endpoint, endpoint)
            except FileNotFoundError:
                print("Missing source failed closed", flush=True)
            else:
                raise AssertionError("Missing source used another credential")
        finally:
            listener.shutdown()
            thread.join()


def workflow_runtime() -> None:
    try:
        ASSERTION_FILE.read_bytes()
    except FileNotFoundError:
        print("Workflow container cannot read the exact credential path")
    else:
        raise AssertionError("Workflow container can read the credential")


def run_docker(image: str) -> None:
    common = [
        "docker",
        "run",
        "--rm",
        "--interactive",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--volume",
        f"{Path(__file__).resolve()}:/probe.py:ro",
        "--entrypoint",
        "python3",
    ]
    with TemporaryDirectory(prefix="bifrost-assertion-") as directory:
        source = Path(directory)
        target = source / ASSERTION_FILE.name
        target.write_text("fixture-one")
        with subprocess.Popen(
            [
                *common,
                "--volume",
                f"{source}:{ASSERTION_FILE.parent}:ro",
                image,
                "/probe.py",
                "trusted",
            ],
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as trusted:
            assert trusted.stdin is not None and trusted.stdout is not None
            try:
                initial = trusted.stdout.readline().strip()
                assert initial == "Initial exchange passed", initial
                print(initial)
                subprocess.run([*common, image, "/probe.py", "workflow"], check=True)
                replacement = source / "next.jwt"
                replacement.write_text("fixture-two")
                replacement.replace(target)
                trusted.stdin.write("rotated\n")
                trusted.stdin.flush()
                for expected in (
                    "Exchange after atomic replacement passed",
                    "Endpoint override rejected",
                    "Redirect blocked",
                ):
                    result = trusted.stdout.readline().strip()
                    assert result == expected, result
                    print(result)
                target.unlink()
                trusted.stdin.write("removed\n")
                trusted.stdin.flush()
                result = trusted.stdout.readline().strip()
                assert result == "Missing source failed closed", result
                print(result)
                assert trusted.wait(timeout=10) == 0
            finally:
                trusted.stdin.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("docker", "trusted", "workflow"))
    parser.add_argument("--image")
    args = parser.parse_args()
    if args.mode == "docker":
        if not args.image:
            parser.error("docker mode requires --image")
        run_docker(args.image)
    elif args.mode == "trusted":
        trusted_runtime()
    else:
        workflow_runtime()
