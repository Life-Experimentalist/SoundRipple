"""Writes THIRD_PARTY_LICENSES.txt for the Windows exe and the Android APK.

    python tools/third_party_licenses.py windows <PyInstaller build folder>
    python tools/third_party_licenses.py android

Run it again after any dependency change. Every license text is copied from a file on
this machine; a text that cannot be found is listed as MISSING. The versions and file
paths in the hand-written tables below must be rechecked after an upgrade.
"""
import ast
import glob
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home()
JDK = Path(os.environ.get("JAVA_HOME", "C:/Program Files/Eclipse Adoptium/jdk-17.0.18.8-hotspot"))
GIT = Path("C:/Program Files/Git/mingw64/share/licenses")
CARGO = HOME / ".cargo/registry/src"
TEXTS = REPO / "tools/license_texts"
GRADLE = Path("C:/Android/gradle-8.9/bin/gradle.bat")
RULE = "=" * 78


def read(path):
    text = Path(path).read_bytes().decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").strip("\n")


class Report:
    """Collects sections. A text that was already printed is referred to, not repeated."""

    def __init__(self):
        self.lines, self.printed, self.missing = [], {}, []

    def add(self, *lines):
        self.lines += lines

    def section(self, title, *lines):
        self.add("", RULE, title, RULE, *lines)

    def text(self, label, body, origin):
        key = " ".join(body.split())
        if key in self.printed:
            self.add("", f"--- {label}: same text as \"{self.printed[key]}\" above.")
            return
        self.printed[key] = label
        self.add("", f"--- {label}", f"--- copied from: {origin}", "", body)

    def file(self, label, path, origin=None):
        path = Path(path)
        if not path.is_file():
            self.gap(label, f"expected file not found: {path.name}")
            return
        self.text(label, read(path), origin or shown(path))

    def gap(self, what, why):
        self.missing.append(f"{what}: {why}")
        self.add("", f"MISSING: {what}: {why}")

    def write(self, out, head):
        gaps = ["", RULE, "MISSING LICENSE TEXTS AND NOTICES", RULE]
        gaps += [f"- {m}" for m in self.missing] or ["- none"]
        out.write_text("\n".join(head + gaps + self.lines) + "\n", encoding="utf-8", newline="\r\n")
        print(f"wrote {out} ({len(self.missing)} MISSING)")


def shown(path):
    """A file path without the user's folder name."""
    p = Path(path).as_posix()
    for prefix, name in [(REPO.as_posix(), "<repo>"), (HOME.as_posix(), "<home>")]:
        if p.lower().startswith(prefix.lower()):
            return name + p[len(prefix):]
    return p


def crate_dir(name, version):
    """A local copy of a Rust crate: this version if present, else another one.

    tools/license_texts/crates/NAME-VERSION holds the license files of crates that the local
    cargo cache lacks, copied unchanged from the crate's own .crate archive on crates.io
    (https://static.crates.io/crates/NAME/NAME-VERSION.crate)."""
    exact = glob.glob(f"{CARGO.as_posix()}/*/{name}-{version}") or glob.glob(f"{(TEXTS / 'crates').as_posix()}/{name}-{version}")
    other = sorted(glob.glob(f"{CARGO.as_posix()}/*/{name}-[0-9]*"))
    found = exact or other[-1:]
    return Path(found[0]) if found else None


# ---------------------------------------------------------------- Windows

def toc_entries(build):
    entries = {}

    def walk(node):
        if isinstance(node, tuple) and len(node) == 3 and all(isinstance(i, str) for i in node):
            entries[(node[0], node[2])] = node[1].replace("\\", "/")
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)

    for name in ("PYZ-00.toc", "PKG-00.toc", "EXE-00.toc"):
        walk(ast.literal_eval((build / name).read_text(encoding="utf-8")))
    return entries


def classify(entries, build):
    """Sorts every bundled file into a bucket. Fails if one fits nowhere."""
    norm = lambda p: os.path.normcase(os.path.normpath(p))
    site = {re.match(r"(.*?/site-packages)/", p).group(1) for p in entries.values() if "/site-packages/" in p}
    owner, dists = {}, {}
    for folder in sorted(site):
        for dist in importlib.metadata.distributions(path=[folder]):
            name = dist.metadata["Name"]
            dists[name] = (dist, Path(folder))
            for f in dist.files or []:
                owner[norm(f"{folder}/{f}")] = name
    python = next(Path(p).parent for (n, _), p in entries.items() if n == "python313.dll")
    used, other, unknown = {}, {"app": [], "cpython": [], "microsoft": [], "generated": []}, []
    for (name, kind), path in sorted(entries.items()):
        base = name.lower()
        if norm(path) in owner:
            used.setdefault(owner[norm(path)], []).append((name, kind, path))
        elif base.startswith(("api-ms-win-", "ucrtbase", "msvcp140", "vcruntime140")):
            other["microsoft"].append((name, path))
        elif norm(path).startswith(norm(python) + os.sep):
            other["cpython"].append((name, path))
        elif norm(path).startswith(norm(build) + os.sep):
            if base.startswith("pyimod"):
                used.setdefault("pyinstaller", []).append((name, kind, path))
            else:
                other["generated"].append((name, path))
        elif norm(path).startswith((norm(REPO / "windows"), norm(REPO / "relay"))):
            other["app"].append((name, path))
        elif path in ("-", "") and (kind == "OPTION" or name.split(".")[0] in ("google", "pyatv", "setuptools")):
            other["generated"].append((name, path))
        else:
            unknown.append((name, kind, path))
    if unknown:
        sys.exit(f"bundled files with no known owner, add them to the script: {unknown}")
    return used, dists, other, python


