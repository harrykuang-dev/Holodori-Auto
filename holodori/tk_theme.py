import os
from pathlib import Path
import tkinter as tk
from tkinter import font as tkfont, ttk
from PIL import Image, ImageDraw, ImageFont, ImageTk

BG, SURFACE, TEXT, MUTED = '#F5F5F5', '#FFFFFF', '#242424', '#616161'
BORDER, CARD_BORDER = '#D1D1D1', '#E5E5E5'
PAGE_MARGIN = 12
CARD_GAP = 10
CARD_PADDING = (16, 12)

UI_FONT = 'Segoe UI'
_UI_FONT_FALLBACKS = (UI_FONT, 'Microsoft YaHei UI', 'Microsoft JhengHei UI', 'Arial')
_TK_STANDARD_FONTS = ('TkDefaultFont', 'TkTextFont', 'TkFixedFont', 'TkMenuFont', 'TkHeadingFont')
_NAMED_FONT_SPECS = {
    'link': ('UiLinkFont', 10, 'normal', True),
    'section': ('UiSectionFont', 11, 'bold', False),
    'lead': ('UiLeadFont', 11, 'normal', False),
    'small': ('UiSmallFont', 9, 'normal', False),
    'small_bold': ('UiSmallBoldFont', 9, 'bold', False),
    'count': ('UiCountFont', 16, 'bold', False),
    'title': ('UiTitleFont', 18, 'bold', False),
    'title_compact': ('UiCompactTitleFont', 16, 'bold', False),
}
_FONT_ROLE_NAMES = {
    'body': 'TkDefaultFont',
    'log': 'TkTextFont',
    **{role: spec[0] for role, spec in _NAMED_FONT_SPECS.items()},
}


def resolve_ui_font(root):
    cached = getattr(root, '_holodori_ui_font', None)
    if cached:
        return cached
    try:
        available = set(tkfont.families(root))
    except Exception:
        available = set()
    chosen = next((family for family in _UI_FONT_FALLBACKS if family in available), None)
    if not chosen:
        try:
            chosen = tkfont.nametofont('TkDefaultFont', root=root).actual()['family']
        except Exception:
            chosen = UI_FONT
    root._holodori_ui_font = chosen
    return chosen


def ui_font_name(role='body'):
    return _FONT_ROLE_NAMES[role]


def configure_ui_fonts(root, *, dpi=None):
    if dpi is not None:
        root.tk.call('tk', 'scaling', dpi / 72)
    family = resolve_ui_font(root)
    existing = set(tkfont.names(root))
    for name in _TK_STANDARD_FONTS:
        if name in existing:
            tkfont.nametofont(name, root=root).configure(family=family, size=10, weight='normal', underline=False)
    registry = getattr(root, '_holodori_fonts', None)
    if registry is None:
        registry = {}
        root._holodori_fonts = registry
    for name, size, weight, underline in _NAMED_FONT_SPECS.values():
        if name in existing:
            tkfont.nametofont(name, root=root).configure(
                family=family, size=size, weight=weight, underline=underline,
            )
        else:
            registry[name] = tkfont.Font(
                root=root, name=name, family=family, size=size, weight=weight, underline=underline,
            )
    root.option_add('*TCombobox*Listbox.font', 'TkDefaultFont')
    return family


def _load_symbol_font(size_px):
    fonts_dir = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    for filename in ('segoeui.ttf', 'msyh.ttc', 'arial.ttf'):
        candidate = fonts_dir / filename
        if candidate.is_file():
            try:
                return ImageFont.truetype(str(candidate), size_px)
            except OSError:
                continue
    return ImageFont.load_default()


_NO_LINE_START = frozenset('，。；：、！？）」』】》〉…·％%)]}.,;:!?')
_NO_LINE_END = frozenset('（「『【《〈([“‘')


def _is_cjk_breakable(ch):
    code = ord(ch)
    return (
        0x3040 <= code <= 0x30FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
    )


def _is_standalone_punct(text, index):
    ch = text[index]
    if ch in '.,':
        prev_alnum = index > 0 and text[index - 1].isascii() and text[index - 1].isalnum()
        next_alnum = index + 1 < len(text) and text[index + 1].isascii() and text[index + 1].isalnum()
        return not (prev_alnum and next_alnum)
    return ch in _NO_LINE_START or ch in _NO_LINE_END


