from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from eduagent.models import LearningMaterial, SourceFile

GROUPING_VERSION="group-files-v2"


def group_files(files: list[SourceFile], mode="file", *, depth=1,
                manifest: Path | None = None, pattern="{stem}") -> list[LearningMaterial]:
    groups: dict[str, tuple[list[SourceFile], dict, str]] = {}
    if mode == "manifest":
        if manifest is None or not manifest.is_file():
            raise ValueError("manifest grouping requires an existing CSV/JSON manifest")
        raw=(json.loads(manifest.read_text(encoding="utf-8")) if manifest.suffix.lower()==".json"
             else list(csv.DictReader(manifest.open(encoding="utf-8-sig",newline=""))))
        for row in raw:
            display_key=str(row.get("material_id") or row.get("group") or row.get("title") or "")
            if not display_key.strip():
                continue
            ids=set(str(row.get("files","")).split(";"))
            matched=[source for source in files if source.source_id in ids or source.filename in ids or source.uri in ids]
            missing=ids-{source.source_id for source in matched}-{source.filename for source in matched}-{source.uri for source in matched}
            groups[display_key]=(matched,{"rule":"explicit manifest membership",
                "missing_entries":sorted(value for value in missing if value)},display_key)
    else:
        for source in files:
            path=source.local_path
            filename=path.name if path else source.filename
            stem=path.stem if path else Path(filename).stem
            parent=path.parent.name if path else ""
            source_root=str(source.origin.get("root") or (path.parent if path else ""))
            relative=Path(str(source.origin.get("relative_path") or filename))
            if mode=="file":
                display_key=source.source_id
                identity_key=f"file:{source.source_id}"
            elif mode=="folder":
                # Depth counts parent folders from the file upward. Root scoping
                # prevents same-named folders in separate inputs being combined.
                folder_parts=relative.parts[:-1][-depth:]
                display_key=str(Path(*folder_parts)) if folder_parts else "."
                identity_key=f"folder:{source_root}:{display_key}"
            elif mode=="filename":
                display_key=pattern.format(stem=stem,parent=parent,name=filename)
                identity_key=f"filename:{source_root}:{display_key}"
            elif mode=="auto":
                display_key=parent or stem
                identity_key=f"auto:{source_root}:{display_key}"
            else:
                raise ValueError(f"unsupported grouping mode: {mode}")
            if identity_key not in groups:
                groups[identity_key]=([],{"rule":mode,"depth":depth if mode=="folder" else None},display_key)
            groups[identity_key][0].append(source)

    result=[]
    for identity_key,(items,explanation,display_title) in groups.items():
        if not items:
            continue
        provisional_id=hashlib.sha256(identity_key.encode("utf-8")).hexdigest()[:20]
        result.append(LearningMaterial(material_id=provisional_id,title=display_title,
            grouping_mode=mode,source_file_ids=[item.source_id for item in items],
            provenance={"uris":[item.uri for item in items],"logical_group_key":identity_key,
                "grouping_explanation":explanation,
                "members":[{"source_id":item.source_id,"uri":item.uri,"sha256":item.sha256}
                    for item in items]}))
    return result