def source_url(meta):
    urls = dict(u.split(", ", 1) for u in meta.get_all("Project-URL", []))
    for want in ("source", "source code", "sources", "repository", "code", "github", "homepage"):
        for key, url in urls.items():
            if key.lower() == want:
                return url
    return meta.get("Home-page") or "not recorded in the package metadata"


def license_name(meta):
    text = meta.get("License-Expression") or (meta.get("License") or "").split("\n")[0]
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier", []) if c.startswith("License")]
    return text.strip() or ", ".join(classifiers) or "see the license text below"


def dist_license_files(dist):
    """License, notice and author files that the package itself ships."""
    found = []
    for f in dist.files or []:
        rel = str(f).replace("\\", "/")
        leaf = rel.split("/")[-1]
        if leaf.endswith((".py", ".pyc", ".json")):
            continue
        if (re.match(r"(licen[sc]e|copying|notice|authors)", leaf, re.I) or "/licenses/" in rel
                or leaf.endswith("_LICENSE.txt")):
            found.append(rel)
    return sorted(found)


def vendored_in_exe(folder, paths):
    """The packages that setuptools carries in _vendor and that are really in the exe."""
    flat = lambda s: s.replace(".", "_").replace("/", "_") + "_"
    inside = [flat(p.split("/setuptools/_vendor/")[1]) for p in paths if "/setuptools/_vendor/" in p]
    for info in sorted((folder / "setuptools/_vendor").glob("*.dist-info")):
        if any(p.startswith(flat(info.name.split("-")[0])) for p in inside):
            yield info, importlib.metadata.PathDistribution(info)


APACHE = REPO / "LICENSE"
# Texts that an installed package does not ship, copied unchanged from the upstream project into
# tools/license_texts. Key: package name and installed version. Value: file and where it came from.
PACKAGE_FALLBACK = {
    ("proxy_tools", "0.1.0"): [
        ("proxy_tools-LICENSE.txt",
         "https://github.com/jtushman/proxy_tools, LICENSE.txt on the master branch (last change 2014)")],
}
LGPL_NOTICE = """\
NOTICE ABOUT THE LGPL PARTS

This program contains these libraries under the GNU Lesser General Public License,
version 2.1 or later:

- zeroconf {zeroconf} (python-zeroconf): finds devices on the local network.
  Source: https://github.com/python-zeroconf/python-zeroconf
- soxr {soxr} (python-soxr): the Python wrapper for the audio resampler.
  Source: https://github.com/dofuuz/python-soxr
- libsoxr (SoX Resampler Library): the resampler itself, built into soxr_ext.pyd.
  Source address given by python-soxr: https://github.com/dofuuz/soxr
  (original project: https://sourceforge.net/projects/soxr/)

Their copyright notices and the LGPL text are further down. You may replace any of
these libraries with a modified version that works with this program, and you may
modify the program for your own use for that purpose, including reverse engineering
needed to debug such changes. SoundRipple's own license does not limit this.

The exe is one file made with PyInstaller. To rebuild it with a changed library you
need the SoundRipple application source (the windows and relay folders) and its
build script, windows/build.ps1. SoundRipple itself is under the Apache License 2.0
(see the LICENSE file).

This file does not include the source code of SoundRipple or of these libraries."""


