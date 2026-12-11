"""Fault-isolated filesystem inventory and JSON manifest support."""
from __future__ import annotations
import hashlib, json, mimetypes, os
from pathlib import Path
from datetime import datetime, timezone
from eduagent.models import SourceFile

def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()

def load_previous_manifest(path: Path | None) -> dict:
    if not path or not path.exists(): return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        return {entry["uri"]: entry for entry in raw.get("files", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return {}

def inventory_paths(roots: list[Path], previous: dict | None = None, *, exclude_paths: list[Path] | None = None):
    previous = previous or {}
    excluded={Path(path).resolve() for path in (exclude_paths or [])}
    results: list[SourceFile] = []; errors: list[dict[str, str]] = []
    known_hashes: dict[str, str] = {}
    for root in roots:
        try:
            if not root.exists():
                errors.append({"path": str(root), "error": "source directory does not exist"}); continue
            files = [root] if root.is_file() else root.rglob("*")
            for path in files:
                try:
                    if not path.is_file(): continue
                    if path.resolve() in excluded: continue
                    stat = path.stat(); uri = path.resolve().as_uri(); digest = sha256_file(path)
                    old = previous.get(uri); changed = bool(old and old.get("sha256") != digest)
                    duplicate = known_hashes.get(digest)
                    known_hashes.setdefault(digest, uri)
                    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                    status = "duplicate" if duplicate else ("changed" if changed else "ok")
                    results.append(SourceFile(source_id=hashlib.sha256(uri.encode()).hexdigest()[:20],
                        uri=uri, local_path=path.resolve(), filename=path.name, media_type=media,
                        size_bytes=stat.st_size, sha256=digest,
                        modified_at=datetime.fromtimestamp(stat.st_mtime, timezone.utc),
                        origin={"root": str(root.resolve()), "relative_path": str(path.relative_to(root if root.is_dir() else root.parent))},
                        duplicate_of=duplicate, changed_since_previous=changed, status=status))
                except (OSError, PermissionError) as exc:
                    errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
        except (OSError, PermissionError) as exc:
            errors.append({"path": str(root), "error": f"{type(exc).__name__}: {exc}"})
    return results, errors

def write_manifest(files: list[SourceFile], errors: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(),
        "files": [item.model_dump(mode="json") for item in files], "errors": errors}
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)
