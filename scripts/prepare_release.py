#!/usr/bin/env python3
"""Build the nb-dl source archive and Homebrew formula from this repository."""

import argparse
import gzip
import hashlib
import io
import tarfile
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/mrkolby/homebrew-nb-dl"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", type=Path, metavar="TAP_DIR", help="Write a test tap with a local source archive")
    args = parser.parse_args()

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    archive_name = f"nb-dl-{version}"
    destination = args.local.resolve() if args.local else ROOT
    if args.local and (destination == ROOT or destination.is_relative_to(ROOT)):
        parser.error("choose a test tap directory outside this repository")
    archive_dir = destination if args.local else ROOT / "dist"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive = archive_dir / f"{archive_name}.tar.gz"
    files = [
        ROOT / "README.md", ROOT / "LICENSE", ROOT / "pyproject.toml",
        *sorted((ROOT / "nb_dl").glob("*.py")),
    ]
    with (
        archive.open("wb") as stream,
        gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as bundle,
    ):
        for path in files:
            content = path.read_bytes()
            entry = tarfile.TarInfo(f"{archive_name}/{path.relative_to(ROOT).as_posix()}")
            entry.size = len(content)
            bundle.addfile(entry, io.BytesIO(content))

    url = archive.as_uri() if args.local else f"{REPOSITORY}/releases/download/v{version}/{archive.name}"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    source = f'url "{url}"\n  sha256 "{digest}"'
    template = (ROOT / "scripts/nb-dl.rb.in").read_text(encoding="utf-8")
    formula = destination / "Formula/nb-dl.rb"
    formula.parent.mkdir(parents=True, exist_ok=True)
    formula.write_text(template.replace("@SOURCE@", source).replace("@VERSION@", version), encoding="utf-8")
    print(f"Archive: {archive}")
    print(f"Formula: {formula}")


if __name__ == "__main__":
    main()