def windows(build):
    entries = toc_entries(build)
    used, dists, other, python = classify(entries, build)
    version = lambda n: dists[n][0].version
    report, index = Report(), []

    report.section("PYTHON PACKAGES")
    for name in sorted(used, key=str.lower):
        dist, folder = dists[name]
        meta = dist.metadata
        lic, url = license_name(meta), source_url(meta)
        notes = []
        if name == "proxy_tools":
            lic = "BSD (the metadata says MIT, but the source file and the project's LICENSE.txt say BSD)"
            notes = ["The metadata (License field and classifier) says MIT. The docstring in",
                     "proxy_tools/__init__.py says \":license: BSD, see LICENSE for more details\" and",
                     "\":copyright: (c) 2013 by Armin Ronacher (adapted by Jonathan Tushman 2014)\".",
                     "The package ships no LICENSE file. The project's GitHub repository has LICENSE.txt,",
                     "a BSD license for Armin Ronacher (2013) and Jonathan Tushman (2014), copied below",
                     "unchanged, including a stray text fragment at its end and its placeholder",
                     "\"<COPYRIGHT HOLDER>\". It was taken from the master branch, not matched to the 0.1.0",
                     "release."]
        if name == "pyinstaller":
            notes = ["Only the bootloader (the exe's start program, which contains zlib), the loader",
                     "modules and the run-time hooks are in the exe. COPYING.txt below gives their",
                     "terms and exceptions."]
        if name == "pyinstaller-hooks-contrib":
            notes = ["Only a run-time hook (pyi_rth_cryptography_openssl) is in the exe."]
        if name == "packaging":
            notes = ["Comes from the temporary build environment, not from the app's own."]
        if name == "pywebview":
            lic = "BSD 3-Clause"
        index.append((name, dist.version, lic))
        report.section(f"{name} {dist.version}", f"License: {lic}", f"Source: {url}", *notes)
        files = [f for f in dist_license_files(dist) if "/_vendor/" not in f]
        for rel in files:
            report.file(f"{name}: {rel}", folder / rel, f"installed package file {rel}")
        fallback = PACKAGE_FALLBACK.get((name, dist.version), [])
        for fname, origin in fallback:
            report.file(f"{name}: {fname}", TEXTS / fname, origin)
        if not files and not fallback:
            report.gap(f"{name} {dist.version} license text", "the installed package ships no license file")
        if name == "certifi":
            report.add("", "certifi's cacert.pem is under the Mozilla Public License 2.0. The full MPL 2.0",
                       "text follows. Its source is the certifi repository named above.")
            report.text("Mozilla Public License 2.0", mpl_text(), "JDK legal/java.base/public_suffix.md")

    report.section("PACKAGES CARRIED INSIDE SETUPTOOLS")
    paths = [p for _, _, p in used["setuptools"]]
    for info, dist in vendored_in_exe(dists["setuptools"][1], paths):
        meta = dist.metadata
        name, lic = meta["Name"], license_name(meta)
        index.append((f"{name} (inside setuptools)", dist.version, lic))
        report.section(f"{name} {dist.version} (inside setuptools)", f"License: {lic}",
                       f"Source: {source_url(meta)}")
        files = sorted(f for f in info.rglob("*") if f.is_file() and
                       re.match(r"(licen[sc]e|copying|notice|authors)", f.name, re.I))
        for f in files:
            rel = f.relative_to(dists["setuptools"][1]).as_posix()
            report.file(f"{name}: {rel}", f, f"installed package file {rel}")
        if not files:
            report.gap(f"{name} {dist.version} license text", "setuptools ships no license file for it")

    report.section("PYTHON AND THE C LIBRARIES THAT COME WITH IT")
    bundled = sorted(n for n, _ in other["cpython"] if n.lower().endswith((".dll", ".pyd")))
    py = "3.13.13"
    index.append(("CPython", py, "PSF License 2.0 and others"))
    report.section(f"CPython {py} (interpreter, standard library; build installed by uv)",
                   "License: PSF License Version 2 and the older Python licenses",
                   "Source: https://www.python.org/ (address not checked against a source download)",
                   "Files in the exe: base_library.zip, standard library modules and",
                   *[f"  {n}" for n in bundled])
    report.file("CPython LICENSE.txt (includes the bzip2 license and Microsoft conditions)",
                python / "LICENSE.txt")
    for title, ver, lic, url, files in [
        ("OpenSSL (libssl-3-x64.dll, libcrypto-3-x64.dll)", "3.5.6", "Apache License 2.0",
         "https://github.com/openssl/openssl", [GIT / "openssl/LICENSE"]),
        ("libffi (libffi-8.dll)", "version 8 interface, release not determined", "MIT",
         "https://github.com/libffi/libffi", [GIT / "libffi/LICENSE"]),
        ("bzip2 (inside _bz2.pyd)", "version not checked", "bzip2 license (in CPython LICENSE.txt above)",
         "https://sourceware.org/bzip2/", [GIT / "bzip2/LICENSE"]),
        ("liblzma from XZ Utils (inside _lzma.pyd)", "version not determined", "0BSD (older releases: public domain)",
         "https://github.com/tukaani-project/xz", [GIT / "xz/COPYING", GIT / "xz/COPYING.0BSD"]),
        ("zlib (inside python313.dll and the PyInstaller bootloader)", "1.3.1 (Python), 1.3.2 (bootloader)",
         "zlib license", "https://zlib.net/", [GIT / "zlib/LICENSE"]),
        ("Expat (inside pyexpat.pyd and _elementtree.pyd)", "2.7.5", "MIT",
         "https://github.com/libexpat/libexpat", [GIT / "expat/COPYING"]),
    ]:
        index.append((title.split(" (")[0], ver, lic))
        extra = []
        if title.startswith("libffi"):
            extra = ["The cffi package's _cffi_backend.pyd imports no libffi DLL and seems to have its",
                     "own copy built in (judged from the file's contents; release not determined)."]
        report.section(f"{title}", f"Version: {ver}", f"License: {lic}",
                       f"Source: {url} (address not checked)", *extra,
                       "The text below is the copy installed with Git for Windows, which may be for a",
                       "different release of this library.")
        for f in files:
            report.file(f"{title.split(' (')[0]}: {f.name}", f)

    index.append(("libmpdec", "4.0.0", "BSD 2-Clause"))
    report.section("libmpdec 4.0.0 (inside _decimal.pyd)", "License: BSD 2-Clause",
                   "Source: https://www.bytereef.org/mpdecimal/ (address not checked)",
                   "CPython 3.13.13 builds _decimal against mpdecimal-4.0.0 on Windows",
                   "(PCbuild/get_externals.bat), the version named here. The text is COPYRIGHT.txt of that release.")
    report.file("libmpdec 4.0.0: COPYRIGHT.txt", TEXTS / "libmpdec-4.0.0-COPYRIGHT.txt",
                "https://github.com/python/cpython-source-deps, tag mpdecimal-4.0.0, file COPYRIGHT.txt")
    report.section("Other code built into CPython (Unicode data, expat, zlib and similar)",
                   "CPython lists the licenses of code it incorporates in its documentation file",
                   "Doc/license.rst. That file is not part of this Python install, so the section",
                   "\"Licenses and Acknowledgements for Incorporated Software\" is copied below from the",
                   "CPython 3.13.13 source. It is a list for all CPython builds: some entries may not apply",
                   "to this Windows build, and its libmpdec entry is for the older 2.5.1 that CPython",
                   "carries in its own source tree (this build uses 4.0.0, above).")
    report.file("CPython 3.13.13 Doc/license.rst: Licenses and Acknowledgements for Incorporated Software",
                TEXTS / "cpython-3.13.13-incorporated-software.rst",
                "https://github.com/python/cpython, tag v3.13.13, Doc/license.rst, from that section heading to the end")

    report.section("NATIVE LIBRARIES INSIDE THE PYTHON PACKAGES")
    sp = dists["soxr"][1]
    index.append(("PortAudio", "19.7.0-devel", "MIT style"))
    report.section("PortAudio V19.7.0-devel (built into _portaudiowpatch.pyd)",
                   "License: MIT style, with non-binding requests (Copyright (c) 1999-2006 Ross Bencina and Phil Burk)",
                   "Source: http://portaudio.com ; the PyAudioWPatch package above is built from it",
                   "(see https://github.com/s0d3s/PyAudioWPatch/ for the exact build, not checked).",
                   "The version string is from the .pyd. The text is LICENSE.txt from the portaudio_v19 folder of",
                   "the PyAudioWPatch repository, which is the same as the LICENSE.txt in PortAudio's own repository.")
    report.file("PortAudio: LICENSE.txt", TEXTS / "portaudio-LICENSE.txt",
                "https://github.com/s0d3s/PyAudioWPatch, portaudio_v19/LICENSE.txt")
    index.append(("PyAudio", "0.2.14 text", "MIT"))
    report.section("PyAudio (the Python bindings that PyAudioWPatch is a fork of)",
                   "License: MIT. Copyright (c) 2006 Hubert Pham.",
                   "Source: https://people.csail.mit.edu/hubert/pyaudio/",
                   "PyAudioWPatch's README says PyAudio is under the MIT License, but the LICENSE.txt that the",
                   "package ships (above) is an Apache 2.0 notice for S0D3S only. The MIT text below is PyAudio's",
                   "own LICENSE.txt from the PyAudio 0.2.14 source archive on PyPI; which PyAudio release",
                   "PyAudioWPatch was forked from was not determined.")
    report.file("PyAudio: LICENSE.txt", TEXTS / "PyAudio-0.2.14-LICENSE.txt",
                "PyAudio-0.2.14.tar.gz on PyPI, file LICENSE.txt")
    index.append(("libsoxr", "0.1.3 (as named in soxr_ext.pyd)", "LGPL 2.1 or later"))
    report.section("libsoxr and PFFFT (built into soxr_ext.pyd)", "License: LGPL 2.1 or later; PFFFT has its own",
                   "Source: https://github.com/dofuuz/soxr",
                   "The texts are in the soxr package section above: COPYING.LGPL,",
                   "LICENSE-libsoxr.txt and LICENSE-PFFFT.txt.")
    index.append(("nanobind", "version not determined", "BSD 3-Clause"))
    report.section("nanobind (built into soxr_ext.pyd)", "License: BSD 3-Clause",
                   "Source: https://github.com/wjakob/nanobind",
                   "The nanobind release inside soxr_ext.pyd was not determined. The texts below are the",
                   "LICENSE files from the default branches of the nanobind repository and of robin-map (the",
                   "library nanobind carries in ext/robin_map, a git submodule). They were not compared with",
                   "the exact releases that were built in, so a copyright year may differ.")
    report.file("nanobind: LICENSE", TEXTS / "nanobind-LICENSE.txt",
                "https://github.com/wjakob/nanobind, file LICENSE")
    report.file("robin-map (inside nanobind): LICENSE", TEXTS / "robin-map-LICENSE.txt",
                "https://github.com/Tessil/robin-map, file LICENSE")
    index.append(("miniaudio C library and stb_vorbis", "version not determined", "see miniaudio package"))
    report.section("miniaudio C library and stb_vorbis (built into _miniaudio.pyd)",
                   "Source: https://github.com/dr-soft/miniaudio/ and https://github.com/irmen/pyminiaudio",
                   "Covered by the LICENSE file in the miniaudio package section above.",
                   "Other single-file decoders that pyminiaudio may compile in were not checked.")
    report.section("OpenBLAS, LAPACK and the GCC runtime (numpy.libs/libscipy_openblas64_*.dll)",
                   "Source: https://github.com/OpenMathLib/OpenBLAS/",
                   "Covered, with the GPL 3 and GCC Runtime Library Exception texts, by numpy's",
                   "LICENSE.txt in the numpy package section above.")
    index.append(("OpenBLAS, LAPACK, GCC runtime", "as shipped by numpy", "BSD; GPL 3 with GCC exception"))

    sbom = json.loads(read(next(dists["cryptography"][1].glob("cryptography-*.dist-info/sboms/sbom.json"))))
    ssl = sbom["components"][0]
    index.append(("OpenSSL (in cryptography)", ssl["version"], "Apache License 2.0"))
    report.section(f"OpenSSL {ssl['version']} (built into cryptography's _rust.pyd)", "License: Apache License 2.0",
                   f"Source: {ssl['externalReferences'][0]['url']}")
    report.file("OpenSSL: LICENSE", GIT / "openssl/LICENSE")

    driverjs(report, index)
    webview2(report, index)
    rust(report, index, dists)

    report.section("MICROSOFT C AND C++ RUNTIME FILES",
                   "License: Microsoft Distributable Code (Microsoft's own terms)",
                   "No source is published for these files. The conditions that the CPython build",
                   "states for Microsoft code are in the CPython LICENSE.txt above.",
                   "numpy.libs also holds a renamed copy of msvcp140.dll.",
                   "Files and the folder the build took them from:")
    for name, path in other["microsoft"]:
        where = "the Java (JDK) install" if "/Eclipse Adoptium/" in path else "the Python install"
        report.add(f"  {name} (from {where})")
    report.gap("Microsoft redistributable license terms", "no text here covers the copies taken from the Java "
               "install; the right to redistribute those copies is NOT VERIFIED")
    index.append(("Microsoft C/C++ runtime DLLs", "", "Microsoft terms (not verified)"))

    head = [
        "THIRD-PARTY LICENSES: SoundRipple for Windows (SoundRipple.exe)",
        "",
        "SoundRipple itself is under the Apache License 2.0 (see LICENSE). The parts below",
        "were written by others and keep their own licenses.",
        "",
        "The list comes from the module tables of a PyInstaller build, so it covers what",
        "that build put inside the exe. Written by tools/third_party_licenses.py.",
        "\"not verified\" and \"not checked\" mean what they say. See the MISSING list.",
        "", LGPL_NOTICE.format(zeroconf=version("zeroconf"), soxr=version("soxr")),
        "", RULE, "COMPONENTS", RULE,
        *[f"- {' '.join(filter(None, (n, v)))}: {l}" for n, v, l in index],
    ]
    report.write(REPO / "windows/THIRD_PARTY_LICENSES.txt", head)
    print({k: len(v) for k, v in other.items()}, "packages:", len(used))


