"""Build the developer wheel from the SDK and its runtime dependencies only."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "__init__.py", "sdk/*.py", "sdk/answer_review/*.py", "core/__init__.py", "core/contracts.py",
    "core/answer_review.py", "core/field_result.py", "core/grounding.py",
    "core/evidence.py", "core/judge.py", "core/provenance.py", "core/reporting.py", "core/answer_privacy.py",
    "core/source_answer.py", "core/source_comparison.py", "core/schemas/*/*.json",
    "service/__init__.py", "service/settings.py", "service/ingress.py",
)


def stage(folder: Path) -> str:
    """Keep the release tied to the actual shipped files, including uncommitted local builds."""
    package = ROOT / "src/redrag"
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))
    metadata = project["project"]
    build = project["build-system"]
    linked = metadata["optional-dependencies"]["linked"]
    requirements = metadata["dependencies"]
    digest = sha256(json.dumps([build, requirements, linked, metadata["requires-python"]]).encode())
    for pattern in MODULES:
        selected = sorted(package.glob(pattern))
        if not selected:
            raise ValueError("missing_sdk_module")
        for path in selected:
            name = path.relative_to(ROOT)
            body = path.read_bytes()
            digest.update(name.as_posix().encode() + b"\0" + sha256(body).digest())
            dest = folder / name
            dest.parent.mkdir(exist_ok=True, parents=True)
            dest.write_bytes(body)
    version = metadata["version"] + "+sdk." + digest.hexdigest()[:16]
    (folder / "pyproject.toml").write_text(f"""[build-system]
requires = {json.dumps(build["requires"])}
build-backend = {json.dumps(build["build-backend"])}

[project]
name = "redrag"
version = "{version}"
requires-python = {json.dumps(metadata["requires-python"])}
dependencies = {json.dumps(requirements)}

[project.optional-dependencies]
linked = {json.dumps(linked)}

[tool.setuptools.packages.find]
where = ["src"]
namespaces = false

[tool.setuptools.package-data]
"redrag.core" = ["schemas/*/*.json"]
""", encoding="utf8")
    return version


def build(output: Path, *, offline: bool = False) -> Path:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        version = stage(directory)
        subprocess.run(["uv", "build", "--wheel", "--quiet", "--out-dir", str(output),
                        *(["--offline"] if offline else [])], cwd=directory, check=True, timeout=180)
    wheel = output / f"redrag-{version}-py3-none-any.whl"
    if not wheel.is_file():
        raise ValueError("missing_sdk_wheel")
    return wheel


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("dist/sdk"))
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    print(build(args.out_dir, offline=args.offline))