def _split_oversized_token(token, font, max_width):
    if font.measure(token) <= max_width:
        return [token]
    parts = []
    current = ''
    for ch in token:
        candidate = current + ch
        if current and font.measure(candidate) > max_width:
            parts.append(current)
            current = ch
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def _wrap_paragraph(text, font, max_width):
    if not text or max_width <= 0:
        return text
    raw = []
    index, length = 0, len(text)
    while index < length:
        ch = text[index]
        if ch == ' ':
            raw.append(('space', ' '))
            index += 1
        elif _is_cjk_breakable(ch):
            raw.append(('cjk', ch))
            index += 1
        elif (ch in _NO_LINE_START or ch in _NO_LINE_END) and _is_standalone_punct(text, index):
            raw.append(('punct', ch))
            index += 1
        else:
            end = index + 1
            while end < length:
                nxt = text[end]
                if nxt == ' ' or _is_cjk_breakable(nxt):
                    break
                if (nxt in _NO_LINE_START or nxt in _NO_LINE_END) and _is_standalone_punct(text, end):
                    break
                end += 1
            raw.append(('word', text[index:end]))
            index = end

    units = []
    pos = 0
    while pos < len(raw):
        kind, tok = raw[pos]
        if kind == 'space':
            units.append(('space', ' '))
            pos += 1
            continue
        piece = tok
        while piece[-1] in _NO_LINE_END and pos + 1 < len(raw) and raw[pos + 1][0] != 'space':
            pos += 1
            piece += raw[pos][1]
        while pos + 1 < len(raw) and raw[pos + 1][0] != 'space' and raw[pos + 1][1] in _NO_LINE_START:
            pos += 1
            piece += raw[pos][1]
        units.append(('atom', piece))
        pos += 1

    lines = []
    current = ''
    pending = ''
    for kind, tok in units:
        if kind == 'space':
            if current:
                pending = ' '
            continue
        candidate = current + pending + tok
        if not current:
            if font.measure(tok) <= max_width:
                current = tok
            else:
                chunks = _split_oversized_token(tok, font, max_width)
                lines.extend(chunks[:-1])
                current = chunks[-1]
            pending = ''
        elif font.measure(candidate) <= max_width:
            current = candidate
            pending = ''
        else:
            lines.append(current)
            if font.measure(tok) <= max_width:
                current = tok
            else:
                chunks = _split_oversized_token(tok, font, max_width)
                lines.extend(chunks[:-1])
                current = chunks[-1]
            pending = ''
    if current:
        lines.append(current)
    return '\n'.join(lines)


def wrap_dialog_text(text, font, max_width):
    if not text:
        return ''
    return '\n'.join(_wrap_paragraph(line, font, max_width) if line else '' for line in str(text).split('\n'))


def _wrap_link_text(text, font, max_width):
    raw = str(text)
    if not raw or max_width <= 0 or font.measure(raw) <= max_width:
        return raw
    tokens = []
    start = 0
    for index, ch in enumerate(raw):
        if ch in ('\\', '/'):
            tokens.append(raw[start:index + 1])
            start = index + 1
    if start < len(raw):
        tokens.append(raw[start:])
    lines = []
    current = ''
    for token in tokens:
        candidate = current + token
        if not current:
            chunks = _split_oversized_token(token, font, max_width)
            lines.extend(chunks[:-1])
            current = chunks[-1]
        elif font.measure(candidate) <= max_width:
            current = candidate
        else:
            lines.append(current)
            chunks = _split_oversized_token(token, font, max_width)
            lines.extend(chunks[:-1])
            current = chunks[-1]
    if current:
        lines.append(current)
    return '\n'.join(lines)