def mpl_text():
    block = read(JDK / "legal/java.base/public_suffix.md").split("### MPL v2.0")[1]
    return block.split("```")[1].strip("\n")


def driverjs(report, index):
    """The one JavaScript library, copied into the repo, so PyInstaller's tables do not name it."""
    index.append(("Driver.js", "1.14.0", "MIT"))
    report.section("Driver.js 1.14.0 (the guided tour in the app window)",
                   "License: MIT. Copyright (c) Kamran Ahmed.",
                   "Source: https://github.com/nilbuild/driver.js",
                   "Files: ui/vendor/driverjs/driver.js.iife.js and driver.css, from the npm package",
                   "driver.js 1.14.0, unchanged.")
    report.file("Driver.js: license", REPO / "windows/ui/vendor/driverjs/license")


def webview2(report, index):
    index.append(("Microsoft WebView2 SDK files", "1.0.3856.49", "BSD style (Microsoft WebView2 SDK license)"))
    report.section("Microsoft Edge WebView2 SDK 1.0.3856.49 (shipped inside pywebview)",
                   "Files: Microsoft.Web.WebView2.Core.dll, Microsoft.Web.WebView2.WinForms.dll and",
                   "WebView2Loader.dll (win-x64, win-x86, win-arm64). Copyright Microsoft Corporation",
                   "(from the files' version details).",
                   "Source: NuGet package Microsoft.Web.WebView2 1.0.3856.49 (the version named in the",
                   "files' details was matched to the package; the DLLs were not compared byte for byte).",
                   "The WebView2 Runtime itself is part of Windows or installed separately and is",
                   "not in the exe.",
                   "LICENSE.txt and NOTICE.txt below are from the root of that NuGet package. The NOTICE lists",
                   "third-party components of the whole SDK package, so some of its entries may concern",
                   "parts that are not among the DLLs shipped here.")
    report.file("WebView2 SDK 1.0.3856.49: LICENSE.txt", TEXTS / "webview2-1.0.3856.49-LICENSE.txt",
                "NuGet package Microsoft.Web.WebView2 1.0.3856.49, file LICENSE.txt")
    report.file("WebView2 SDK 1.0.3856.49: NOTICE.txt", TEXTS / "webview2-1.0.3856.49-NOTICE.txt",
                "NuGet package Microsoft.Web.WebView2 1.0.3856.49, file NOTICE.txt")
    index.append(("WebBrowserInterop DLLs and pywebview-android.jar", "from pywebview", "BSD 3-Clause (pywebview's)"))
    report.section("WebBrowserInterop.x64.dll, WebBrowserInterop.x86.dll, pywebview-android.jar",
                   "These come inside the pywebview package. The DLLs carry no name or copyright",
                   "details. The jar holds com.pywebview classes.",
                   "Source: https://github.com/r0x0r/pywebview, folders interop/mshtml (WebBrowserInterop.cs and",
                   "project) and interop/android (the com.pywebview Java classes), tag 6.2.1. Neither folder has a",
                   "license file of its own, so pywebview's own LICENSE (BSD 3-Clause, above)",
                   "covers them. The binaries were not rebuilt or compared with those sources.")


