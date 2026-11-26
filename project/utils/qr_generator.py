# qr_generator.py
# Unified QR Code Generator for ARMGUARD — every pistol, rifle and personnel QR.
#
# FIX: codes were drawn grey (#888888) on BLACK — an inverted, low-contrast code that many
# handheld/USB scanners refuse to read and that fades badly on printed tags.
# Now: standard BLACK modules on WHITE with the 4-module quiet zone the QR spec requires,
# rendered at an exact integer pixel size per module (no blur from resizing).

from io import BytesIO
from pathlib import Path

import qrcode
from PIL import Image

QUIET_ZONE = 4          # modules of white border (ISO/IEC 18004 minimum)


def _render(data, size):
    qr = qrcode.QRCode(
        version=None,                                       # smallest version that fits
        error_correction=qrcode.constants.ERROR_CORRECT_H,  # survives ~30 % damage
        box_size=1,
        border=QUIET_ZONE,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color='black', back_color='white').convert('RGB')
    modules = img.size[0]
    scale = max(1, size // modules)                         # whole pixels per module
    img = img.resize((modules * scale, modules * scale), Image.Resampling.NEAREST)
    if img.size[0] != size:                                 # pad (white) to the exact size
        canvas = Image.new('RGB', (size, size), 'white')
        off = (size - img.size[0]) // 2
        canvas.paste(img, (off, off))
        img = canvas
    return img


def generate_qr_code(data, output_path=None, size=600):
    """Generate a crisp black-on-white QR code (600×600 px, 300 DPI by default).

    Returns a Path when output_path is given, otherwise a PIL Image.
    """
    if not data:
        raise ValueError('Cannot generate a QR code for empty data.')
    img = _render(str(data), size)
    if output_path:
        img.save(output_path, format='PNG', optimize=True, dpi=(300, 300))
        return Path(output_path)
    return img


def generate_qr_code_to_buffer(data, size=600):
    """Same QR code as a BytesIO PNG buffer (for Django ImageFields)."""
    img = generate_qr_code(data, output_path=None, size=size)
    buffer = BytesIO()
    img.save(buffer, format='PNG', optimize=True, dpi=(300, 300))
    buffer.seek(0)
    return buffer