def build_developer_help_dialog(
    root,
    px,
    theme,
    *,
    title,
    heading,
    body,
    folder_intro=None,
    folder_text,
    on_open_folder,
    detail,
    project_heading,
    project_url,
    on_open_project,
    close_text,
    on_close,
    link_color='#0067C0',
    close_style='Primary.TButton',
    wrap_dp=480,
    icon_path=None,
    modal=False,
):
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title(title)
    dialog.transient(root)
    dialog.resizable(False, False)
    dialog.configure(bg=BG)
    if icon_path:
        try:
            dialog.iconbitmap(default=str(icon_path))
        except tk.TclError:
            pass
    panel = ttk.Frame(dialog, name='panel', padding=px(20))
    panel.pack(fill='both', expand=True)
    max_wrap = max(px(280), root.winfo_screenwidth() - px(80))
    body_font = tkfont.nametofont(theme.base_font, root=root)
    link_font = tkfont.nametofont(theme.font('link'), root=root)
    wrap = min(max(px(wrap_dp), link_font.measure(str(project_url)) + px(4)), max_wrap)

    def bind_link(widget, callback):
        for sequence in ('<Button-1>', '<Return>', '<space>'):
            widget.bind(sequence, lambda _event, fn=callback: fn())

    content = ttk.Frame(panel, name='content', style='Card.TFrame', padding=px(16))
    content.pack(fill='x', pady=(0, px(12)))
    ttk.Label(content, text=heading, style='Card.TLabel', font=theme.font('section')).pack(anchor='w', pady=(0, px(8)))
    ttk.Label(
        content, name='body', text=wrap_dialog_text(body, body_font, wrap),
        style='CardMuted.TLabel', wraplength=0, justify='left',
    ).pack(anchor='w')
    if folder_intro:
        ttk.Label(
            content, text=wrap_dialog_text(folder_intro, body_font, wrap),
            style='CardMuted.TLabel', wraplength=0, justify='left',
        ).pack(anchor='w', pady=(px(10), 0))
    folder_link = ttk.Label(
        content, name='diagnostic_link', text=_wrap_link_text(folder_text, link_font, wrap), style='Card.TLabel',
        foreground=link_color, font=theme.font('link'), cursor='hand2', takefocus=True,
        wraplength=0, justify='left',
    )
    folder_link.pack(anchor='w', pady=(px(4), 0))
    bind_link(folder_link, on_open_folder)
    ttk.Label(
        content, name='details', text=wrap_dialog_text(detail, body_font, wrap),
        style='CardMuted.TLabel', wraplength=0, justify='left',
    ).pack(anchor='w', pady=(px(10), 0))

    project = ttk.Frame(panel, name='project', style='Card.TFrame', padding=px(16))
    project.pack(fill='x', pady=(0, px(12)))
    ttk.Label(project, name='project_label', text=project_heading, style='Card.TLabel', font=theme.font('section')).pack(anchor='w', pady=(0, px(8)))
    project_link = ttk.Label(
        project, name='project_link', text=_wrap_link_text(project_url, link_font, wrap), style='Card.TLabel',
        foreground=link_color, font=theme.font('link'), cursor='hand2', takefocus=True,
        wraplength=0, justify='left',
    )
    project_link.pack(anchor='w')
    bind_link(project_link, on_open_project)

    close_button = ttk.Button(panel, text=close_text, style=close_style, command=on_close)
    close_button.pack(anchor='e')
    dialog.protocol('WM_DELETE_WINDOW', on_close)
    dialog.bind('<Escape>', lambda _event: on_close())
    center_dialog(root, dialog)
    if modal:
        dialog.grab_set()
    close_button.focus_set()
    return dialog


def paint_photo(root, keepalive, size, unit, painter, *, tile=None):
    canvas = Image.new('RGBA', tuple(dimension * 4 for dimension in size))
    painter(ImageDraw.Draw(canvas), canvas.size, unit * 4)
    image = canvas.resize(size, Image.Resampling.LANCZOS)
    if tile is not None:
        image = extend_tile(image, tile)
    photo = ImageTk.PhotoImage(image, master=root)
    keepalive.append(photo)
    return photo


def extend_tile(image, size):
    width, height = image.size
    new_width, new_height = size
    if new_width > width:
        middle = width // 2
        expanded = Image.new(image.mode, (new_width, height))
        expanded.paste(image.crop((0, 0, middle, height)), (0, 0))
        expanded.paste(image.crop((middle, 0, middle + 1, height)).resize(
            (new_width - width, height), Image.Resampling.NEAREST), (middle, 0))
        expanded.paste(image.crop((middle, 0, width, height)), (new_width - width + middle, 0))
        image = expanded
        width = new_width
    if new_height > height:
        middle = height // 2
        expanded = Image.new(image.mode, (width, new_height))
        expanded.paste(image.crop((0, 0, width, middle)), (0, 0))
        expanded.paste(image.crop((0, middle, width, middle + 1)).resize(
            (width, new_height - height), Image.Resampling.NEAREST), (0, middle))
        expanded.paste(image.crop((0, middle, width, height)), (0, new_height - height + middle))
        image = expanded
    return image


