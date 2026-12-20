"""Package tracked runtime files at one exact Git revision. Never sign or deploy."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from siyu_guard.software_release import COLLECTOR, application_tree_digest, verified, version


def build(repo: Path, commit: str, output: Path):
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("An exact Git commit is required")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args])

    if git("rev-parse", commit + "^{commit}").decode().strip() != commit:
        raise ValueError("Not a commit")
    manifest = git("show", commit + ":manifest.json")
    number = json.loads(manifest)["version"]
    version(number)
    output.mkdir(parents=True, exist_ok=True)
    artifact = (output / f"{COLLECTOR}-{number}.zip").resolve()
    files = ["manifest.json", "background.js", "operations-mode.js", "operations-ui.js",
             "popup.css", "popup.html", "popup.js", "content", "lib"]
    entries = git("ls-tree", "-rz", commit, "--", *files).decode().split("\0")
    with tempfile.TemporaryDirectory(dir=output) as temp:
        folder = Path(temp)
        with zipfile.ZipFile(artifact, "x") as archive:
            for entry in filter(None, entries):
                blob, name = entry.split("\t", 1)
                if (not blob.startswith("100644 blob ") or "\\" in name or ":" in name
                        or not re.fullmatch(r"(?:lib/|content/)?[a-z0-9.-]+\.(?:js|css|html|json)", name)):
                    raise ValueError("Unexpected extension resource")
                data = git("cat-file", "blob", blob.split()[-1])
                archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
                path = folder / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(data)
        tree = application_tree_digest(folder)
        digest = hashlib.sha256(manifest).hexdigest()
        if not tree or not verified(folder, dict(product=COLLECTOR, version=number,
                                                 installTreeSha256=tree, manifestSha256=digest)):
            raise ValueError("Extension not verified")
    return dict(Product=COLLECTOR, Revision=commit, Version=number, Artifact=str(artifact),
                Directory=str((output / "signed").resolve()), ManifestHash=digest, InstallHash=tree,
                ApprovedSha256=hashlib.sha256(artifact.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("commit")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.repo, args.commit, args.output)))
