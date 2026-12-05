"""Shared supersampled artwork for the feature Tk styles."""

from PIL import Image, ImageDraw, ImageTk


def paint_photo(root, keepalive, size, unit, painter):
    canvas = Image.new('RGBA', tuple(dimension * 4 for dimension in size))
    painter(ImageDraw.Draw(canvas), canvas.size, unit * 4)
    photo = ImageTk.PhotoImage(canvas.resize(size, Image.Resampling.LANCZOS), master=root)
    keepalive.append(photo)
    return photo