def rust(report, index, dists):
    crates = {}
    for package in ("cryptography", "pydantic_core"):
        for f in dists[package][1].glob(f"{package}-*.dist-info/sboms/*.cyclonedx.json"):
            for c in json.loads(read(f))["components"]:
                lic = " ".join(x.get("expression") or x.get("license", {}).get("id", "") for x in c.get("licenses", []))
                crates.setdefault((c["name"], c["version"]), (lic, set()))[1].add(package)
    index.append(("Rust crates", f"{len(crates)} listed", "mostly MIT or Apache 2.0, listed below"))
    report.section("RUST CRATES (built into cryptography's _rust.pyd and pydantic_core's .pyd)",
                   "From the software bills of materials (SBOM) inside the two packages. They may",
                   "list tools used only while building. Source of crate NAME version V:",
                   "https://crates.io/crates/NAME/V (address pattern not checked).",
                   "Where a crate offers Apache 2.0 as one choice, Apache 2.0 is chosen here.", "")
    need = []
    for (name, ver), (lic, packages) in sorted(crates.items()):
        report.add(f"- {name} {ver} [{', '.join(sorted(packages))}]: {lic}")
        apache = "Apache-2.0" in lic and " AND " not in lic
        if not apache or "LLVM" in lic:
            need.append((name, ver, lic))
        elif "AND Unicode" in lic:
            need.append((name, ver, lic))
    report.file("Apache License 2.0 (for the crates above)", APACHE)
    report.add("", "Crates that need their own text. Where a text is taken from another crate or",
               "version, its copyright line may differ from this crate's own (not verified).")
    for name, ver, lic in need:
        if name.startswith("cryptography-"):
            continue
        if "Unicode-DFS-2016" in lic:
            block = read(JDK / "legal/java.base/unicode.md").split("```")[1].strip("\n")
            report.text(f"{name} {ver}: Unicode-DFS-2016 (the JDK's copy; its copyright years may differ)",
                        block, "JDK legal/java.base/unicode.md")
            continue
        folder = crate_dir(name, ver)
        if "Unicode" in lic and (folder is None or not (folder / "LICENSE-UNICODE").is_file()):
            folder, name_used = crate_dir("unicode-ident", "1.0.24"), "unicode-ident"
        else:
            name_used = name
        if "LLVM" in lic and lic.strip() == "Apache-2.0 WITH LLVM-exception":
            folder, name_used = crate_dir("wasi", "0.11.1+wasi-snapshot-preview1"), "wasi"
        pattern = ("LICENSE-UNICODE" if "Unicode" in lic else
                   "*LLVM*" if "LLVM" in lic else "LICENSE*")
        files = sorted(folder.glob(pattern)) if folder else []
        if "LLVM" in lic and " OR " in lic:
            continue  # Apache 2.0 or MIT can be chosen, covered above
        if not files:
            report.gap(f"Rust crate {name} {ver} ({lic}) license text", "no copy in the local crate cache")
            continue
        for f in files:
            note = "" if folder.name == f"{name}-{ver}" else f" (taken from the crate {folder.name}, not this exact one)"
            report.file(f"{name} {ver}: {f.name}{note}", f)
    report.section("Rust standard library (linked into both files above)", "License: MIT or Apache 2.0; "
                   "Apache 2.0 chosen, text above. Copyright (c) The Rust Project Contributors.",
                   "Source: https://github.com/rust-lang/rust",
                   "The compiler is named by the /rustc/<commit>/ paths inside the two files: cryptography's",
                   "_rust.pyd was built with rustc 1.98.1 (commit 48a229ce) and pydantic_core's .pyd with rustc",
                   "1.100.0 (commit 0ef1bc38). The Rust project's COPYRIGHT and LICENSE-MIT files are identical",
                   "in both of those releases and are copied below.")
    report.file("Rust 1.98.1 and 1.100.0: COPYRIGHT", TEXTS / "rust-COPYRIGHT.txt",
                "https://github.com/rust-lang/rust, file COPYRIGHT at tags 1.98.1 and 1.100.0")
    report.file("Rust 1.98.1 and 1.100.0: LICENSE-MIT", TEXTS / "rust-LICENSE-MIT.txt",
                "https://github.com/rust-lang/rust, file LICENSE-MIT at tags 1.98.1 and 1.100.0")
    report.gap("Rust standard library third-party notices", "the standard library also contains and links code "
               "from other crates (for example hashbrown, gimli, miniz_oxide); their notices are in "
               "COPYRIGHT-library.html, which ships with the Rust toolchain and was not copied for these two builds")


