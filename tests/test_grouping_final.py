import json
from eduagent.inventory import inventory_paths
from eduagent.grouping import group_files

def build(tmp_path):
 a=tmp_path/'Курс с пробелами'/'урок 1';b=tmp_path/'Курс с пробелами'/'урок 2';a.mkdir(parents=True);b.mkdir(parents=True)
 (a/'notes.txt').write_text('a');(a/'slides.txt').write_text('b');(b/'notes.txt').write_text('c')
 return inventory_paths([tmp_path])[0]
def test_file_mode_is_individual_and_repeatable(tmp_path):
 f=build(tmp_path);x=group_files(f,'file');y=group_files(f,'file');assert len(x)==3 and [m.material_id for m in x]==[m.material_id for m in y]
def test_folder_mode_groups_only_same_folder(tmp_path):
 g=group_files(build(tmp_path),'folder',depth=1);assert sorted(len(m.source_file_ids) for m in g)==[1,2]
def test_filename_mode_groups_matching_pattern(tmp_path):
 g=group_files(build(tmp_path),'filename',pattern='{stem}');assert any(m.title=='notes' and len(m.source_file_ids)==2 for m in g)
def test_auto_is_deterministic_with_explanation(tmp_path):
 files=build(tmp_path);a=group_files(files,'auto');b=group_files(files,'auto');assert [m.material_id for m in a]==[m.material_id for m in b];assert all(m.provenance['grouping_explanation'] for m in a)
def test_manifest_missing_entries_reported(tmp_path):
 files=build(tmp_path);p=tmp_path/'groups.json';p.write_text(json.dumps([{'material_id':'x','files':files[0].filename+';missing.txt'}]),encoding='utf-8');g=group_files(files,'manifest',manifest=p);assert g[0].provenance['grouping_explanation']['missing_entries']==['missing.txt']
