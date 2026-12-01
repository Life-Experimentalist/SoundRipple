import json
import sys
import types

import updates


def installed(tmp_path, state='{"source": "C:/releases"}'):
    version = tmp_path / "versions" / "1.10-abcdef12"
    (version / "windows").mkdir(parents=True)
    (version / "install.ps1").write_text("")
    (tmp_path / "install.json").write_text(state, encoding="utf-8")
    return version


def test_only_an_installed_copy_updates_itself(tmp_path):
    version = installed(tmp_path)
    assert updates.installer(version / "windows") == (version / "install.ps1", tmp_path)
    assert updates.installer(tmp_path / "somewhere" / "windows") is None
    assert updates.start(tmp_path / "somewhere" / "windows") is False


def test_a_broken_state_file_means_no_updates(tmp_path):
    version = installed(tmp_path, state="not json")
    assert updates.installer(version / "windows") is None


def test_the_update_uses_the_saved_source_and_keeps_script_checks(tmp_path, monkeypatch):
    version = installed(tmp_path)
    monkeypatch.setenv("SOUNDRIPPLE_SOURCE", "https://elsewhere.example")
    seen = {}

    def run(args, **kwargs):
        seen.update(args=args, env=kwargs["env"])
        return types.SimpleNamespace(returncode=0)

    updates.run_once(version / "install.ps1", tmp_path, run=run)
    assert seen["args"][-1] == "-Update"
    assert "Bypass" not in seen["args"]
    assert "SOUNDRIPPLE_SOURCE" not in seen["env"]
    assert seen["env"]["SOUNDRIPPLE_HOME"] == str(tmp_path)


def test_a_failing_installer_does_not_stop_the_app(tmp_path):
    def run(args, **kwargs):
        raise OSError("no powershell")

    updates.run_once(tmp_path / "install.ps1", tmp_path, run=run)