ANDROID_LGPL_NOTICE = """\
NOTICE ABOUT THE LGPL PART

This app contains zeroconf {zeroconf} (python-zeroconf), under the GNU Lesser General
Public License, version 2.1 or later. Casting without a relay uses it to find speakers.
Source: https://github.com/python-zeroconf/python-zeroconf
The build takes the unchanged Python files and COPYING from the published source
archive (address and SHA-256 in android/app/build.gradle), and they go into the APK
in compiled form (assets/chaquopy/app.imy).

Its copyright notices and the LGPL text are further down. You may replace it with a
modified version that works with this app, and you may modify the app for your own
use for that purpose, including reverse engineering needed to debug such changes.
SoundRipple's own license does not limit this.

To rebuild the APK with a changed zeroconf you need the SoundRipple application
source (the android and relay folders). Point the zeroconf address and SHA-256 in
android/app/build.gradle at your own source archive, then build with Gradle. A
rebuilt APK is signed with your own key, so the installed app has to be removed first.

This file does not include the source code of SoundRipple or of zeroconf."""


def android_python(report, cache):
    """Chaquopy, CPython and the Python packages. Needs a finished debug build."""
    pip = REPO / "android/app/build/python/pip/debug/common"
    infos = sorted(pip.glob("*.dist-info"), key=lambda p: p.name.lower())
    if not infos:
        sys.exit("build the Android app first: the installed Python packages are not there")
    index = []

    report.section("PYTHON PACKAGES (used when casting without a relay)",
                   "The list is what the debug build installed from android/app/requirements-python.txt.")
    for info in infos:
        meta = importlib.metadata.PathDistribution(info).metadata
        name, ver = meta["Name"], meta["Version"]
        lic, url = license_name(meta), source_url(meta)
        notes = []
        if name == "chaquopy-libffi":
            lic = "MIT style (from its LICENSE file; the metadata names none)"
            url = "https://github.com/libffi/libffi (not from the metadata, address not checked)"
            notes = ["The package also has a LICENSE-BUILDTOOLS file (GPL version 2). It says it covers",
                     "only build and test tools, which libffi is not derived from. It is not copied here."]
        index.append((name, ver, lic))
        report.section(f"{name} {ver}", f"License: {lic}", f"Source: {url}", *notes)
        files = sorted(f for f in info.rglob("*") if f.is_file() and f.name != "LICENSE-BUILDTOOLS" and (
            re.match(r"(licen[sc]e|copying|notice|authors)", f.name, re.I)
            or "licenses" in f.relative_to(info).parts[:-1]))
        for f in files:
            rel = f.relative_to(pip).as_posix()
            report.file(f"{name}: {rel}", f, f"installed package file {rel}")
        if not files:
            report.gap(f"{name} {ver} license text", "the installed package ships no license file")
        if name == "certifi":
            report.add("", "certifi's cacert.pem is under the Mozilla Public License 2.0. The full MPL 2.0",
                       "text follows. Its source is the certifi repository named above.")
            report.text("Mozilla Public License 2.0", mpl_text(), "JDK legal/java.base/public_suffix.md")

    gradle = read(REPO / "android/app/build.gradle")
    zeroconf = re.search(r"zeroconfVersion = '([^']+)'", gradle).group(1)
    index.append(("zeroconf", zeroconf, "LGPL 2.1 or later"))
    report.section(f"zeroconf {zeroconf}", "License: LGPL 2.1 or later (see the notice near the top)",
                   "Source: https://github.com/python-zeroconf/python-zeroconf")
    report.file("zeroconf: COPYING", REPO / "android/app/build/generated/zeroconfPython/zeroconf/COPYING")

    chaquopy = re.search(r"'com\.chaquo\.python' version '([^']+)'",
                         read(REPO / "android/build.gradle")).group(1)
    poms = [read(p) for p in cache.glob(f"com.chaquo.python.runtime/*/{chaquopy}/*/*.pom")]
    named = {x for pom in poms for x in re.findall(r"<license>.*?<name>(.*?)</name>", pom, re.S)}
    if named != {"MIT License"}:
        sys.exit(f"Chaquopy {chaquopy} runtime has license {named}; add it to the script")
    index.append(("Chaquopy", chaquopy, "MIT"))
    report.section(f"Chaquopy {chaquopy} (runs Python inside the app)",
                   "License: MIT (named in the POM files of its runtime modules)",
                   "Source: https://github.com/chaquo/chaquopy (address not checked)",
                   "In the APK: libchaquopy_java.so, the small lib*_chaquopy.so files and its Java and",
                   "Python bridge code. It also adds a certificate list (assets/chaquopy/cacert.pem),",
                   "presumably Mozilla's (not verified).")
    report.gap("Chaquopy MIT license text and copyright line", "its build files on this machine carry no copy")

    bootstrap = next(cache.glob(f"com.chaquo.python.runtime/bootstrap/{chaquopy}/*/*-3.13.imy"))
    with zipfile.ZipFile(bootstrap) as z:
        for title, lic, member in [
            ("pyelftools 0.26", "public domain", "java/_vendor/pyelftools-0.26.dist-info/LICENSE.txt"),
            ("setuptools 68.2.2 (pkg_resources)", "MIT", "setuptools-68.2.2.dist-info/LICENSE"),
        ]:
            index.append((f"{title}, inside Chaquopy", "", lic))
            report.section(f"{title}, carried inside Chaquopy", f"License: {lic}")
            body = z.read(member).decode("utf-8").replace("\r\n", "\n").strip("\n")
            report.text(f"{title}: {member}", body, f"inside {bootstrap.name}")
    report.gap("licenses of the packages inside that pkg_resources (packaging, jaraco and others)",
               "Chaquopy's bootstrap archive ships no license files for them")

    version = sorted(p.name for p in cache.glob("com.chaquo.python/target/3.13.*"))[-1].split("-")[0]
    interpreter = subprocess.run(["uv", "python", "find", "--no-project", "--system", "3.13"],
                                 check=True, capture_output=True, text=True).stdout.strip()
    local = subprocess.run([interpreter, "-c", "import platform; print(platform.python_version())"],
                           check=True, capture_output=True, text=True).stdout.strip()
    index.append(("CPython", version, "PSF License 2.0 and others"))
    report.section(f"CPython {version} (interpreter and standard library, as packaged by Chaquopy)",
                   "License: PSF License Version 2 and the older Python licenses",
                   "Source: https://www.python.org/ (address not checked against a source download)",
                   f"The text below comes from a Python {local} install on the build machine, not from",
                   f"the {version} in the app. The Windows libraries it mentions are not in the app.")
    report.file(f"CPython {local} LICENSE.txt", Path(interpreter).parent / "LICENSE.txt")

    # Written by hand from the files and version strings in the debug APK.
    for title, ver, lic, url, files in [
        ("OpenSSL (libcrypto_python.so, libssl_python.so)", "3.5.9", "Apache License 2.0",
         "https://github.com/openssl/openssl", [GIT / "openssl/LICENSE"]),
        ("libffi (probably built into _ctypes: judged from the file, not verified)", "version not determined",
         "MIT", "https://github.com/libffi/libffi", [GIT / "libffi/LICENSE"]),
        ("bzip2 (inside _bz2)", "1.0.8", "bzip2 license", "https://sourceware.org/bzip2/", [GIT / "bzip2/LICENSE"]),
        ("liblzma from XZ Utils (inside _lzma)", "version not determined", "0BSD (older releases: public domain)",
         "https://github.com/tukaani-project/xz", [GIT / "xz/COPYING", GIT / "xz/COPYING.0BSD"]),
        ("Expat (inside pyexpat)", "2.8.5", "MIT", "https://github.com/libexpat/libexpat", [GIT / "expat/COPYING"]),
    ]:
        short = title.split(" (")[0]
        index.append((short, ver, lic))
        report.section(title, f"Version: {ver}", f"License: {lic}", f"Source: {url} (address not checked)",
                       "The text below is the copy installed with Git for Windows, which may be for a",
                       "different release of this library.")
        for f in files:
            report.file(f"{short}: {f.name}", f)
    index.append(("SQLite", "3.53.4", "public domain (not verified)"))
    report.section("SQLite 3.53.4 (libsqlite3_python.so)",
                   "License: public domain (not verified from a local file)",
                   "Source: https://www.sqlite.org/ (address not checked)",
                   "zlib is not listed: the app's Python uses the libz.so that is part of Android.")
    for what, why in [
        ("libmpdec license text and copyright line (inside _decimal)", "not found in the places checked"),
        ("CPython 'Licenses and Acknowledgements for Incorporated Software'",
         "includes HACL*, Unicode data and others; not covered by LICENSE.txt (list not verified)"),
        ("llhttp license (inside aiohttp's _http_parser)", "no copy of its own was found in aiohttp's package files"),
        ("miniaudio's single-file decoders (inside _miniaudio)",
         "only the miniaudio package's own license is copied; others were not checked"),
        ("Rust crate and Rust standard library notices (inside cryptography's _rust.so)",
         "no list of its crates was found in the package, so none were copied"),
    ]:
        report.gap(what, why)
    return index, zeroconf


