"""Makes a release folder that install.ps1 can install from.

    python tools/make_release.py OUT_FOLDER [--repo OWNER/NAME] [--apk path]

It packs only what is committed, from windows/, relay/, LICENSE and install.ps1.
It uploads nothing.
"""
import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKED = ["windows", "relay", "LICENSE", "install.ps1"]
# git keeps these out already. Checked again, because a release is meant for other people.
SECRET_NAMES = {"credentials.json", "relay.env", "tunnel.json", "cloudflared.yml", "pair_pin.txt", "settings.json"}
DEFAULT_SOURCE_LINE = '$DefaultSource = ""'


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


def make(out, repo=None, apk=None):
    if repo and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise SystemExit("--repo has to look like OWNER/NAME")
    data = git("archive", "--format=zip", "HEAD", *PACKED)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        secret = [name for name in archive.namelist() if Path(name).name in SECRET_NAMES]
        if secret:
            raise SystemExit(f"Refusing to pack {', '.join(secret)}")
        api = archive.read("windows/api.py").decode()
        script = archive.read("install.ps1").decode()
    version = re.search(r'^VERSION = "([\d.]+)"', api, re.M).group(1)

    if repo:
        if DEFAULT_SOURCE_LINE not in script:
            raise SystemExit("install.ps1 has no default source line to fill in")
        url = f"https://github.com/{repo}/releases/latest/download"
        script = script.replace(DEFAULT_SOURCE_LINE, f'$DefaultSource = "{url}"')

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "soundripple-source.zip").write_bytes(data)
    info = {"version": version, "sha256": hashlib.sha256(data).hexdigest()}
    (out / "version.json").write_text(json.dumps(info), encoding="ascii")
    (out / "install.ps1").write_text(script, encoding="ascii", newline="\r\n")
    if apk:
        shutil.copyfile(apk, out / f"SoundRipple-{version}.apk")
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out")
    parser.add_argument("--repo", help="GitHub repository the release will be published in")
    parser.add_argument("--apk", help="Android APK to put beside it")
    args = parser.parse_args()
    version = make(args.out, args.repo, args.apk)
    print(f"Release {version} is in {args.out}")
    if args.repo:
        print(f"One line install, once published:\n  irm https://github.com/{args.repo}"
              "/releases/latest/download/install.ps1 | iex")
