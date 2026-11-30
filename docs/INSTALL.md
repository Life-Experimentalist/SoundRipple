# Installing and updating the apps

To set up a relay, see [SETUP.md](SETUP.md). Nothing is published online yet, so every command here needs a release that you or someone you trust made.

## Windows

The installer runs the app from its source with [uv](https://docs.astral.sh/uv/), so you do not download an AudioBridge `.exe`. It needs no admin rights of its own. It needs internet access to fetch Python packages (and uv itself, if you do not have it, through `winget` or uv's own install script).

It installs from a "source": a folder, or an `https` address, that holds `version.json` and `audiobridge-source.zip`.

From a folder:

```powershell
powershell -ExecutionPolicy RemoteSigned -File C:\path\to\release\install.ps1 -Source C:\path\to\release
```

If a browser downloaded that `install.ps1`, Windows PowerShell refuses to run it because it is not signed ("is not digitally signed"). If you trust where it came from, unblock it once, then run the command above:

```powershell
Unblock-File C:\path\to\release\install.ps1
```

The one-line commands below do not save the script as a file, so this does not apply to them.

From a GitHub release made with `--repo` (one line):

```powershell
irm https://github.com/OWNER/REPO/releases/latest/download/install.ps1 | iex
```

From any other `https` address:

```powershell
$env:AUDIOBRIDGE_SOURCE = "https://example.net/audiobridge"; irm "$env:AUDIOBRIDGE_SOURCE/install.ps1" | iex
```

Then open AudioBridge from the Start menu. Everything goes into `%LOCALAPPDATA%\AudioBridge`.

### Updates

An installed copy asks its saved source for a newer version a minute after it starts, and then once a day. A newer version is installed next to the running one, so what is playing is not interrupted. It takes effect the next time you quit the app from the tray and open it again. A copy run from an `.exe` or straight from the source folder does not update itself.

To update by hand, or to remove the app (your settings stay), run the `install.ps1` from your release folder:

```powershell
powershell -ExecutionPolicy RemoteSigned -File C:\path\to\release\install.ps1 -Update
```

```powershell
powershell -ExecutionPolicy RemoteSigned -File C:\path\to\release\install.ps1 -Uninstall
```

To move to another source, run the install command again with the new one.

Updates run whatever the source holds. The checksum catches a damaged download, but not someone who can change the source, because they can change the checksum too. Releases are not signed. Only use a source you control or trust.

### Making a release

From the AudioBridge folder:

```powershell
python tools/make_release.py C:\path\to\release
```

It packs the last commit of `windows/`, `relay/`, `LICENSE` and `install.ps1`, and uploads nothing. Add `--repo OWNER/NAME` if the files will be attached to a GitHub release, and `--apk` with a path to put an APK beside them. To publish an update, raise the version number, commit, and make the release again.

## Windows warnings and code signing

- **SmartScreen** (the "Windows protected your PC" box) mainly checks programs that a browser or similar app has [marked as downloaded](https://textslashplain.com/2023/08/23/smartscreen-application-reputation-in-pictures). The installer gives you no downloaded AudioBridge program for it to check. An `.exe` that you build and share unsigned is likely to get the warning.
- **Smart App Control**, a stricter Windows 11 setting, checks every program, including the unsigned Python that uv installs. On a PC where it is on, the app may be blocked ([an example report](https://github.com/fathah/hermes-desktop/issues/536)). The installer has not been tried on such a PC.
- **Signing** does not remove the SmartScreen warning at once: a signed program [still has to build up reputation](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation). The [options Microsoft lists](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options) include a bought certificate, [Azure Artifact Signing](https://azure.microsoft.com/en-us/products/artifact-signing) (for individuals, only in some countries) and publishing through the Microsoft Store, which signs the package for you. Some programs sign open source projects for free and have their own entry rules.
- **Licenses:** the installer's release does not contain the Python libraries; each PC downloads them. An `.exe` or an APK carries those libraries inside it, so whoever shares one has to meet their license terms. Files copied into this project are in every release either way.

## Android

Copy the APK to the phone and open it. Android asks you to allow installing apps from the app you opened it with. You need Android 10 or newer on a 64-bit ARM phone.

No cable or `adb` is needed. If something goes wrong, tap "Settings" at the top of the app, then "Share debug log", and send the text to whoever is helping you. It holds your phone model, its local addresses, your speaker names and what the app logged. Your token and Cloudflare Access values are taken out, but read it before you post it somewhere public.

- **Updates:** installing a newer APK over the old one keeps your settings, as long as both were signed with the same key. The app does not update itself yet.
- **If you build APKs:** debug builds are signed with the key in `.android/debug.keystore` in your user folder. Keep a private backup of that file and never add it to the project. If it is lost or changes, the app has to be removed and installed again, which loses its settings.
- **Developer verification:** Google has started requiring apps on certified Android devices to come from a verified developer, [in a few countries first, then more](https://developer.android.com/developer-verification/guides). Google's [announcement](https://developer.android.com/blog/posts/android-developer-verification-rolling-out-to-all-developers-on-play-console-and-android-developer-console?hl=en) also describes a free limited account and ways to still install other apps. Check the current rules before sharing an APK.