def center_dialog(root, dialog):
    import ctypes
    from ctypes import wintypes

    dialog.update_idletasks()
    width, height = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    x = root.winfo_rootx() + (root.winfo_width() - width) // 2
    y = root.winfo_rooty() + (root.winfo_height() - height) // 2
    dialog.geometry(f'{width}x{height}{x:+}{y:+}')
    dialog.deiconify()
    dialog.update_idletasks()
    try:
        user32 = ctypes.windll.user32

        class MonitorInfo(ctypes.Structure):
            _fields_ = [
                ('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                ('work', wintypes.RECT), ('flags', wintypes.DWORD),
            ]

        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        parent = int(root.tk.call('wm', 'frame', root._w), 0)
        child = int(dialog.tk.call('wm', 'frame', dialog._w), 0)
        info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        parent_rect, child_rect = wintypes.RECT(), wintypes.RECT()
        if (user32.GetMonitorInfoW(user32.MonitorFromWindow(parent, 2), ctypes.byref(info))
                and user32.GetWindowRect(parent, ctypes.byref(parent_rect))
                and user32.GetWindowRect(child, ctypes.byref(child_rect))):
            width = child_rect.right - child_rect.left
            height = child_rect.bottom - child_rect.top
            x = (parent_rect.left + parent_rect.right - width) // 2
            y = (parent_rect.top + parent_rect.bottom - height) // 2
            x = max(info.work.left, min(x, info.work.right - width))
            y = max(info.work.top, min(y, info.work.bottom - height))
            user32.SetWindowPos(child, None, x, y, 0, 0, 0x0015)
    except (AttributeError, OSError):
        pass


class FluentTheme:
    def __init__(
        self,
        root,
        px_or_scale,
        *,
        accent='#6D43AA',
        hover='#603B97',
        pressed='#533282',
        action_text='#FFFFFF',
        focus_border=None,
        primary_focus='#45216F',
        prefix='Fluent',
        base_font=None,
        title_font=None,
        count_font=None,
        label_bg=BG,
        button_padding=(10, 5),
        button_content_padding=None,
        disabled_fg='#A0A0A0',
        disabled_border='#EEEEEE',
        stop_icon_color='white',
        field_height=48,
        info_name='Info',
        info_backdrop=SURFACE,
        info_hover='#F0EBF7',
        info_pressed='#E4DCEF',
        info_padding=0,
        info_content_padding=2.5,
        has_subtle=True,
        subtle_padding=(8, 2),
        has_entry=False,
        entry_inset_y=False,
        combo_padding=(8, 2),
        compact_combo_padding=(8, 1),
        combo_arrow_size=(28, 20),
        has_checkbox=False,
        check_width=20,
        check_disabled_fill='#E5E5E5',
        check_outline=BORDER,
        check_disabled_outline=CARD_BORDER,
        check_tick_width=1.5,
        radio_width=21,
        radio_padding=(0, 4),
        listbox_select=False,
        extra_buttons=(),
        cache_styles=False,
    ):
        self.root = root
        self.images = []
        self.prefix = prefix
        self.accent = accent
        self.action_text = action_text
        self.focus_border = focus_border or accent
        self.primary_focus = primary_focus or accent
        self.disabled_fg = disabled_fg
        self.disabled_border = disabled_border
        self.field_height = field_height
        self.ui_font = configure_ui_fonts(root)
        self.base_font = base_font or ui_font_name('body')
        title_font = title_font or ui_font_name('title')
        count_font = count_font or ui_font_name('count')
        self.button_padding = button_padding
        self.button_content_padding = button_content_padding
        if callable(px_or_scale):
            self.px = px_or_scale
            self._unit = None
        else:
            self.scale = px_or_scale
            self.px = lambda value: max(1, round(value * self.scale))
            self._unit = self.scale

        self.style = s = ttk.Style(root)
        s.theme_use('clam')
        s.configure('.', font=self.base_font, background=BG, foreground=TEXT)
        s.configure('TFrame', background=BG)
        s.configure('Surface.TFrame', background=SURFACE)
        s.configure('TLabel', background=label_bg, foreground=TEXT)
        s.configure('Muted.TLabel', foreground=MUTED)
        s.configure('Title.TLabel', background=BG, font=title_font)
        s.configure('Card.TLabel', background=SURFACE)
        s.configure('CardMuted.TLabel', background=SURFACE, foreground=MUTED)
        s.configure('CardStatus.TLabel', background=SURFACE, font=self.base_font)
        s.configure('Count.TLabel', background=SURFACE, font=count_font)
        s.configure('Profit.TLabel', background=SURFACE, font=ui_font_name('lead'))

        self.surface('Card', SURFACE, CARD_BORDER, 8, BG)
        for name, fill, border in (
            ('Field', SURFACE, BORDER),
            ('FocusField', SURFACE, self.focus_border),
            ('DisabledField', '#F0F0F0', CARD_BORDER),
        ):
            self.surface(name, fill, border, 4, SURFACE)

        self.button('Primary', accent, hover, pressed, action_text)
        self.button('Secondary', SURFACE, '#F5F5F5', '#EBEBEB', TEXT, BORDER)
        if has_subtle:
            self.button('Subtle', BG, '#EBEBEB', '#E0E0E0', MUTED)
            s.configure('Subtle.TButton', padding=(self.px(subtle_padding[0]), self.px(subtle_padding[1])))
        if info_name:
            self.button(
                info_name, info_backdrop, info_hover, info_pressed, MUTED,
                backdrop=info_backdrop, content_padding=info_content_padding,
                border_radius=5, border_inset=5, image_size=(48, 48),
            )
            pad = self.px(info_padding) if isinstance(info_padding, int) and info_padding else info_padding
            s.configure(f'{info_name}.TButton', padding=pad)
        for spec in extra_buttons:
            name, fill, bhover, bpressed, fg, border, backdrop, pad = spec
            self.button(name, fill, bhover, bpressed, fg, border, backdrop=backdrop)
            if pad is not None:
                scaled = (self.px(pad[0]), self.px(pad[1])) if isinstance(pad, tuple) else (self.px(pad) if pad else 0)
                s.configure(f'{name}.TButton', padding=scaled)

        self.help_icon = self.icon('help', MUTED, 16)
        self.help_disabled_icon = self.icon('help', '#A0A0A0', 16)
        self.play_icons = {k: self.icon('play', c, 16) for k, c in (('normal', action_text), ('disabled', '#A0A0A0'))}
        self.stop_icons = {k: self.icon('stop', c, 16) for k, c in (('normal', stop_icon_color), ('disabled', '#A0A0A0'))}

        self._install_fields(has_entry=has_entry, entry_inset_y=entry_inset_y,
                             combo_padding=combo_padding, compact_combo_padding=compact_combo_padding,
                             combo_arrow_size=combo_arrow_size, listbox_select=listbox_select)
        if has_checkbox:
            self._install_checkbox(check_disabled_fill, check_outline, check_disabled_outline,
                                   check_tick_width, width=check_width)
        self._install_radio(radio_width, radio_padding)

        s.configure('Vertical.TScrollbar', background='#D6D6D6', troughcolor=SURFACE,
                    borderwidth=0, arrowsize=0, width=self.px(6), relief='flat')
        s.map('Vertical.TScrollbar', background=[('pressed', '#999999'), ('active', '#ADADAD')])
        s.layout('Vertical.TScrollbar', [('Vertical.Scrollbar.trough', {'sticky': 'ns', 'children': [
            ('Vertical.Scrollbar.thumb', {'expand': True, 'sticky': 'nswe'})]})])

        if cache_styles:
            names = ('Card.TFrame', 'Primary.TButton', 'Secondary.TButton', f'{info_name}.TButton',
                     'TEntry', 'TCombobox', 'TCheckbutton', 'TRadiobutton', 'Vertical.TScrollbar')
            self.layouts = {name: s.layout(name) for name in names}
            self.configs = {name: s.configure(name) for name in names}
        else:
            self.layouts = {}
            self.configs = {}

    def font(self, role='body'):
        return ui_font_name(role)

    def log_options(self):
        pad = self.px(4)
        return {'font': ui_font_name('log'), 'padx': pad, 'pady': pad, 'spacing3': pad}

    def activate(self):
        for name, layout in self.layouts.items():
            self.style.layout(name, layout)
            self.style.configure(name, **self.configs[name])

    def raster(self, size, painter, *, tile_span=None):
        dimensions = tuple(max(1, self.px(n)) for n in size)
        unit = self._unit if self._unit is not None else self.px(1)
        tile = tuple(self.px(n) for n in tile_span) if tile_span else None
        return paint_photo(self.root, self.images, dimensions, unit, painter, tile=tile)

    def rounded(self, fill, border, radius, background, size=None):
        size = size or (240, self.field_height)

        def paint(draw, dimensions, unit):
            if background:
                draw.rectangle((0, 0, *dimensions), fill=background)
            edge = max(1, round(unit))
            draw.rounded_rectangle((edge / 2, edge / 2, dimensions[0] - edge / 2, dimensions[1] - edge / 2),
                                   radius=round(radius * unit), fill=fill, outline=border, width=edge)

        tile_span = (640, 160) if size == (48, 48) or size[0] >= 240 else None
        return self.raster(size, paint, tile_span=tile_span)

    def _create_element(self, name, image, *states, border, width, height, padding=None):
        full = f'{self.prefix}.{name}' if self.prefix else name
        if full not in self.style.element_names():
            options = {'border': border, 'width': width, 'height': height, 'sticky': 'nswe'}
            if padding is not None:
                options['padding'] = padding
            self.style.element_create(full, 'image', image, *states, **options)
        return full

    def surface(self, name, fill, border, radius, background=None):
        size = (480, 320) if name == 'Card' else (320, self.field_height)
        photo = self.rounded(fill, border, radius, background or SURFACE, size)
        elem_name = f'{name}.border' if self.prefix == 'Fluent' else f'{self.prefix}.{name}.border'
        if elem_name not in self.style.element_names():
            self.style.element_create(elem_name, 'image', photo, border=self.px(radius + 2),
                                      width=self.px(2 * radius + 5), height=self.px(2 * radius + 5), sticky='nswe')
        self.style.layout(f'{name}.TFrame', [(elem_name, {'sticky': 'nswe'})])
        self.style.configure(f'{name}.TFrame', background=fill)

    def button(self, name, fill, hover, pressed, foreground, border=None, *, backdrop=BG,
               content_padding=None, border_radius=6, border_inset=None, image_size=None):
        normal = self.rounded(fill, border or fill, border_radius, backdrop, image_size)
        hot = self.rounded(hover, border or hover, border_radius, backdrop, image_size)
        down = self.rounded(pressed, border or pressed, border_radius, backdrop, image_size)
        disabled = self.rounded('#F0F0F0', self.disabled_border, border_radius, backdrop, image_size)
        focus_color = self.primary_focus if name == 'Primary' else self.focus_border
        focused = self.rounded(fill, focus_color, border_radius, backdrop, image_size)
        if content_padding is not None:
            pad = max(1, self.px(content_padding))
            elem_border = self.px(border_inset if border_inset is not None else 5)
            elem_min = self.px(16)
        else:
            pad = None if self.button_content_padding is None else self.px(self.button_content_padding)
            elem_border = self.px(6 if pad is None else 8)
            elem_min = self.px(17)
        elem = self._create_element(
            f'{name}.button', normal, ('disabled', disabled), ('pressed', down),
            ('active', hot), ('focus', focused),
            border=elem_border,
            width=elem_min, height=elem_min, padding=pad,
        )
        s = self.style
        s.layout(f'{name}.TButton', [(elem, {'sticky': 'nswe', 'children': [
            ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
        s.configure(f'{name}.TButton', foreground=foreground, background=backdrop,
                    lightcolor=backdrop, darkcolor=backdrop, bordercolor=backdrop, relief='flat',
                    padding=(self.px(self.button_padding[0]), self.px(self.button_padding[1])),
                    borderwidth=0, anchor='center', font=self.base_font)
        s.map(f'{name}.TButton', foreground=[('disabled', self.disabled_fg)],
              background=[('disabled', backdrop), ('pressed', backdrop), ('active', backdrop)],
              lightcolor=[('disabled', backdrop), ('pressed', backdrop), ('active', backdrop)],
              darkcolor=[('disabled', backdrop), ('pressed', backdrop), ('active', backdrop)])

    def tab_button(self, name, fill, hover, pressed, focus_border, *, border=None, backdrop=BG):
        base_border = border or fill
        normal = self.rounded(fill, base_border, 6, backdrop, (48, 48))
        hot = self.rounded(hover, border or hover, 6, backdrop, (48, 48))
        down = self.rounded(pressed, border or pressed, 6, backdrop, (48, 48))
        focused = self.rounded(fill, focus_border, 6, backdrop, (48, 48))
        focused_hot = self.rounded(hover, focus_border, 6, backdrop, (48, 48))
        focused_down = self.rounded(pressed, focus_border, 6, backdrop, (48, 48))
        elem = self._create_element(
            f'{name}.tab', normal,
            ('focus', 'pressed', focused_down),
            ('focus', 'active', focused_hot),
            ('pressed', down),
            ('active', hot),
            ('focus', focused),
            border=self.px(6), width=self.px(16), height=self.px(16),
            padding=(self.px(1), self.px(7)),
        )
        s = self.style
        s.layout(f'{name}.TButton', [(elem, {'sticky': 'nswe', 'children': [
            ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
        s.configure(
            f'{name}.TButton', foreground=TEXT, background=backdrop,
            lightcolor=backdrop, darkcolor=backdrop, bordercolor=backdrop,
            relief='flat', padding=0, borderwidth=0, width=0,
            anchor='n', justify='center', font=self.base_font,
        )
        s.map(
            f'{name}.TButton', foreground=[('disabled', self.disabled_fg)],
            background=[('disabled', backdrop), ('pressed', backdrop), ('active', backdrop)],
            lightcolor=[('disabled', backdrop), ('pressed', backdrop), ('active', backdrop)],
            darkcolor=[('disabled', backdrop), ('pressed', backdrop), ('active', backdrop)],
        )

    def icon(self, kind, color, size=16):
        def paint(draw, dimensions, unit):
            w, h = dimensions
            if kind == 'play':
                draw.polygon([(w * .25, h * .15), (w * .8, h * .5), (w * .25, h * .85)], fill=color)
            elif kind == 'pause':
                for x in (.24, .58):
                    draw.rectangle((w * x, h * .2, w * (x + .18), h * .8), fill=color)
            elif kind == 'stop':
                draw.rounded_rectangle((w * .2, h * .2, w * .8, h * .8), radius=unit, fill=color)
            else:
                draw.ellipse((unit, unit, w - unit, h - unit), outline=color, width=max(1, round(unit)))
                face = _load_symbol_font(round(h * .72))
                draw.text((w * .5, h * .49), '?', font=face, fill=color, anchor='mm')

        return self.raster((size, size), paint)

    def _install_fields(self, *, has_entry, entry_inset_y, combo_padding, compact_combo_padding,
                        combo_arrow_size, listbox_select):
        s = self.style
        size = (320, self.field_height)
        normal = self.rounded(SURFACE, BORDER, 4, SURFACE, size)
        focus = self.rounded(SURFACE, self.focus_border, 4, SURFACE, size)
        disabled = self.rounded('#F0F0F0', CARD_BORDER, 4, SURFACE, size)
        if entry_inset_y:
            inset_y = self.px(5) + 1
            box = self._create_element(
                'field', normal, ('disabled', disabled), ('focus', focus),
                border=(self.px(6), inset_y, self.px(6), inset_y),
                width=self.px(13), height=inset_y * 2 + 1,
            )
            entry_pad = (self.px(8), 0)
            c_pad = (self.px(8), 0)
        else:
            pad = self.px(1) if self.button_content_padding is not None else None
            box = self._create_element(
                'combo', normal, ('disabled', disabled), ('focus', focus),
                border=self.px(6), width=self.px(13), height=self.px(13), padding=pad,
            )
            entry_pad = (self.px(8), self.px(5))
            c_pad = (self.px(combo_padding[0]), self.px(combo_padding[1]))

        if has_entry:
            s.layout('TEntry', [(box, {'sticky': 'nswe', 'children': [
                ('Entry.padding', {'sticky': 'nswe', 'children': [('Entry.textarea', {'sticky': 'nswe'})]})]})])
            s.configure('TEntry', padding=entry_pad, borderwidth=0, fieldbackground=SURFACE,
                        foreground=TEXT, insertcolor=TEXT, selectbackground=self.accent,
                        selectforeground=self.action_text)
            s.map('TEntry', foreground=[('disabled', self.disabled_fg)],
                  fieldbackground=[('disabled', '#F0F0F0'), ('readonly', SURFACE)],
                  selectbackground=[('!disabled', self.accent)],
                  selectforeground=[('!disabled', self.action_text)])

        def arrow_paint(draw, dimensions, unit):
            w, h = dimensions
            draw.line([(w * .3, h * .4), (w * .5, h * .6), (w * .7, h * .4)],
                      fill=MUTED, width=max(1, round(unit)))

        arrow_name = f'{self.prefix}.downarrow'
        if arrow_name not in s.element_names():
            s.element_create(arrow_name, 'image', self.raster(combo_arrow_size, arrow_paint), sticky='')
        s.layout('TCombobox', [(box, {'sticky': 'nswe', 'children': [
            (arrow_name, {'side': 'right', 'sticky': 'ns'}),
            ('Combobox.padding', {'sticky': 'nswe', 'children': [('Combobox.textarea', {'sticky': 'nswe'})]})]})])
        s.configure('TCombobox', padding=c_pad, foreground=TEXT, fieldbackground=SURFACE,
                    borderwidth=0, selectbackground=SURFACE, selectforeground=TEXT)
        s.map('TCombobox', fieldbackground=[('disabled', '#F0F0F0'), ('readonly', SURFACE)],
              foreground=[('disabled', '#A0A0A0'), ('readonly', TEXT)],
              selectbackground=[('readonly', SURFACE)], selectforeground=[('readonly', TEXT)])
        if compact_combo_padding is not None:
            s.configure('Compact.TCombobox', padding=(self.px(compact_combo_padding[0]),
                                                      self.px(compact_combo_padding[1])))
        if listbox_select:
            self.root.option_add('*TCombobox*Listbox.background', SURFACE)
            self.root.option_add('*TCombobox*Listbox.selectBackground', self.accent)
            self.root.option_add('*TCombobox*Listbox.selectForeground', self.action_text)

    def _install_checkbox(self, disabled_fill, outline_color, disabled_outline, tick_width, *, width=20):
        def indicator(selected=False, disabled=False):
            def paint(draw, dimensions, unit):
                w = h = dimensions[1]
                fill = disabled_fill if disabled else self.accent if selected else SURFACE
                outline = disabled_outline if disabled else (outline_color if outline_color != BORDER else self.accent) if selected else outline_color
                draw.rounded_rectangle((unit, unit, w - unit, h - unit), radius=3 * unit,
                                       fill=fill, outline=outline, width=max(1, round(unit)))
                if selected:
                    draw.line([(w * .25, h * .5), (w * .43, h * .68), (w * .76, h * .32)],
                              fill='#A0A0A0' if disabled else self.action_text,
                              width=max(1, round(unit * tick_width)))

            return self.raster((width, 18), paint)

        s = self.style
        name = f'{self.prefix}.check'
        if name not in s.element_names():
            s.element_create(name, 'image', indicator(), ('disabled', 'selected', indicator(True, True)),
                             ('disabled', indicator(False, True)), ('selected', indicator(True)), sticky='')
        s.layout('TCheckbutton', [('Checkbutton.padding', {'sticky': 'nswe', 'children': [
            (name, {'side': 'left', 'sticky': ''}),
            ('Checkbutton.focus', {'side': 'left', 'sticky': 'nswe', 'children': [
                ('Checkbutton.label', {'sticky': 'nswe'})]})]})])
        s.configure('TCheckbutton', background=BG, padding=0, indicatormargin=(0, 0, self.px(6), 0))
        s.map('TCheckbutton', background=[('active', BG)], foreground=[('disabled', '#A0A0A0')])

    def _install_radio(self, width, padding):
        def indicator(selected=False, disabled=False):
            def paint(draw, dimensions, unit):
                w = h = dimensions[1]
                color = '#BDBDBD' if disabled else self.accent if selected else '#8A8A8A'
                draw.ellipse((unit, unit, w - unit, h - unit), fill=SURFACE, outline=color,
                             width=max(1, round(unit * (2 if selected else 1))))
                if selected:
                    draw.ellipse((w * .32, h * .32, w * .68, h * .68), fill=color)

            return self.raster((width, 18), paint)

        s = self.style
        name = f'{self.prefix}.radio'
        if name not in s.element_names():
            s.element_create(name, 'image', indicator(), ('disabled', 'selected', indicator(True, True)),
                             ('disabled', indicator(False, True)), ('selected', indicator(True)), sticky='')
        s.layout('TRadiobutton', [('Radiobutton.padding', {'sticky': 'nswe', 'children': [
            (name, {'side': 'left', 'sticky': ''}),
            ('Radiobutton.focus', {'side': 'left', 'sticky': 'nswe', 'children': [
                ('Radiobutton.label', {'sticky': 'nswe'})]})]})])
        pad = (self.px(padding[0]), self.px(padding[1])) if padding else 0
        s.configure('TRadiobutton', background=SURFACE, padding=pad, indicatormargin=(0, 0, self.px(6), 0))
        s.map('TRadiobutton', foreground=[('disabled', '#A0A0A0')], background=[('active', SURFACE)])
