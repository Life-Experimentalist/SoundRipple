"""Where the landing page's web address and repository address live.

The files in site/ carry the two addresses below literally. They are
placeholders until the real ones exist. This script keeps them in one place
(tools/site_config.json) and swaps them everywhere in site/ and deploy/install.sh in one go.

Show the current values and how often each is used:
    python tools/site_config.py
Set the real ones (no trailing slash):
    python tools/site_config.py --domain https://example.org --repo https://github.com/someone/soundripple
"""
import argparse
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "site_config.json"
SITE = HERE.parent / "site"
SUFFIXES = {".html", ".txt", ".xml"}


def files():
    site = [p for p in sorted(SITE.rglob("*")) if p.is_file() and p.suffix in SUFFIXES]
    return site + [HERE.parent / "deploy" / "install.sh"]


def count(text):
    return sum(p.read_text(encoding="utf-8").count(text) for p in files())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--domain", help="where the site will be served, e.g. https://example.org")
    parser.add_argument("--repo", help="the public repository, e.g. https://github.com/someone/soundripple")
    args = parser.parse_args()
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    for key, new in (("domain", args.domain), ("repo", args.repo)):
        if not new:
            continue
        new = new.rstrip("/")
        if not new.startswith("https://"):
            raise SystemExit(f"--{key} must start with https://")
        old = config[key]
        for path in files():
            text = path.read_text(encoding="utf-8")
            if old in text:
                path.write_text(text.replace(old, new), encoding="utf-8", newline="")
        config[key] = new
    CONFIG.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    for key in ("domain", "repo"):
        print(f"{key}: {config[key]} (used {count(config[key])} times)")


if __name__ == "__main__":
    main()
