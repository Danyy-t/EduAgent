"""Atomic content-addressed cache for OCR and ASR operation records."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class OperationCache:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.last_miss_reason: str | None = None

    @staticmethod
    def key(data: dict) -> str:
        packed=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"),default=str)
        return hashlib.sha256(packed.encode("utf-8")).hexdigest()

    def get(self, key: str, model: type[T], *, material_id: str, source_id: str,
            artifact_id: str, provenance: dict) -> T | None:
        destination=self.path/f"{key}.json"
        if not destination.is_file():
            self.last_miss_reason="cache_not_found";return None
        try:
            raw=json.loads(destination.read_text(encoding="utf-8"))
            if not isinstance(raw,dict) or raw.get("cache_key")!=key:
                self.last_miss_reason="key_mismatch";return None
            data=dict(raw);data.pop("cache_key",None)
            record=model.model_validate(data)
            if record.status not in {"success","empty","no_speech","low_confidence"}:
                self.last_miss_reason="invalid_status";return None
            self.last_miss_reason=None
            return record.model_copy(update={"material_id":material_id,"source_id":source_id,
                "artifact_id":artifact_id,"provenance":provenance,"cache_status":"hit"})
        except (OSError,ValueError,TypeError,ValidationError) as exc:
            self.last_miss_reason=f"cache_read_error:{type(exc).__name__}";return None

    def put(self,key:str,record:BaseModel)->None:
        if getattr(record,"status",None) not in {"success","empty","no_speech","low_confidence"}:return
        self.path.mkdir(parents=True,exist_ok=True)
        dst=self.path/f"{key}.json";tmp=self.path/f"{key}.{uuid.uuid4().hex}.tmp"
        payload=record.model_dump(mode="json");payload["cache_key"]=key
        try:
            with tmp.open("w",encoding="utf-8",newline="\n") as stream:
                json.dump(payload,stream,ensure_ascii=False);stream.flush();os.fsync(stream.fileno())
            os.replace(tmp,dst)
        finally:
            tmp.unlink(missing_ok=True)
