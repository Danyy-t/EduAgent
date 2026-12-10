"""Create a deterministic, local-only Vision fixture (no network access)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "docs" / "demo_local_ai" / "vision_shapes.png"
OUT.parent.mkdir(parents=True, exist_ok=True)
image = Image.new("RGB", (900, 520), "white")
draw = ImageDraw.Draw(image)
draw.ellipse((95, 110, 345, 360), fill="#e53935")
draw.rectangle((540, 145, 800, 325), fill="#1565c0")
labels = [(95, 360, 345, 495, "КРАСНЫЙ КРУГ"), (510, 360, 835, 495, "СИНИЙ ПРЯМОУГОЛЬНИК")]
for left, top, right, bottom, text in labels:
    size = 32
    while size > 12:
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", size)
        except OSError:
            font = ImageFont.load_default()
        box = draw.textbbox((0, 0), text, font=font)
        if box[2] - box[0] <= right - left - 12:
            break
        size -= 2
    draw.text((left + (right-left-(box[2]-box[0]))/2, top + 20), text, fill="black", font=font)
image.save(OUT, format="PNG")
print(OUT)