# ---------------------------------------------------------------- Android

def android():
    env = dict(os.environ, JAVA_HOME=str(JDK))
    env.setdefault("ANDROID_HOME", "C:/Android/sdk")
    tree = subprocess.run([str(GRADLE), "--offline", "-q", ":app:dependencies",
                           "--configuration", "releaseRuntimeClasspath"],
                          cwd=REPO / "android", env=env, check=True, capture_output=True, text=True).stdout
    if "FAILED" in tree:
        sys.exit("Gradle could not resolve every dependency")
    found = set()
    for line in tree.splitlines():
        m = re.search(r"--- ([\w.\-]+):([\w.\-]+)(?::(\{[^}]*\}|[\w.\-]+))?(?: -> ([\w.\-]+))?( \([c*n]\))?\s*$", line)
        if "--- " in line and not m:
            sys.exit(f"cannot read this dependency line: {line}")
        if m and m.group(5) != " (c)":
            found.add((m.group(1), m.group(2), m.group(4) or m.group(3)))

    cache = HOME / ".gradle/caches/modules-2/files-2.1"
    report, code, empty, notices = Report(), [], [], []
    for group, name, ver in sorted(found):
        files = list(cache.glob(f"{group}/{name}/{ver}/*/*"))
        pom = next((read(f) for f in files if f.suffix == ".pom"), "")
        licenses = re.findall(r"<license>.*?<name>(.*?)</name>", pom, re.S)
        parent = re.search(r"<parent>.*?<groupId>(.*?)</groupId>.*?<artifactId>(.*?)</artifactId>"
                           r".*?<version>(.*?)</version>", pom, re.S)
        scm_pattern = r"<scm>.*?<url>(.*?)</url>"
        scm = re.search(scm_pattern, pom, re.S)
        source = scm.group(1).strip() if scm else "not given in this module's POM"
        via = ""
        parent_files = cache.glob("/".join(parent.groups()) + "/*/*.pom") if parent else []
        for text in map(read, parent_files):
            if not licenses:
                licenses = re.findall(r"<license>.*?<name>(.*?)</name>", text, re.S)
                via = " (stated in the parent POM)"
            parent_scm = re.search(scm_pattern, text, re.S)
            if not scm and parent_scm:
                source = parent_scm.group(1).strip() + " (from the parent POM)"
        if not licenses or not all("Apache" in x for x in licenses):
            sys.exit(f"{group}:{name}:{ver} has license {licenses}; add it to the script")
        entry = f"- {group}:{name} {ver}\n    License: {licenses[0]}{via}\n    Source: {source}"
        archives = [f for f in files if f.suffix in (".jar", ".aar") and not f.name.endswith("-sources.jar")]
        (code if archives else empty).append(entry)
        for archive in archives:
            notices += archive_notices(archive, f"{group}:{name} {ver}")

    report.section(f"LIBRARIES WITH A JAR OR AAR ({len(code)})", *code)
    report.section(f"LISTED BY GRADLE WITH NO JAR OR AAR IN THE CACHE ({len(empty)})",
                   "Version lists and umbrella modules; they add no code of their own.", *empty)
    report.section("APACHE LICENSE 2.0 (applies to every Java library above)")
    report.file("Apache License 2.0", APACHE)
    report.section("NOTICE AND LICENSE FILES FOUND INSIDE THE LIBRARY ARCHIVES")
    for label, body, origin in notices:
        report.text(label, body, origin)
    report.section("PUBLIC SUFFIX LIST (data inside OkHttp), Mozilla Public License 2.0",
                   "OkHttp carries okhttp3/internal/publicsuffix/publicsuffixes.gz, made from the",
                   "Public Suffix List. See OkHttp's notice above.",
                   "Source of the list: https://publicsuffix.org/list/public_suffix_list.dat",
                   "Source of OkHttp and its build of the list: https://github.com/square/okhttp")
    report.text("Mozilla Public License 2.0", mpl_text(), "JDK legal/java.base/public_suffix.md")
    index, zeroconf = android_python(report, cache)

    head = [
        "THIRD-PARTY LICENSES: SoundRipple for Android",
        "",
        "SoundRipple itself is under the Apache License 2.0. The parts below were",
        "written by others and keep their own licenses.",
        "",
        "The Java list is Gradle's releaseRuntimeClasspath for the app; versions are the",
        "ones Gradle picked. License names come from each library's POM file. No release",
        "APK was built or opened to check it. Libraries that ship no NOTICE or license",
        "file in their archive have none copied here; whether their source trees hold",
        "further notices (for example Kotlin's third-party code) was not checked.",
        "The Python parts come from a debug build. The list of C libraries beside Python",
        "was written by hand from the files in the debug APK.",
        "Written by tools/third_party_licenses.py. \"not verified\" and \"not checked\" mean",
        "what they say. See the MISSING list.",
        "", ANDROID_LGPL_NOTICE.format(zeroconf=zeroconf),
        "", RULE, "PYTHON AND NATIVE PARTS (the Java libraries are listed further down)", RULE,
        *[f"- {' '.join(filter(None, (n, v)))}: {l}" for n, v, l in index],
    ]
    report.write(REPO / "android/THIRD_PARTY_LICENSES.txt", head)
    print("with archives:", len(code), "without:", len(empty), "notice files:", len(notices))


def archive_notices(archive, module):
    import io
    import zipfile
    out = []

    def walk(zf, prefix):
        for n in sorted(zf.namelist()):
            leaf = n.split("/")[-1]
            if re.fullmatch(r"(licen[sc]e|notice|copying)(\.txt|\.md)?", leaf, re.I):
                body = zf.read(n).decode("utf-8", errors="replace").replace("\r\n", "\n").strip("\n")
                out.append((f"{module}: {prefix}{n}", body, f"inside {archive.name}"))
            elif n.endswith(".jar"):
                walk(zipfile.ZipFile(io.BytesIO(zf.read(n))), f"{prefix}{n}!")

    walk(zipfile.ZipFile(archive), "")
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["android"]:
        android()
    elif len(sys.argv) == 3 and sys.argv[1] == "windows":
        windows(Path(sys.argv[2]).resolve())
    else:
        sys.exit(__doc__)
