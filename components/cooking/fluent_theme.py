"""Cooking's native ttk visual theme. Raster tiles are created once per DPI."""

from holodori.tk_theme import BG, BORDER, CARD_BORDER, FluentTheme as BaseFluentTheme, MUTED, SURFACE, TEXT

ACCENT, HOVER, PRESSED, ACTION_TEXT = '#F15B60', '#E9545A', '#E24D54', '#211010'


class FluentTheme(BaseFluentTheme):
    def __init__(self, root, scale):
        super().__init__(
            root,
            scale,
            accent=ACCENT,
            hover=HOVER,
            pressed=PRESSED,
            action_text=ACTION_TEXT,
            primary_focus='#A9343B',
            prefix='Cooking',
            label_bg=SURFACE,
            disabled_fg='#929292',
            disabled_border=CARD_BORDER,
            stop_icon_color=TEXT,
            field_height=64,
            info_hover='#FCEBEC',
            info_pressed='#F8DCDD',
            subtle_padding=(8, 4),
            has_entry=True,
            entry_inset_y=True,
            combo_arrow_size=(28, 14),
            compact_combo_padding=None,
            has_checkbox=True,
            extra_buttons=(('PageInfo', BG, '#FCEBEC', '#F8DCDD', MUTED, None, BG, 0),),
        )
        s = self.style
        s.configure('Intro.TLabel', background=BG, foreground=MUTED)
        s.configure('Page.TCheckbutton', background=BG)
        s.map('Page.TCheckbutton', background=[('active', BG)])
        s.configure('Card.TCheckbutton', background=SURFACE)
        s.map('Card.TCheckbutton', background=[('disabled', SURFACE), ('active', SURFACE)])
        self.operation_icons = {kind: self.icon(kind, ACTION_TEXT, 16) for kind in ('play', 'pause')}
        self.stop_icon = self.stop_icons['normal']
        self.disabled_play_icon = self.play_icons['disabled']
        self.disabled_stop_icon = self.stop_icons['disabled']
