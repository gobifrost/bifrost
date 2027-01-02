"""Local provider fixture for the platform-job integration suite.

The fixture retains the scheduler suite's HTTP OAuth, embeddings, and MCP
responses while adding a local TLS video provider. The container-only DNS alias
preserves the production OpenRouter hostname checks; a generated short-lived
certificate preserves TLS verification. No external provider request or real
credential is involved.
"""

from __future__ import annotations

import base64
import hashlib
import json
import ssl
import threading
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from scripts import scheduler_fixture_server

WORKLOAD_CLIENT_ID = "fixture-workload-client"
WORKLOAD_TOKEN_PATH = "/oauth/token"
WORKLOAD_SCOPE = "reports.read reports.write"
WORKLOAD_FIXTURE_PAYLOAD = base64.urlsafe_b64encode(json.dumps({
    "iss": "https://issuer.example.test",
    "sub": "system:serviceaccount:bifrost:api-fixture",
}).encode()).decode().rstrip("=")
WORKLOAD_FIXTURE_ASSERTION = f"eyJhbGciOiJSUzI1NiJ9.{WORKLOAD_FIXTURE_PAYLOAD}.c3ludGhldGlj"

VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


class VideoHandler(scheduler_fixture_server.FixtureHandler):
    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/videos":
            super().do_POST()
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        if self.headers.get("Authorization") != "Bearer fixture-key" or not body.get("prompt"):
            self._json(400, {"error": "invalid_fixture_request"})
            return
        self._json(200, {"id": uuid4().hex})

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/v1/videos/"):
            if "/content?" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(VIDEO_BYTES)))
                self.end_headers()
                self.wfile.write(VIDEO_BYTES)
            else:
                self._json(200, {"status": "completed", "usage": {
                    "prompt_tokens": 3, "completion_tokens": 5, "cost": 0,
                }})
            return
        super().do_GET()


class OAuthAssertionFixtureHandler(scheduler_fixture_server.FixtureHandler):
    def do_POST(self) -> None:  # noqa: N802
        values = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode())
        if self.path == "/private-key/token":
            try:
                client_id = values["client_id"][0]
                claims = jwt.decode(
                    values["client_assertion"][0], self.oauth_public_keys[client_id],
                    algorithms=["RS256", "PS256"], issuer=client_id, subject=client_id,
                    audience="https://fixture-oauth.example.test/private-key/token",
                    options={"require": ["exp", "iat", "jti", "sub"]},
                )
                if (
                    values.get("grant_type") != ["client_credentials"]
                    or values.get("client_assertion_type") != ["urn:ietf:params:oauth:client-assertion-type:jwt-bearer"]
                    or "client_secret" in values
                    or claims["exp"] - claims["iat"] > 60
                ):
                    raise ValueError
            except (KeyError, ValueError, jwt.PyJWTError):
                self._json(401, {"error": "invalid_client"})
                return
            self._json(200, {"access_token": uuid4().hex, "expires_in": 300})
            return
        if self.path == "/personal/token":
            # The test issuer returns the S256 challenge as its one-time test code.
            verifier = values.get("code_verifier", [""])[0]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            redirect = values.get("redirect_uri", [""])[0]
            instance = redirect.rsplit("/", 1)[-1]
            expected = {
                "grant_type": ["authorization_code"],
                "code": [challenge],
                "code_verifier": [verifier],
                "client_id": [f"http://localhost:3000/api/integrations/{instance}/personal/oauth/client-metadata.json"],
                "redirect_uri": [f"http://localhost:3000/oauth/personal/{instance}"],
                "scope": ["profile.read"],
                "resource": ["https://profile.example.test"],
            }
            if len(verifier) < 43 or values != expected:
                self._json(400, {"error": "invalid_grant"})
                return
            self._json(200, {"access_token": "fixture-profile-access", "expires_in": 3600, "scope": "profile.read"})
            return
        if self.path != WORKLOAD_TOKEN_PATH or values != {
            "grant_type": ["client_credentials"],
            "client_id": [WORKLOAD_CLIENT_ID],
            "scope": [WORKLOAD_SCOPE],
            "client_assertion_type": ["urn:ietf:params:oauth:client-assertion-type:jwt-bearer"],
            "client_assertion": [WORKLOAD_FIXTURE_ASSERTION],
        }:
            self._json(400, {"error": "invalid_fixture_request"})
            return
        self._json(200, {"access_token": "fixture-entra-access", "expires_in": 3600})


def _serve_oauth_assertion_fixture(context: ssl.SSLContext, directory: Path) -> ThreadingHTTPServer:
    directory.mkdir(exist_ok=True)
    (directory / "assertion.jwt").write_text(WORKLOAD_FIXTURE_ASSERTION)
    server = ThreadingHTTPServer(("0.0.0.0", 443), OAuthAssertionFixtureHandler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    directory = Path("/fixture-tls")
    directory.mkdir(exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture.openrouter.ai")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=2))
                   .add_extension(x509.SubjectAlternativeName([
                       x509.DNSName("fixture.openrouter.ai"),
                       x509.DNSName("fixture-oauth.example.test"),
                   ]), False)
                   .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
                   .sign(key, hashes.SHA256()))
    key_path = directory / "key.pem"
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    key_path.chmod(0o600)
    cert_path = directory / "cert.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    default_ca = ssl.get_default_verify_paths().cafile
    assert default_ca is not None
    (directory / "trust.pem").write_bytes(Path(default_ca).read_bytes() + cert_path.read_bytes())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert_path, key_path)
    tls_server = ThreadingHTTPServer(("0.0.0.0", 8443), VideoHandler)
    tls_server.socket = context.wrap_socket(tls_server.socket, server_side=True)
    threading.Thread(target=tls_server.serve_forever, daemon=True).start()
    assertion_fixture = _serve_oauth_assertion_fixture(context, Path("/oauth-assertion-fixture"))
    try:
        scheduler_fixture_server.main()
    finally:
        tls_server.shutdown()
        tls_server.server_close()
        assertion_fixture.shutdown()
        assertion_fixture.server_close()


if __name__ == "__main__":
    main()
