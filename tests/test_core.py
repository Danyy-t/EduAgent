import json
from pathlib import Path
import pytest
from pydantic import ValidationError
from eduagent.config import load_config
from eduagent.inventory import inventory_paths, load_previous_manifest, write_manifest
from eduagent.models import LearningMaterial, SourceFile

def test_config_loads_and_resolves_paths(tmp_path):
    cfgfile=tmp_path/"config.yaml"
    cfgfile.write_text("source:\n  grouping_mode: folder\n  locations: ['данные с пробелами']\napp:\n  parallelism: 2\n",encoding="utf-8")
    cfg=load_config(cfgfile)
    assert cfg.source.grouping_mode == "folder"
    assert cfg.app.parallelism == 2
    assert cfg.app.results_dir == (tmp_path/"results").resolve()

def test_config_rejects_bad_grouping(tmp_path):
    f=tmp_path/"bad.yaml"; f.write_text("source:\n  grouping_mode: cluster\n",encoding="utf-8")
    with pytest.raises(ValidationError): load_config(f)

def test_storage_schema_yaml_compatibility(tmp_path):
    f=tmp_path/"schema.yaml"; f.write_text("storage:\n  schema: eduagent_custom\n",encoding="utf-8")
    cfg=load_config(f)
    assert cfg.storage.schema == "eduagent_custom"
    assert cfg.storage.schema_name == "eduagent_custom"

def test_source_contract_validates_hash():
    with pytest.raises(ValidationError):
        SourceFile(source_id="x",uri="file:///x",filename="x",media_type="text/plain",size_bytes=0,sha256="bad")

def test_material_can_comprise_many_files():
    m=LearningMaterial(material_id="m1",title="t",grouping_mode="folder",source_file_ids=["a","b"])
    assert len(m.source_file_ids)==2

def test_inventory_hash_dedup_and_unicode_paths(tmp_path):
    root=tmp_path/"Курс с пробелами"; root.mkdir(); sub=root/"Тема 1"; sub.mkdir()
    a=sub/"материал.txt"; b=sub/"копия.txt"; a.write_text("данные",encoding="utf-8"); b.write_text("данные",encoding="utf-8")
    files,errors=inventory_paths([root])
    assert not errors and len(files)==2
    assert files[0].sha256==files[1].sha256
    assert sum(x.status=="duplicate" for x in files)==1
    assert all("Курс" in str(x.local_path) for x in files)

def test_manifest_change_detection_and_roundtrip(tmp_path):
    root=tmp_path/"src"; root.mkdir(); f=root/"a.txt"; f.write_text("one")
    first,_=inventory_paths([root]); manifest=tmp_path/"manifest.json"; write_manifest(first,[],manifest)
    previous=load_previous_manifest(manifest)
    f.write_text("two")
    second,_=inventory_paths([root],previous)
    assert second[0].changed_since_previous and second[0].status=="changed"
    assert json.loads(manifest.read_text(encoding="utf-8"))["schema_version"]==1

def test_missing_root_isolated(tmp_path):
    good=tmp_path/"ok"; good.mkdir(); (good/"x.txt").write_text("ok")
    files,errors=inventory_paths([tmp_path/"missing",good])
    assert len(files)==1 and len(errors)==1

def test_unreadable_or_corrupt_file_does_not_abort(tmp_path,monkeypatch):
    root=tmp_path/"root"; root.mkdir(); (root/"ok.txt").write_text("ok")
    (root/"bad.txt").write_text("bad")
    import eduagent.inventory as inv
    original=inv.sha256_file
    def fail_one(path,*args,**kwargs):
        if path.name=="bad.txt": raise OSError("simulated read failure")
        return original(path,*args,**kwargs)
    monkeypatch.setattr(inv,"sha256_file",fail_one)
    files,errors=inv.inventory_paths([root])
    assert len(files)==1 and len(errors)==1 and errors[0]["path"].endswith("bad.txt")
