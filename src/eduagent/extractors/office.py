from pathlib import Path
import hashlib, zipfile
from eduagent.models import ExtractedContent
from .base import Extractor

def _save(blob: bytes, dest: Path, kind: str, origin: dict):
    dest.parent.mkdir(parents=True,exist_ok=True); dest.write_bytes(blob)
    return {'type':kind,'path':str(dest),'sha256':hashlib.sha256(blob).hexdigest(),'bytes':len(blob),'requires_analysis':True,'origin':origin}

class OfficeExtractor(Extractor):
    name='office'; version='2'
    def supports(self,ext,mime): return ext in {'.docx','.pptx','.xlsx'}
    def extract(self,s,p,out,options):
        ext=p.suffix.lower(); blocks=[]; tables=[]; media=[]; pieces=[]; warnings=[]; metadata={}
        try:
            if ext=='.docx':
                from docx import Document
                from docx.text.paragraph import Paragraph
                from docx.table import Table
                d=Document(p); metadata['sections']=len(d.sections)
                for el in d.element.body:
                    if el.tag.endswith('}p'):
                        para=Paragraph(el,d); t=para.text
                        if t: blocks.append({'type':'paragraph','text':t,'style':para.style.name});pieces.append(t)
                    elif el.tag.endswith('}tbl'):
                        rows=[[c.text for c in r.cells] for r in Table(el,d).rows][:options.get('max_rows',2000)]
                        tables.append({'rows':rows,'origin':{'body_element':'table','index':len(tables)}});pieces.extend(' | '.join(r) for r in rows)
                for sec_no,sec in enumerate(d.sections,1):
                    for kind,part in [('header',sec.header),('footer',sec.footer)]:
                        for para in part.paragraphs:
                            if para.text: blocks.append({'type':kind,'text':para.text,'origin':{'section':sec_no}});pieces.append(para.text)
                for rid,rel in d.part.rels.items():
                    if rel.is_external: continue
                    if any(x in rel.reltype for x in ('image','audio','video','oleObject','package')):
                        blob=rel.target_part.blob; media.append(_save(blob,out/f'{s.source_id}-docx-{rid}{Path(rel.target_ref).suffix or ".bin"}',rel.reltype.rsplit('/',1)[-1],{'relationship':rid,'document_part':rel.target_ref}))
            elif ext=='.pptx':
                from pptx import Presentation
                prs=Presentation(p);metadata['slide_count']=len(prs.slides)
                with zipfile.ZipFile(p) as z:
                    for si,slide in enumerate(prs.slides,1):
                        for sh in slide.shapes:
                            if sh.has_text_frame and sh.text: blocks.append({'type':'slide_text','slide':si,'text':sh.text});pieces.append(sh.text)
                            if sh.has_table:
                                rows=[[c.text for c in r.cells] for r in sh.table.rows][:options.get('max_rows',2000)];tables.append({'slide':si,'rows':rows});pieces.extend(' | '.join(r) for r in rows)
                            if sh.shape_type==13: media.append(_save(sh.image.blob,out/f'{s.source_id}-slide{si}-{len(media)}{Path(sh.image.filename).suffix}','image',{'slide':si,'shape_id':sh.shape_id}))
                        try:
                            note=slide.notes_slide.notes_text_frame.text
                            if note.strip(): blocks.append({'type':'notes','slide':si,'text':note});pieces.append(note)
                        except Exception: pass
                    for name in z.namelist():
                        if name.startswith('ppt/media/'):
                            blob=z.read(name); suffix=Path(name).suffix.lower()
                            if suffix in {'.mp4','.mov','.wav','.mp3','.m4a','.avi','.webm'}:
                                media.append(_save(blob,out/f'{s.source_id}-embedded-{Path(name).name}',suffix[1:],{'package_part':name}))
            else:
                from openpyxl import load_workbook
                wb=load_workbook(p,read_only=False,data_only=False); metadata['sheet_names']=wb.sheetnames
                for ws in wb.worksheets:
                    rows=[]
                    for row in ws.iter_rows(max_row=options.get('max_rows',2000),max_col=options.get('max_columns',200),values_only=False):
                        vals=[c.value for c in row]
                        if any(v is not None for v in vals): rows.append(vals)
                    tables.append({'sheet':ws.title,'rows':rows});pieces.append(f'[{ws.title}]');pieces.extend(' | '.join('' if v is None else str(v) for v in r) for r in rows)
                    for row in ws.iter_rows():
                        for cell in row:
                            if cell.comment: blocks.append({'type':'comment','sheet':ws.title,'cell':cell.coordinate,'text':cell.comment.text})
                    for image in ws._images:
                        blob=image._data(); media.append(_save(blob,out/f'{s.source_id}-{ws.title}-image{len(media)}.png','image',{'sheet':ws.title,'anchor':str(image.anchor._from.row+1)+':'+str(image.anchor._from.col+1)}))
                wb.close()
        except Exception as e:
            return ExtractedContent(source_id=s.source_id,status='failed',errors=[f'{type(e).__name__}: {e}'],extractor=ext[1:])
        return ExtractedContent(source_id=s.source_id,text='\n'.join(pieces),blocks=blocks,tables=tables,media_files=media,warnings=warnings,metadata=metadata,extractor=ext[1:],provenance=[{'source_id':s.source_id,'uri':s.uri}])
