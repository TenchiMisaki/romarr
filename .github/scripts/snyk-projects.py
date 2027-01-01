"""Select the extra Snyk projects affected by the exact PR merge tree."""

import json
import os
from fnmatch import fnmatchcase
from pathlib import Path

from checks.quality.scanner_scope import SHA, git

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
        if Path(manifest).is_file() and any(fnmatchcase(path, pattern) for path in changed_paths for pattern in patterns):
            selected.append({"project": project, "ecosystem": ecosystem, "manifest": manifest})
    return selected


def main():
    """Write the matrix to the current workflow's outputs."""
    upstream = os.environ["SNYK_UPSTREAM_BASE"]
    if not SHA.fullmatch(upstream):
        raise ValueError("Snyk maintainer baseline not verified")
    git("merge-base", "--is-ancestor", upstream, "HEAD^1")

    def changed_paths(base):
        changed = git("diff", "--name-only", "-z", "--no-renames", base, "HEAD", "--")
        return set(os.fsdecode(changed).split("\0"))

    projects = selected_projects(changed_paths("HEAD^1") & changed_paths(upstream))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"projects={json.dumps(projects, separators=(',', ':'))}", file=output)


if __name__ == "__main__":
    main()
