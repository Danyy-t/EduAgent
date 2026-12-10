from pathlib import Path
import hashlib
import pytest
from eduagent.inventory import inventory_paths
from eduagent.extractors.office import OfficeExtractor
from eduagent.extractors.pdf import PDFExtractor

FX=Path(__file__).parent/'fixtures'/'documents'
@pytest.fixture(scope='module',autouse=True)
def make_fixtures():
 import runpy
 runpy.run_path(str(Path(__file__).parents[1]/'scripts'/'generate_document_fixtures.py'))['build']()
 # Package a real video binary at a PPTX media part to exercise extraction of embedded bytes.
 import zipfile
 media=Path(__file__).parent/'fixtures'/'media'/'with_audio.mp4'
 if not media.exists():
  import runpy
  runpy.run_path(str(Path(__file__).parents[1]/'scripts'/'generate_media_fixtures.py'))['build']()
 if media.exists():
  ppt=FX/'fixture.pptx';tmp=ppt.with_suffix('.tmp')
  with zipfile.ZipFile(ppt) as src,zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as dst:
   for item in src.infolist():dst.writestr(item,src.read(item.filename))
   dst.write(media,'ppt/media/embedded-video.mp4')
  tmp.replace(ppt)

def extract(path,tmp_path):
 src=inventory_paths([path])[0][0];handler=PDFExtractor() if path.suffix=='.pdf' else OfficeExtractor()
 return handler.extract(src,path,tmp_path,{'render_pdf_pages':True,'min_page_text_chars':20}),src

def test_docx_content_table_image_origin(tmp_path):
 r,s=extract(FX/'fixture.docx',tmp_path)
 assert 'Известный фрагмент DOCX' in r.text and 'Колонтитул EduAgent' in r.text and 'Подпись:' in r.text
 assert r.tables[0]['rows'][1]==['Введение','3'] and len(r.media_files)>=1
 m=r.media_files[0];assert hashlib.sha256(Path(m['path']).read_bytes()).hexdigest()==m['sha256'];assert m['origin']

def test_pptx_slides_table_notes_images(tmp_path):
 r,_=extract(FX/'fixture.pptx',tmp_path)
 assert r.metadata['slide_count']==3 and 'Уникальный текст слайда номер 3' in r.text
 assert r.tables[0]['rows'][1]==['Тест','42'] and any(b['type']=='notes' for b in r.blocks)
 assert len(r.media_files)>=3 and all(m['origin'] and m['sha256'] for m in r.media_files)

def test_xlsx_sheets_formula_comment_image(tmp_path):
 r,_=extract(FX/'fixture.xlsx',tmp_path)
 assert r.metadata['sheet_names']==['Данные','Итоги'] and '=SUM(B2:B2)' in r.text
 assert any(b['type']=='comment' for b in r.blocks) and len(r.media_files)==1

def test_pdf_pages_image_vector_and_scan(tmp_path):
 r,_=extract(FX/'fixture.pdf',tmp_path)
 assert r.metadata['page_count']==2 and 'Known PDF fragment' in r.text
 assert any(m['type']=='image' for m in r.media_files) and any(m['origin'].get('reason')=='vector_graphics' for m in r.media_files)
 scan,_=extract(FX/'scanned.pdf',tmp_path)
 assert any('text layer' in w for w in scan.warnings) and any(m['type']=='page_render' for m in scan.media_files)

def test_pptx_embedded_video_recurses_to_frames_audio(tmp_path):
 import os,shutil
 from eduagent.extractors.recursive import RecursiveExtractor
 from eduagent.inventory import inventory_paths
 ff=os.environ.get('EDUAGENT_FFMPEG') or shutil.which('ffmpeg');fp=os.environ.get('EDUAGENT_FFPROBE') or shutil.which('ffprobe')
 if not ff or not fp or not (FX/'fixture.pptx').exists():pytest.skip('embedded video fixture or FFmpeg tools unavailable')
 src=inventory_paths([FX/'fixture.pptx'])[0][0]
 res=RecursiveExtractor(tmp_path,{'ffmpeg_path':ff,'ffprobe_path':fp,'video_profile':'fast','max_video_frames':3,'audio_segment_seconds':5,'audio_segment_overlap_seconds':1}).process(src)
 def walk(x):
  yield x
  for c in x.get('children',[]):yield from walk(c)
 tree=list(walk(res));assert any(n.get('metadata',{}).get('duration_seconds',0)>=7 for n in tree),tree
 assert any(a.get('artifact_type')=='video_frame' for n in tree for a in n.get('media_files',[]))
 assert any(a.get('artifact_type')=='audio_segment' for n in tree for a in n.get('media_files',[]))

@pytest.mark.parametrize('name',['fixture.docx','fixture.pptx','fixture.xlsx','fixture.pdf'])
def test_corrupt_document_isolated(name,tmp_path):
 bad=tmp_path/name;bad.write_bytes(b'not a document');r,_=extract(bad,tmp_path/'out');assert r.status=='failed' and r.errors
