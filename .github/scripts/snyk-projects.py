"""Select the extra Snyk projects affected by the exact PR merge tree."""

import json
import os
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

ANDROID = "desktop/android"
GRADLE_SHARED = (
    f"{ANDROID}/build.gradle",
    f"{ANDROID}/settings.gradle*",
    f"{ANDROID}/gradle.properties",
    f"{ANDROID}/gradle/*",
    f"{ANDROID}/gradlew*",
    f"{ANDROID}/gradle.lockfile",
)
NUGET_SHARED = (
    "Directory.Build.props",
    "Directory.Build.targets",
    "Directory.Packages.props",
    "global.json",
    "[Nn][Uu][Gg][Ee][Tt].[Cc][Oo][Nn][Ff][Ii][Gg]",
)

PROJECTS = (
    ("discord", "pip", "requirements-discord.txt", ()),
    ("fuzz", "pip", "fuzz/requirements.txt", ()),
    ("synology", "pip", "packaging/synology/spksrc/spk/romarr/src/requirements-pure.txt", ()),
    ("igir", "npm", "docker/igir/package.json", ("docker/igir/package-lock.json", "docker/igir/.npmrc")),
    ("android-build", "gradle", f"{ANDROID}/build.gradle", GRADLE_SHARED),
    (
        "android-app",
        "gradle",
        f"{ANDROID}/app/build.gradle",
        (*GRADLE_SHARED, f"{ANDROID}/app/gradle.lockfile", f"{ANDROID}/app/gradle.properties"),
    ),
    ("windows-desktop", "nuget", "desktop/windows/ROMarr.Desktop.csproj", ()),
    ("launchbox-proof", "nuget", "scripts/launchbox_proof/launchbox_proof.csproj", ()),
)


def dependency_paths(manifest, ecosystem, extra):
    """Return manifest, lockfile, and shared resolver inputs for one project."""
    if ecosystem != "nuget":
        return (manifest, *extra)

    parents = Path(manifest).parents
    return (
        manifest,
        *(str(parent / config) for parent in parents for config in NUGET_SHARED),
        *(str(parents[0] / name) for name in ("packages.lock.json", "packages.config", "*.props", "*.targets")),
    )


def selected_projects(changed_paths):
    """Build a fixed, repository-owned matrix from changed dependency inputs."""
    selected = []
    for project, ecosystem, manifest, extra in PROJECTS:
        patterns = dependency_paths(manifest, ecosystem, extra)
        if any(fnmatchcase(path, pattern) for path in changed_paths for pattern in patterns):
            if Path(manifest).is_file():
                selected.append({"project": project, "ecosystem": ecosystem, "manifest": manifest})
    return selected


def main():
    """Write the matrix to the current workflow's outputs."""
    changed = subprocess.check_output(
        ["git", "diff", "--name-only", "-z", "--no-renames", "HEAD^1", "HEAD", "--"],
    )
    projects = selected_projects(os.fsdecode(changed).split("\0"))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"projects={json.dumps(projects, separators=(',', ':'))}", file=output)


if __name__ == "__main__":
    main()
