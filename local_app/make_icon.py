"""Creates armguard.ico (shield icon) for the Local App build."""
from PIL import Image, ImageDraw

S = 256
img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
shield = [(128, 14), (228, 52), (218, 150), (128, 242), (38, 150), (28, 52)]
d.polygon(shield, fill=(234, 179, 8, 255))
inner = [(128, 40), (204, 70), (196, 146), (128, 214), (60, 146), (52, 70)]
d.polygon(inner, fill=(15, 23, 42, 255))
d.rectangle([116, 72, 140, 170], fill=(234, 179, 8, 255))
d.rectangle([88, 100, 168, 120], fill=(234, 179, 8, 255))
img.save('armguard.ico', sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print('armguard.ico created')
