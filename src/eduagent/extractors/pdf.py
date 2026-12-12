from pathlib import Path
import hashlib
from eduagent.models import ExtractedContent,SourceFile
from .base import Extractor
class PDFExtractor(Extractor):
    name='pdf'
    version='2'
    def supports(self,ext,mime): return ext=='.pdf' or mime=='application/pdf'
    def extract(self,s,p,out,options):
        try: import fitz
        except ImportError: return ExtractedContent(source_id=s.source_id,status='failed',errors=['Install optional dependency: uv sync --extra documents'],extractor='pdf')
        blocks=[];media=[];warnings=[];texts=[]
        try:
            doc=fitz.open(p)
            if doc.needs_pass: return ExtractedContent(source_id=s.source_id,status='failed',errors=['PDF is password protected'],extractor='pymupdf')
            max_pages=int(options.get('max_pdf_pages',500))
            for idx,page in enumerate(list(doc)[:max_pages],1):
                text=page.get_text();texts.append(text);blocks.append({'type':'page_text','page':idx,'text':text})
                scant= len(text.strip())<options.get('min_page_text_chars',30)
                if scant: warnings.append(f'Page {idx} has no/insufficient text layer; visual analysis required')
                vector=bool(page.get_drawings())
                for n,img in enumerate(page.get_images(full=True)):
                    try:
                        blob=doc.extract_image(img[0]); dest=out/f'{s.source_id}-page{idx}-image{n}.{blob["ext"]}';dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(blob['image'])
                        blob=Path(dest).read_bytes();media.append({'type':'image','path':str(dest),'sha256':hashlib.sha256(blob).hexdigest(),'bytes':len(blob),'requires_analysis':True,'origin':{'page':idx,'xref':img[0]}})
                    except Exception as e: warnings.append(f'Page {idx} image extraction: {e}')
                if options.get('render_pdf_pages') and (scant or vector):
                    dest=out/f'{s.source_id}-page{idx}.png';dest.parent.mkdir(parents=True,exist_ok=True);page.get_pixmap(matrix=fitz.Matrix(1.5,1.5)).save(dest);blob=dest.read_bytes();media.append({'type':'page_render','path':str(dest),'sha256':hashlib.sha256(blob).hexdigest(),'bytes':len(blob),'requires_analysis':True,'origin':{'page':idx,'reason':'scan' if scant else 'vector_graphics'}})
            doc.close()
        except Exception as e: return ExtractedContent(source_id=s.source_id,status='failed',errors=[f'{type(e).__name__}: {e}'],extractor='pymupdf')
        return ExtractedContent(source_id=s.source_id,text='\n'.join(texts),blocks=blocks,media_files=media,warnings=warnings,extractor='pymupdf',metadata={'page_count':len(texts)},provenance=[{'source_id':s.source_id,'uri':s.uri}])
