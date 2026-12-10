from pathlib import Path
import zipfile
from eduagent.inventory import inventory_paths
from eduagent.extractors.recursive import RecursiveExtractor
from eduagent.extractors.service import ExtractionService

def test_nested_zip_recurses_and_tracks_root(tmp_path):
 inner=tmp_path/'inner.zip'
 with zipfile.ZipFile(inner,'w') as z:z.writestr('lesson.txt','recursive lesson body')
 outer=tmp_path/'outer.zip'
 with zipfile.ZipFile(outer,'w') as z:z.write(inner,'nested/inner.zip')
 src=inventory_paths([outer])[0][0];result=RecursiveExtractor(tmp_path/'out',{}).process(src)
 assert result['status']=='success' and result['children'][0]['children'][0]['text']=='recursive lesson body'
 assert result['children'][0]['root_id']==src.source_id

def test_global_depth_limit_returns_partial(tmp_path):
 inner=tmp_path/'inner.zip'
 with zipfile.ZipFile(inner,'w') as z:z.writestr('a.txt','x')
 outer=tmp_path/'outer.zip'
 with zipfile.ZipFile(outer,'w') as z:z.write(inner,'inner.zip')
 src=inventory_paths([outer])[0][0]
 res=RecursiveExtractor(tmp_path/'out',{'max_nesting_depth':1}).process(src)
 assert res['children'][0]['status']=='success' and res['children'][0]['children'][0]['status']=='partial'

def test_global_object_and_byte_limits(tmp_path):
 outer=tmp_path/'outer.zip'
 with zipfile.ZipFile(outer,'w') as z:z.writestr('one.txt','123456789');z.writestr('two.txt','abcdefghij')
 src=inventory_paths([outer])[0][0]
 count=RecursiveExtractor(tmp_path/'count',{'max_nested_objects':1}).process(src)
 assert count.get('status')=='partial' or any(n.get('status')=='partial' for n in count['children'])
 size=RecursiveExtractor(tmp_path/'size',{'max_embedded_object_bytes':5}).process(src)
 assert size.get('status')=='partial' or any(n.get('status')=='partial' for n in size['children'])

def test_recursive_cache_hit_and_invalidation(tmp_path,monkeypatch):
 from eduagent.extractors.text import TextExtractor
 calls=[];original=TextExtractor.extract
 def counted(self,*args,**kwargs):calls.append(1);return original(self,*args,**kwargs)
 monkeypatch.setattr(TextExtractor,'extract',counted)
 srcdir=tmp_path/'in';srcdir.mkdir();f=srcdir/'a.txt';f.write_text('first')
 svc=ExtractionService(tmp_path/'cache',tmp_path/'out',options={'recursive_extraction':True})
 first=svc.run([srcdir])['results'][0];assert first['cache_status']=='miss' and len(calls)==1
 again=svc.run([srcdir])['results'][0];assert again['cache_status']=='hit' and len(calls)==1
 f.write_text('changed');changed=svc.run([srcdir])['results'][0];assert changed['cache_status']=='miss' and len(calls)==2
 svc.options['max_nesting_depth']=6;opts=svc.run([srcdir])['results'][0];assert opts['cache_status']=='miss' and len(calls)==3
 f.unlink();empty=svc.run([srcdir]);assert empty['files_seen']==0

def test_recursive_cache_rejects_missing_artifact(tmp_path,monkeypatch):
 from eduagent.extractors.media import MediaExtractor
 # Root media results carry file artifacts; deleting one invalidates the cached tree.
 image=tmp_path/'a.png'
 from PIL import Image
 Image.new('RGB',(4,4),'red').save(image)
 svc=ExtractionService(tmp_path/'cache',tmp_path/'out',options={'recursive_extraction':True})
 first=svc.run([image])['results'][0];assert first['cache_status']=='miss'
 Path(first['media_files'][0]['path']).unlink()
 again=svc.run([image])['results'][0];assert again['cache_status']=='miss'

def test_recursive_cache_rejects_corrupted_artifact(tmp_path):
 from PIL import Image
 image=tmp_path/'b.png';Image.new('RGB',(8,8),'blue').save(image)
 svc=ExtractionService(tmp_path/'cache',tmp_path/'out',options={'recursive_extraction':True})
 first=svc.run([image])['results'][0];assert first['cache_status']=='miss'
 artifact=Path(first['media_files'][0]['path']);artifact.write_bytes(b'corrupted')
 again=svc.run([image])['results'][0];assert again['cache_status']=='miss' and again['cache_miss_reason']=='artifact_hash_mismatch'

def test_identical_contents_keep_distinct_source_provenance(tmp_path,monkeypatch):
 from eduagent.extractors.text import TextExtractor
 calls=[];original=TextExtractor.extract
 def counted(self,*args,**kwargs):calls.append(1);return original(self,*args,**kwargs)
 monkeypatch.setattr(TextExtractor,'extract',counted)
 root=tmp_path/'inputs';root.mkdir();(root/'one.txt').write_text('same bytes');(root/'two.txt').write_text('same bytes')
 svc=ExtractionService(tmp_path/'cache',tmp_path/'out',options={'recursive_extraction':True})
 result=svc.run([root]);assert len(result['results'])==2 and len(calls)==1
 assert {r['provenance'][0]['uri'] for r in result['results']}=={(root/'one.txt').resolve().as_uri(),(root/'two.txt').resolve().as_uri()}
 assert sum(r['cache_status']=='miss' for r in result['results'])==1 and sum(r['cache_status']=='hit' for r in result['results'])==1
