"""Fluent-style surfaces rendered with native, keyboard-accessible ttk controls."""

import tkinter as tk
from tkinter import ttk

from holodori.tk_theme import BG, BORDER, FluentTheme, MUTED, SURFACE, TEXT

ACCENT, HOVER, PRESSED = '#6D43AA', '#603B97', '#533282'


class Tooltip:
    def __init__(self, widget, text, px):
        self.widget, self.text, self.px = widget, text, px
        self.pending = self.window = None
        widget.bind('<Enter>', self.schedule, add='+')
        for event in ('<Leave>', '<ButtonPress>', '<KeyPress>', '<Destroy>'):
            widget.bind(event, self.hide, add='+')

    def schedule(self, _event=None):
        self.hide()
        self.pending = self.widget.after(500, self.show)

    def show(self):
        self.pending = None
        if not self.widget.winfo_exists():
            return
        self.window = tk.Toplevel(self.widget)
        self.window.overrideredirect(True)
        self.window.configure(bg=BORDER)
        ttk.Label(self.window, text=self.text(), style='Card.TLabel', padding=self.px(8)).pack(padx=1, pady=1)
        self.window.geometry(
            f'+{self.widget.winfo_rootx()}+{self.widget.winfo_rooty() + self.widget.winfo_height() + self.px(4)}'
        )

    def hide(self, _event=None):
        if self.pending:
            self.widget.after_cancel(self.pending)
            self.pending = None
        if self.window:
            self.window.destroy()
            self.window = None
