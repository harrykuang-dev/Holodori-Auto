"""Physical Windows shortcuts, adapted from Jump Rope Auto (MIT)."""
# Notice: components/high_low/licenses/jump-rope-MIT.txt

import re


CANONICAL_NAMED_KEYS = {
    0x1B: 'Esc', 0x13: 'Pause', 0x20: 'Space', 0x09: 'Tab',
    0x0D: 'Enter', 0x08: 'Backspace', 0x2E: 'Delete', 0x2D: 'Insert',
    0x24: 'Home', 0x23: 'End', 0x21: 'PageUp', 0x22: 'PageDown',
    0x25: 'Left', 0x26: 'Up', 0x27: 'Right', 0x28: 'Down',
    0x14: 'CapsLock', 0x90: 'NumLock', 0x91: 'ScrollLock', 0x2C: 'PrintScreen',
    0xBA: 'Semicolon', 0xBB: 'Equals', 0xBC: 'Comma', 0xBD: 'Minus',
    0xBE: 'Period', 0xBF: 'Slash', 0xC0: 'Backtick', 0xDB: 'LeftBracket',
    0xDC: 'Backslash', 0xDD: 'RightBracket', 0xDE: 'Quote',
}
NAMED_KEYS = {name.upper(): vk for vk, name in CANONICAL_NAMED_KEYS.items()}
NAMED_KEYS['ESCAPE'] = 0x1B


def canonical_hotkey(value):
    """Format any valid shortcut in standard CamelCase with canonical modifier order."""
    modifiers, keycode = parse_stop_hotkey(value)
    if 0x70 <= keycode <= 0x87:
        key = f'F{keycode - 0x70 + 1}'
    elif 0x60 <= keycode <= 0x69:
        key = f'Num{keycode - 0x60}'
    elif 0x30 <= keycode <= 0x39 or 0x41 <= keycode <= 0x5A:
        key = chr(keycode)
    elif keycode in CANONICAL_NAMED_KEYS:
        key = CANONICAL_NAMED_KEYS[keycode]
    else:
        raise ValueError('Use a supported keyboard key or a Ctrl/Alt/Shift combination')
    prefixes = [name for code, name in ((0x11, 'Ctrl'), (0x12, 'Alt'), (0x10, 'Shift')) if code in modifiers]
    return '+'.join([*prefixes, key])


def parse_stop_hotkey(value):
    if not isinstance(value, str):
        raise ValueError('A shortcut must be a string')
    parts = value.upper().replace(' ', '').split('+')
    if not parts or any(not p for p in parts):
        raise ValueError('Invalid stop shortcut')
    modifiers = parts[:-1]
    if any(p not in ('CTRL','ALT','SHIFT') for p in modifiers) or len(set(modifiers)) != len(modifiers):
        raise ValueError('Use Ctrl, Alt, Shift plus one key')
    key = parts[-1]
    if re.fullmatch(r'F(?:[1-9]|1[0-9]|2[0-4])',key):
        vk = 0x70+int(key[1:])-1
    elif key in NAMED_KEYS:
        vk = NAMED_KEYS[key]
    elif re.fullmatch('NUM[0-9]',key):
        vk = 0x60+int(key[-1])
    elif len(key)==1 and key.isascii() and key.isalnum():
        vk = ord(key)
    else:
        raise ValueError('Use a supported keyboard key or a Ctrl/Alt/Shift combination')
    mods = tuple({'CTRL':0x11,'ALT':0x12,'SHIFT':0x10}[m] for m in modifiers)
    return mods,vk


def captured_hotkey(keysym,state=0,keycode=0):
    """Convert a Tk/Windows KeyPress to a physical key, not typed characters."""
    if keysym in ('Shift_L','Shift_R','Control_L','Control_R','Alt_L','Alt_R',
                  'Meta_L','Meta_R','Super_L','Super_R','Win_L','Win_R') or state&0x40:
        return None
    if 0x30<=keycode<=0x39 or 0x41<=keycode<=0x5A:
        key = chr(keycode)  # Shift+1 remains Shift+1, not the character '!'.
    elif 0x60<=keycode<=0x69:
        key = f'Num{keycode-0x60}'
    elif keycode in CANONICAL_NAMED_KEYS:
        key = CANONICAL_NAMED_KEYS[keycode]
    else:
        aliases = {'Escape':'Esc','space':'Space','Return':'Enter','KP_Enter':'Enter',
                   'Prior':'PageUp','Next':'PageDown','ISO_Left_Tab':'Tab',
                   'Caps_Lock':'CapsLock','Num_Lock':'NumLock','Scroll_Lock':'ScrollLock',
                   'Print':'PrintScreen'}
        key = aliases.get(keysym,keysym)
    modifiers = []
    if state&0x04: modifiers.append('Ctrl')
    # Windows Tk uses 0x8 for Num Lock, not Alt (the X11 Mod1 bit).
    if state&0x20000: modifiers.append('Alt')
    if state&0x01: modifiers.append('Shift')
    value = '+'.join([*modifiers,key])
    try: return canonical_hotkey(value)
    except ValueError: return None


def hotkeys_conflict(first, second):
    first_modifiers, first_key = parse_stop_hotkey(first)
    second_modifiers, second_key = parse_stop_hotkey(second)
    first_set, second_set = set(first_modifiers), set(second_modifiers)
    # Worker stop polling accepts extra held modifiers, so a bare key overlaps
    # with any modified combination of the same key during gameplay.
    return first_key == second_key and (first_set <= second_set or second_set <= first_set)


def shortcut_pressed(shortcut, get_state):
    modifiers, vk = shortcut
    return bool(get_state(vk) & 0x8000) and all(get_state(m) & 0x8000 for m in modifiers)


def stop_hotkey_pressed(value, get_state):
    return shortcut_pressed(parse_stop_hotkey(value), get_state)


class StartHotkey:
    """Consume held keys even when disabled; only a fresh press can start."""
    def __init__(self):
        self.binding = None
        self.armed = False

    def disarm(self):
        self.armed = False

    def poll(self, value, get_state, enabled=True):
        mods, key = parse_stop_hotkey(value)
        binding = (frozenset(mods), key)
        if binding != self.binding:
            self.binding = binding
            self.armed = False
        if not get_state(key) & 0x8000:
            self.armed = True
            return False
        exact = all(bool(get_state(m) & 0x8000) == (m in mods)
                    for m in (0x11, 0x12, 0x10))
        exact = exact and not any(get_state(m) & 0x8000 for m in (0x5B, 0x5C))
        fire = self.armed and enabled and exact
        self.armed = False
        return fire
