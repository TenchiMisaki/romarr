"""Exercise a pinned ROM Hub install and recovery with a disposable Git fixture."""
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

from romarr import hub


def main():
    assert platform.machine() == "aarch64", platform.machine()
    assert hub.plugin_update_supported(), "ROM Hub plugin sandbox unavailable"
    home = Path(os.environ["ROM_HUB_HOME"])
    manifest = home / "plugins" / "pilot-fixture" / "manifest.toml"
    receipt = home.parent / "expected-revision"
    if sys.argv[1:] == ["verify"]:
        assert hub.plugin_sources()["pilot-fixture"]["commit"] == receipt.read_text()
        assert 'version = "2.0.0"' in manifest.read_text()
        print("PASS plugin revision and files persisted across container recreation")
        return
    assert not sys.argv[1:]
    with tempfile.TemporaryDirectory() as temporary:
        repository = Path(temporary)

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=ROM Hub fixture", "-c",
                 "user.email=fixture@example.invalid", *args],
                cwd=repository, text=True,
            ).strip()

        def commit(version):
            (repository / "manifest.toml").write_text(
                '[plugin]\nslug = "pilot-fixture"\nname = "Pilot fixture"\n'
                f'version = "{version}"\nrpp_version = "1"\n'
                '[capabilities]\nsearch = "plugin:Search"\n'
            )
            (repository / "plugin.py").write_text("# Disposable plugin fixture\n")
            git("add", ".")
            git("commit", "-m", f"Fixture {version}")
            return git("rev-parse", "HEAD")

        git("init", "-b", "main")
        old = commit("1.0.0")
        args = ("plugin", "install", str(repository), "--ref", "main")
        first = hub._run_cli(*args, verified_install=("pilot-fixture", old, old))
        assert first["ok"], first["err"]
        saved_manifest = manifest.read_bytes()
        state_file = home / "state.json"
        saved_state = state_file.read_bytes()
        new = commit("2.0.0")

        stale = hub._run_cli(*args, verified_install=("pilot-fixture", old, old))
        assert not stale["ok"], stale
        assert "replacement ref changed" in stale["err"], stale["err"]
        assert saved_manifest == manifest.read_bytes()
        assert saved_state == state_file.read_bytes()

        updated = hub._run_cli(*args, verified_install=("pilot-fixture", new, old))
        assert updated["ok"], updated["err"]
        assert hub.plugin_sources()["pilot-fixture"]["commit"] == new
        assert 'version = "2.0.0"' in manifest.read_text()
        receipt.write_text(new)
    print("PASS native sandbox, stale revision rejection, and verified replacement")


if __name__ == "__main__":
    main()
