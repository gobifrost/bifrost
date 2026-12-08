"""Keep the API images on one digest-pinned Node and npm toolchain."""

from pathlib import Path
import re


def _read_dockerfile(name: str) -> str:
    for directory in (Path("/app/api"), Path(__file__).resolve().parents[2]):
        path = directory / name
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError(name)


def test_api_images_share_the_digest_pinned_node_and_npm_toolchain():
    toolchains = []
    for name in ("Dockerfile", "Dockerfile.dev"):
        dockerfile = _read_dockerfile(name)
        stages = re.findall(
            r"^FROM (node:[^\s@]+@sha256:[a-f0-9]{64}) AS node-toolchain$",
            dockerfile,
            re.MULTILINE,
        )
        assert len(stages) == 1, name
        toolchains.extend(stages)
        assert "libatomic1" in dockerfile, name
        assert "COPY --from=node-toolchain /usr/local/bin/node /usr/local/bin/node" in dockerfile, name
        npm_path = "/usr/local/lib/node_modules/npm"
        assert f"COPY --from=node-toolchain {npm_path} {npm_path}" in dockerfile, name
        assert "ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm" in dockerfile, name
        assert "ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx" in dockerfile, name

    assert toolchains[0] == toolchains[1]
