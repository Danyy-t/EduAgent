import json,zipfile
from pathlib import Path
from eduagent.inventory import inventory_paths
from eduagent.extractors.registry import ExtractorRegistry
from eduagent.extractors.service import ExtractionService
from eduagent.extractors.archive import safe_extract_zip
from eduagent.grouping import group_files
from eduagent.config import load_config

def test_real_example_config_has_extraction_settings():
    cfg=load_config(Path('configs/example.yaml'))
    assert cfg.extraction.max_rows==2000
    assert cfg.extraction.audio_segment_seconds==600
    assert cfg.extraction.max_video_frames==100

def test_text_extract_content_and_provenance(tmp_path):
    p=tmp_path/'урок.txt';p.write_text('Привет, мир!',encoding='utf-8');src=inventory_paths([p])[0][0]
    got=ExtractorRegistry().select(p,src.media_type).extract(src,p,tmp_path/'out',{})
    assert got.text=='Привет, мир!' and got.provenance[0]['source_id']==src.source_id

def test_csv_structure(tmp_path):
    p=tmp_path/'table.csv';p.write_text('тема,часы\nВводная,2\n',encoding='utf-8');src=inventory_paths([p])[0][0]
    got=ExtractorRegistry().select(p,src.media_type).extract(src,p,tmp_path/'o',{})
    assert got.tables[0]['rows'][1]==['Вводная','2']

def test_zip_slip_rejected(tmp_path):
    z=tmp_path/'bad.zip'
    with zipfile.ZipFile(z,'w') as f:f.writestr('../outside.txt','bad')
    try: safe_extract_zip(z,tmp_path/'safe')
    except ValueError: pass
    else: raise AssertionError('unsafe path accepted')
    assert not (tmp_path/'outside.txt').exists()

def test_grouping_deterministic(tmp_path):
    folder=tmp_path/'unit';folder.mkdir();(folder/'a.txt').write_text('a');(folder/'b.txt').write_text('b')
    files,_=inventory_paths([tmp_path]);groups=group_files(files,'folder')
    assert len(groups)==1 and len(groups[0].source_file_ids)==2

def test_service_cache(tmp_path):
    p=tmp_path/'a.md';p.write_text('# Hello');cache=tmp_path/'cache';out=tmp_path/'out'
    service=ExtractionService(cache,out)
    assert service.run([p])['results'][0]['status']=='success'
    assert service.run([p])['results'][0]['status']=='cached'
    p.write_text('# Changed')
    assert service.run([p])['results'][0]['text']=='# Changed'

def test_corrupt_file_isolated(tmp_path):
    good=tmp_path/'good.txt';good.write_text('ok');bad=tmp_path/'bad.pdf';bad.write_bytes(b'bad')
    result=ExtractionService(tmp_path/'c',tmp_path/'o').run([tmp_path])
    assert result['files_seen']==2 and len(result['results'])==2
