"""Publish only approved, verified Light build artifacts; never replace assets."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from urllib.parse import quote
import zipfile


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def api(path, method="GET", payload=None, *, missing=False, output=None):
    args = ["gh", "api", "--method", method, path]
    if payload is not None:
        args += ["--input", "-"]
    result = subprocess.run(args, input=None if payload is None else json.dumps(payload).encode(),
                            stdout=output if output is not None else subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=180 if output is not None else 60)
    if result.returncode:
        error = result.stderr.decode("utf-8", "replace")
        if missing and output is None and "HTTP 404" in error:
            return None
        raise RuntimeError(f"GitHub {method} {path} failed; no automatic retry: {error[:500]}")
    return json.loads(result.stdout) if output is None and result.stdout else None


def pages(path):
    for page in range(1, 101):
        rows = api(f"{path}?per_page=100&page={page}")
        require(isinstance(rows, list), "Invalid paginated GitHub response")
        yield from rows
        if len(rows) < 100:
            return
    raise RuntimeError("GitHub pagination exceeded the safety bound")


def validate_plan(plan):
    repo = plan["repository"]
    require(repo in {"Abstinence6/ESP32S3-8Fan-8ARGB-Firmware", "Abstinence6/ESP32S3-8Fan-8ARGB-Software"}, "Unapproved repository")
    require(os.environ.get("GITHUB_REPOSITORY") == repo and os.environ.get("GITHUB_REF") == "refs/heads/light", "Wrong repository or branch")
    require(re.fullmatch(r"[0-9a-f]{40}", plan["source_commit"]), "Invalid source commit")
    require(type(plan["build_run"]) is int and plan["build_run"] > 0, "Invalid build run")
    require(re.fullmatch(r"\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml", plan["workflow_path"]), "Invalid workflow path")
    require(plan["make_latest"] in ("true", "false"), "Invalid Latest selection")
    require(isinstance(plan["title"], str) and plan["title"] and isinstance(plan["notes"], str), "Invalid release notes")
    meta, artifact = plan["metadata"], plan["artifact"]
    windows = repo.endswith("-Software")
    pattern = r"light-windows-v\d+\.\d+\.\d+" if windows else r"light-waveshare-c6-zero-r[1-9]\d*"
    require(re.fullmatch(pattern, plan["tag"]), "Invalid release tag")
    names = {"FanARGBLight.exe"} if windows else {"FanARGBLight-Waveshare-C6-Zero-CDC-app.bin", "FanARGBLight-Waveshare-C6-Zero-UART-app.bin"}
    require(meta["file"] in names and meta["repo"] == repo and meta["tag"] == plan["tag"] and meta["commit"] == plan["source_commit"], "Manifest identity differs from plan")
    require(type(meta["size"]) is int and 512 <= meta["size"] <= 180 * 1024 * 1024, "Invalid binary size")
    require(type(artifact["id"]) is int and artifact["id"] > 0 and isinstance(artifact["name"], str) and artifact["name"], "Invalid artifact identity")
    for value in (meta["sha256"], plan["metadata_sha256"], artifact["archive_sha256"]):
        require(re.fullmatch(r"[0-9a-f]{64}", value), "Invalid SHA-256")


def tag_source(plan):
    root = f"repos/{plan['repository']}/git"
    ref = api(f"{root}/ref/tags/{quote(plan['tag'], safe='')}", missing=True)
    if ref is None:
        return None
    obj = ref["object"]
    for _ in range(8):
        require(re.fullmatch(r"[0-9a-f]{40}", obj["sha"]), "Invalid tag object")
        if obj["type"] == "commit":
            return obj["sha"]
        require(obj["type"] == "tag", "Tag does not resolve to a commit")
        obj = api(f"{root}/tags/{obj['sha']}")["object"]
    raise RuntimeError("Annotated tag chain is too deep")


def bundle(plan, folder):
    root = f"repos/{plan['repository']}"
    run = api(f"{root}/actions/runs/{plan['build_run']}")
    require(all(run.get(k) == v for k, v in {"id": plan["build_run"], "status": "completed", "conclusion": "success", "event": "push", "head_branch": "light", "head_sha": plan["source_commit"], "path": plan["workflow_path"]}.items()), "Producer run does not match approved successful build")
    require(run.get("repository", {}).get("full_name") == plan["repository"] and run.get("head_repository", {}).get("full_name") == plan["repository"], "Producer repository mismatch")
    expected = plan["artifact"]
    artifact = api(f"{root}/actions/artifacts/{expected['id']}")
    require(artifact.get("id") == expected["id"] and artifact.get("name") == expected["name"] and artifact.get("expired") is False and artifact.get("digest") == "sha256:" + expected["archive_sha256"], "Artifact identity/digest is not approved")
    require(all(artifact.get("workflow_run", {}).get(k) == v for k, v in {"id": plan["build_run"], "head_sha": plan["source_commit"], "head_branch": "light"}.items()), "Artifact belongs to another build")
    folder.mkdir()
    archive = folder / "artifact.zip"
    with archive.open("wb") as output:
        api(f"{root}/actions/artifacts/{expected['id']}/zip", output=output)
    require(archive.stat().st_size == artifact.get("size_in_bytes") and sha(archive.read_bytes()) == expected["archive_sha256"], "Downloaded artifact checksum or size differs")
    name = plan["metadata"]["file"]
    with zipfile.ZipFile(archive) as zipped:
        entries = zipped.infolist()
        names = [entry.filename for entry in entries]
        require(len(names) == len(set(names)) and {name, name + ".json"} <= set(names) <= {name, name + ".json", "SHA256SUMS"}, "Unexpected or duplicate ZIP entry")
        for entry in entries:
            require(not entry.is_dir() and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG), "ZIP entry is not a regular file")
            limit = plan["metadata"]["size"] if entry.filename == name else 8192
            require(entry.file_size <= limit, "ZIP entry exceeds approved size")
        raw = zipped.read(name + ".json")
        require(sha(raw) == plan["metadata_sha256"] and json.loads(raw) == plan["metadata"], "Manifest bytes or content differ from approved plan")
        data = zipped.read(name)
        require(len(data) == plan["metadata"]["size"] and sha(data) == plan["metadata"]["sha256"], "Binary differs from approved manifest")
    files = {name: (data, plan["metadata"]["sha256"]), name + ".json": (raw, plan["metadata_sha256"])}
    for filename, (contents, _) in files.items():
        (folder / filename).write_bytes(contents)
    return folder, files


def check_release(plan, release, files, *, complete):
    require(release.get("tag_name") == plan["tag"] and release.get("prerelease") is False and type(release.get("id")) is int, "Release identity or stability mismatch")
    source = tag_source(plan)
    require(source is None or source == plan["source_commit"], "Existing tag points to a different source commit")
    if release.get("draft") is True:
        require(all(release.get(k) == v for k, v in {"target_commitish": plan["source_commit"], "name": plan["title"], "body": plan["notes"]}.items()), "Existing draft differs from approved source/title/notes")
    else:
        require(release.get("draft") is False and release.get("published_at") and source == plan["source_commit"], "Published release source is not approved")
        complete = True
    assets = list(pages(f"repos/{plan['repository']}/releases/{release['id']}/assets"))
    names = [asset.get("name") for asset in assets]
    require(len(names) == len(set(names)) and set(names) <= files.keys(), "Release contains duplicate or unapproved assets")
    for asset in assets:
        data, digest = files[asset["name"]]
        require(asset.get("state") == "uploaded" and asset.get("size") == len(data) and asset.get("digest") == "sha256:" + digest, "Existing release asset differs from approved bytes")
    require(not complete or set(names) == files.keys(), "Release is missing approved assets")
    return set(names)


def prepare(plan, package):
    root = f"repos/{plan['repository']}"
    source = tag_source(plan)
    require(source is None or source == plan["source_commit"], "Existing tag points to a different source commit")
    matches = [r for r in pages(f"{root}/releases") if r.get("tag_name") == plan["tag"]]
    require(len(matches) <= 1, "Duplicate release tag")
    release = matches[0] if matches else api(f"{root}/releases", "POST", {"tag_name": plan["tag"], "target_commitish": plan["source_commit"], "name": plan["title"], "body": plan["notes"], "draft": True, "prerelease": False})
    release = api(f"{root}/releases/{release['id']}")
    folder, files = package
    present = check_release(plan, release, files, complete=False)
    missing = [str(folder / name) for name in files if name not in present]
    if missing:
        subprocess.run(["gh", "release", "upload", plan["tag"], *missing, "--repo", plan["repository"]], check=True, timeout=300)
    current = api(f"{root}/releases/{release['id']}")
    check_release(plan, current, files, complete=True)
    return release["id"]


def publish(plans):
    require(isinstance(plans, list) and plans, "Expected a nonempty list of approved release plans")
    for plan in plans:
        validate_plan(plan)
    require(len({p['tag'] for p in plans}) == len(plans), "Duplicate planned release tag")
    latest = [p for p in plans if p["make_latest"] == "true"]
    require(len(latest) <= 1, "Only one release may be Latest in this repository")
    with tempfile.TemporaryDirectory(prefix="light-publish-") as directory:
        packages = [bundle(p, Path(directory) / str(i)) for i, p in enumerate(plans)]
        ids = [prepare(p, package) for p, package in zip(plans, packages)]
        for plan, package, release_id in zip(plans, packages, ids):
            path = f"repos/{plan['repository']}/releases/{release_id}"
            release = api(path)
            check_release(plan, release, package[1], complete=True)
            if release["draft"]:
                api(path, "PATCH", {"draft": False, "prerelease": False, "make_latest": plan["make_latest"]})
            released = api(path)
            require(released.get("draft") is False, "Release was not published")
            check_release(plan, released, package[1], complete=True)
            print(released["html_url"], flush=True)
        if latest:
            current = api(f"repos/{latest[0]['repository']}/releases/latest")
            require(current.get("tag_name") == latest[0]["tag"], "Latest release differs from the approved plan")


if __name__ == "__main__":
    require(len(sys.argv) == 2, "Usage: publish_validated.py plan.json")
    publish(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
