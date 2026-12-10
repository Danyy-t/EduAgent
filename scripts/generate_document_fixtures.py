from pathlib import Path
import fitz
from PIL import Image,ImageDraw
from docx import Document
from docx.shared import Inches
from pptx import Presentation
from pptx.util import Inches as PInches
from pptx.enum.shapes import MSO_SHAPE
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.comments import Comment

ROOT=Path(__file__).resolve().parents[1]/'tests'/'fixtures'/'documents'
def build():
 ROOT.mkdir(parents=True,exist_ok=True)
 pic=ROOT/'fixture.png'; im=Image.new('RGB',(240,120),'white');d=ImageDraw.Draw(im);d.rectangle((10,10,230,110),outline='blue',width=4);d.text((25,45),'EduAgent схема',fill='black');im.save(pic)
 doc=Document();doc.add_heading('Документ для интеграционного теста',0);doc.add_heading('Раздел первый',1);doc.add_paragraph('Известный фрагмент DOCX: учебный материал проверяется.');t=doc.add_table(rows=2,cols=2);t.cell(0,0).text='Тема';t.cell(0,1).text='Часы';t.cell(1,0).text='Введение';t.cell(1,1).text='3';doc.add_picture(str(pic),width=Inches(2));doc.add_paragraph('Подпись: схема учебного процесса');doc.sections[0].footer.paragraphs[0].text='Колонтитул EduAgent';doc.save(ROOT/'fixture.docx')
 prs=Presentation()
 for i in range(3):
  slide=prs.slides.add_slide(prs.slide_layouts[6]);tb=slide.shapes.add_textbox(PInches(.5),PInches(.3),PInches(8),PInches(.7));tb.text_frame.text=f'Слайд {i+1}: Заголовок';tx=slide.shapes.add_textbox(PInches(.5),PInches(1),PInches(8),PInches(.7));tx.text_frame.text=f'Уникальный текст слайда номер {i+1}';slide.shapes.add_picture(str(pic),PInches(.5),PInches(2),width=PInches(2))
  if i==0:
   tab=slide.shapes.add_table(2,2,PInches(3),PInches(2),PInches(3),PInches(1)).table;tab.cell(0,0).text='Показатель';tab.cell(0,1).text='Значение';tab.cell(1,0).text='Тест';tab.cell(1,1).text='42'
  try: slide.notes_slide.notes_text_frame.text=f'Заметки докладчика {i+1}'
  except Exception: pass
 prs.save(ROOT/'fixture.pptx')
 wb=Workbook();ws=wb.active;ws.title='Данные';ws.append(['Показатель','Значение']);ws.append(['Количество',7]);ws['B3']='=SUM(B2:B2)';ws['A2'].comment=Comment('Комментарий к ячейке','EduAgent');ws.add_image(XLImage(str(pic)),'D2');ws2=wb.create_sheet('Итоги');ws2.append(['Итог']);ws2.append(['Проверка']);wb.save(ROOT/'fixture.xlsx')
 pdf=fitz.open();p=pdf.new_page();p.insert_text((72,72),'Known PDF fragment: first page');p.draw_rect(fitz.Rect(70,100,250,180),color=(0,0,1));p.insert_image(fitz.Rect(280,100,450,190),filename=str(pic));p2=pdf.new_page();p2.insert_text((72,72),'Known PDF fragment: second page');pdf.save(ROOT/'fixture.pdf');pdf.close()
 scan=fitz.open();page=scan.new_page();page.insert_image(page.rect,filename=str(pic));scan.save(ROOT/'scanned.pdf');scan.close()
 print(ROOT)
if __name__=='__main__': build()
