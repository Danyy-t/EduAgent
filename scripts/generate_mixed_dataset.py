from pathlib import Path
import shutil,zipfile
ROOT=Path(__file__).resolve().parents[1];DEST=ROOT/'tests'/'fixtures'/'mixed_dataset'
def build():
 docs=ROOT/'tests'/'fixtures'/'documents';media=ROOT/'tests'/'fixtures'/'media'
 DEST.mkdir(parents=True,exist_ok=True)
 groups={'Тема 1':['fixture.docx','fixture.pdf','fixture.png'],'Тема 2':['fixture.pptx','with_audio.mp4','audio.wav'],'Тема 3':['fixture.xlsx','scanned.pdf','corrupt.mp4']}
 for folder,names in groups.items():
  target=DEST/folder;target.mkdir(exist_ok=True)
  for name in names:
   src=(docs/name) if (docs/name).exists() else media/name
   if src.exists():shutil.copy2(src,target/src.name)
 (DEST/'Тема 1'/'duplicate.txt').write_text('same bytes duplicate',encoding='utf-8');shutil.copy2(DEST/'Тема 1'/'duplicate.txt',DEST/'Тема 2'/'duplicate-copy.txt')
 (DEST/'Тема 3'/'unknown.xyz').write_bytes(b'unknown type')
 inner=DEST/'nested.zip'
 with zipfile.ZipFile(inner,'w') as z:z.write(DEST/'Тема 1'/'fixture.docx','lesson/fixture.docx')
 outer=DEST/'outer.zip'
 with zipfile.ZipFile(outer,'w') as z:z.write(inner,'nested.zip')
 inner.unlink()
 print(DEST)
if __name__=='__main__':build()
