from pathlib import Path
import csv,json
from eduagent.models import ExtractedContent,SourceFile
from .base import Extractor

class TextExtractor(Extractor):
    name="text"
    version="2"
    EXTS={'.txt','.md','.markdown','.html','.htm','.csv','.json'}
    def supports(self,ext,mime): return ext in self.EXTS
    def extract(self,source:SourceFile,path:Path,output_dir:Path,options:dict):
        data=path.read_bytes(); text=None; enc=None
        for candidate in ('utf-8-sig','utf-16','cp1251','latin-1'):
            try: text=data.decode(candidate);enc=candidate;break
            except UnicodeDecodeError: pass
        blocks=[]; tables=[]; embeds=[]; warnings=[]
        ext=path.suffix.lower()
        if ext in {'.html','.htm'}:
            try: from bs4 import BeautifulSoup
            except ImportError as e: raise RuntimeError('HTML extraction requires optional dependency beautifulsoup4') from e
            soup=BeautifulSoup(text,'html.parser')
            for tag in soup(['script','style','noscript']): tag.decompose()
            for i,table in enumerate(soup.find_all('table')):
                rows=[[c.get_text(' ',strip=True) for c in row.find_all(['th','td'])] for row in table.find_all('tr')]
                tables.append({'index':i,'rows':rows[:options.get('max_rows',2000)]})
            for tag in soup.find_all(['img','audio','video','source']):
                ref=tag.get('src') or tag.get('href')
                if ref: embeds.append({'type':tag.name,'reference':ref,'external':':' in ref or ref.startswith('//')})
            text=soup.get_text('\n',strip=True)
        elif ext=='.csv':
            rows=list(csv.reader(text.splitlines()))[:options.get('max_rows',2000)]
            tables=[{'index':0,'rows':[r[:options.get('max_columns',200)] for r in rows]}]
            text='\n'.join(', '.join(r) for r in rows)
        elif ext=='.json':
            obj=json.loads(text); text=json.dumps(obj,ensure_ascii=False,indent=2)
            blocks=[{'type':'json','value':obj}]
        blocks += [{'type':'text','text':text,'source_id':source.source_id}]
        return ExtractedContent(source_id=source.source_id,text=text,blocks=blocks,tables=tables,embedded_objects=embeds,
          metadata={'encoding':enc,'extension':ext},extractor=self.name,warnings=warnings,
          provenance=[{'source_id':source.source_id,'uri':source.uri}])
