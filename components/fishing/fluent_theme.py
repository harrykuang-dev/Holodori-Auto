"""Cached Fluent surfaces with native ttk input and keyboard behavior."""

from holodori.tk_theme import BG, BORDER, CARD_BORDER, FluentTheme as BaseFluentTheme, MUTED, SURFACE, TEXT

ACCENT, HOVER, PRESSED, ACCENT_TEXT = '#72B6E8', '#62A9DC', '#529ACD', '#102C40'


class FluentTheme(BaseFluentTheme):
    def __init__(self, root, scale):
        super().__init__(
            root,
            scale,
            accent=ACCENT,
            hover=HOVER,
            pressed=PRESSED,
            action_text=ACCENT_TEXT,
            primary_focus=ACCENT_TEXT,
            prefix=f'Fishing{round(scale * 96)}',
            base_font='TkDefaultFont',
            title_font='FishingTitleFont',
            count_font='FishingCountFont',
            button_padding=(12, 10),
            button_content_padding=1,
            disabled_border=CARD_BORDER,
            stop_icon_color=TEXT,
            info_name='Help',
            info_backdrop=BG,
            info_hover='#DFEFFB',
            info_pressed='#CCE4F7',
            info_padding=3,
            has_subtle=False,
            has_entry=True,
            combo_padding=(8, 5),
            compact_combo_padding=None,
            has_checkbox=True,
            radio_width=24,
            radio_padding=0,
            listbox_select=True,
            cache_styles=True,
        )
