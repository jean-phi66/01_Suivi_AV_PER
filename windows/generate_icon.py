"""Génère l'icône Windows multi-résolution `windows/app_icon.ico`."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def generate_icon(output_path: Path) -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Fond carré arrondi Navy (#1B365D) avec bordure claire (#2E75B6)
    margin = 12
    radius = 48
    draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=radius,
        fill=(0x1B, 0x36, 0x5D, 255),
        outline=(0x2E, 0x75, 0xB6, 255),
        width=8,
    )

    # Barres de progression patrimoniale
    bars = [
        (54, 154, 82, 204, (0x4A, 0x90, 0xE2, 255)),
        (98, 126, 126, 204, (0x2E, 0x75, 0xB6, 255)),
        (142, 98, 170, 204, (0x63, 0xB3, 0xED, 255)),
        (186, 68, 214, 204, (0xFF, 0xFF, 0xFF, 255)),
    ]
    for x0, y0, x1, y1, color in bars:
        draw.rounded_rectangle([x0, y0, x1, y1], radius=6, fill=color)

    # Courbe de tendance blanche
    trend_pts = [(62, 132), (110, 106), (156, 78), (202, 48)]
    draw.line(trend_pts, fill=(0xFF, 0xFF, 0xFF, 235), width=8, joint="curve")
    for px, py in trend_pts:
        r = 7
        draw.ellipse([px - r, py - r, px + r, py + r], fill=(0xF5, 0x9E, 0x0B, 255))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(output_path, format="ICO", sizes=sizes)


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "app_icon.ico"
    generate_icon(target)
    print(f"Generated {target} ({target.stat().st_size} bytes)")
