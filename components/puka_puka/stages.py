"""Recognize solo game screens from controls, artwork geometry, and color."""

from functools import cache

import cv2
import numpy as np

from vision import bgr, is_ready


CLICK = {
    "hub": (1412, 830),
    "stage_start": (812, 737),
    "challenge_continue": (625, 490),
    "team_auto": (1345, 56),
    "team_start": (1405, 824),
    "tutorial": (1324, 132),
    "result": (1368, 828),
    "result_details": (1368, 828),
    "win_details": (1368, 828),
    "result_ok": (1368, 828),
    "event_next": (1368, 828),
    "reward": (812, 807),
    "refill": (1362, 838),
}
CHALLENGE_ENTRIES = {"challenge_continue", "challenge_low_energy"}
MENU_STATES = {"level_menu", "stage_start", "hub"} | CHALLENGE_ENTRIES
RESULT_STATES = {"result", "result_details", "win_details", "result_ok"}
REFILL_STATES = {"refill", "refill_panel"}


def blue_button(area, fraction=.42):
    b, g, r = bgr(area)
    return ((b > 179) & (g > 122) & (r < 113) & (g - r > 68)).mean() > fraction


def white(area, fraction=.85):
    return (area.min(axis=2) > 211).mean() > fraction


def hammer(frame):
    return white(frame[29:72, 46:106], .58)


def tutorial(frame):
    return (white(frame[120:190, 359:716]) and white(frame[675:710, 1072:1246])
            and white(frame[107:152, 1290:1358], .37)
            and blue_button(frame[115:148, 1305:1342], .27))


@cache
def reward_ring():
    y, x = np.ogrid[-35:36, -35:36]
    radius_squared = x*x + y*y
    return (radius_squared > 24*24) & (radius_squared < 31*31), radius_squared < 15*15


def cleared_card(frame, x):
    # The completion badge can appear while the reward checkmarks are still animating.
    b, g, r = bgr(frame[129:177, x-94:x+94])
    gold = (b < 123) & (g > 156) & (r > 166) & (g-b > 53) & (r-b > 64)
    outline = (b > 140) & (b-r > 77) & (b-g > 53) & (g < 150)
    if gold.mean() > .06 and outline.mean() > .12:
        return True
    rim, middle = reward_ring()
    checks = 0
    for offset in (-126, 0, 126):
        center = x + offset
        light = frame[513:584, center-35:center+36].min(axis=2) > 225
        if light[rim].mean() > .46 and light[middle].mean() > .29:
            checks += 1
    return checks >= 2


def active_card(frame, x):
    # The bright card remains visible beside its reward icons, even with a different label.
    b, g, r = bgr(frame[247:334, x-160:x-112])
    face = ((r > 194) & (g > 226) & (b > 232)).mean() > .70
    return face and blue_button(frame[721:755, x-105:x+104])


def level_menu(frame):
    if not (hammer(frame) and white(frame[47:95, 1517:1597], .43)):
        return False
    cards = 0
    for x in (298, 812, 1326):
        b, g, r = bgr(frame[247:334, x-160:x-112])
        face = (b > 177) & (g > 146) & (r > 129) & (r < 240) & (b-g < 48) & (g-r < 48)
        cards += face.mean() > .72
    return cards >= 2


def team_screen(frame):
    if not (white(frame[38:69, 1220:1254], .66) and white(frame[38:69, 1456:1472], .66)
            and all(white(frame[y:y+23, 1270:1480], .76) for y in (260, 402, 550))):
        return None
    b, g, r = bgr(frame[807:837, 1320:1490])
    enabled = ((b > 190) & (g > 168) & (r < 115) & (g - r > 74)).mean() > .40
    return 'team_start' if enabled else 'team_auto'


def reward_popup(frame):
    b, g, r = bgr(frame[328:380, 100:1510])
    cyan = (b > 181) & (g > 172) & (r < 156) & (g-r > 60)
    return cyan.mean() > .94


def refill_screen(frame):
    if not white(frame[143:193, 931:1045]):
        return None
    b, g, r = bgr(frame[700:757, 930:1085])
    summary = ((b > 208) & (g > 111) & (g < 173) & (r < 99)).mean() > .90
    b, g, r = bgr(frame[304:389, 1337:1400])
    flame = ((g > 138) & (g-r > 25) & (g-b > 8)).mean() > .32
    if not (summary and flame and blue_button(frame[304:379, 1028:1119], .17)):
        return None
    # At the default quantity the slider knob is at the left end of the track.
    one_item = white(frame[575:598, 1100:1124], .80)
    ready = white(frame[816:856, 992:1170], .68) and blue_button(frame[816:856, 1258:1475], .70)
    return "refill" if one_item and ready else "refill_panel"


def challenge_continue(frame):
    b, g, r = bgr(frame[370:490, 490:568])
    pink = (r > 217) & (r - b >= 60) & (r - g >= 100) & (g < 153)
    if pink.mean() < .83 or not white(frame[400:482, 583:668], .53):
        return None
    if not (white(frame[489:520, 874:1125], .82)
            and blue_button(frame[370:560, 830:887], .12)
            and blue_button(frame[391:492, 940:1051], .20)):
        return None
    # Only check the color of the cost on the card. Its label varies by language.
    cost = frame[269:301, 632:683]
    b, g, r = bgr(cost)
    red = (r > 187) & (g < 112) & (b < 105) & (r - b > 110) & (r - g > 105)
    if red.mean() > .14:
        return "challenge_low_energy"
    if white(cost, .14):
        return "challenge_continue"
    return None


def event_next(frame):
    if not (hammer(frame) and white(frame[41:100, 1515:1595], .43)
            and blue_button(frame[805:854, 1280:1525], .60)):
        return False
    # Next has a filled arrow; the lobby's check mark is a thinner component.
    # The search area leaves room for the arrow to shift with the label length.
    glyphs = (frame[810:848, 1250:1385].min(axis=2) > 215).astype(np.uint8)
    _, _, components, _ = cv2.connectedComponentsWithStats(glyphs)
    return any(18 <= w <= 31 and 14 <= h <= 26 and .42 <= area/(w*h) <= .72
               for _, _, w, h, area in components[1:])


def result_confirmation(frame):
    # Both the short reward card and the taller score card have these white margins.
    if not (white(frame[395:425, 1060:1495], .90) and white(frame[440:550, 1430:1495], .90)):
        return False
    glyphs = (frame[808:852, 1230:1470].min(axis=2) > 220).astype(np.uint8)
    _, labels, components, _ = cv2.connectedComponentsWithStats(glyphs)
    for label, (x, y, w, h, area) in enumerate(components[1:], 1):
        if not (18 <= w <= 31 and 13 <= h <= 25 and .18 <= area/(w*h) <= .44):
            continue
        shape = cv2.resize((labels[y:y+h, x:x+w] == label).astype(np.float32),
                           (4, 3), interpolation=cv2.INTER_AREA)
        if (shape[0, 0] < .15 and shape[0, 3] > .35
                and shape[1, 0] > .24 and shape[1, 2] > .32
                and shape[2, 1] > .40 and shape[2, 3] < .15):
            return True
    return False


def result_button_outline(frame):
    for top, bottom in ((779, 807), (850, 883)):
        light = frame[top:bottom, 1265:1480].min(axis=2) > 211
        if np.count_nonzero(light.mean(axis=1) > .65) < 2:
            return False
    return True


def result_screen(frame):
    if not hammer(frame) or not blue_button(frame[805:854, 1280:1525], .60):
        return None
    if result_confirmation(frame):
        return "result_ok"
    if not white(frame[297:639, 793:1502], .83):
        return 'result' if result_button_outline(frame) else None
    b, g, r = bgr(frame[520:592, 834:1168])
    colorful = (np.maximum(np.maximum(b, g), r)-np.minimum(np.minimum(b, g), r) > 65)
    return 'win_details' if colorful.mean() > .18 else 'result_details'


def hub(frame):
    # The globe and stamina icon distinguish this control from the result button.
    b, g, r = bgr(frame[748:779, 1347:1401])
    stamina_icon = ((g > 140) & (g-r > 22) & (g-b > 12)).sum() > 100
    return (white(frame[798:829, 72:130], .19)
            and blue_button(frame[789:838, 73:126], .19)
            and stamina_icon
            and blue_button(frame[805:854, 1280:1525], .60))


def classify_screen(frame):
    refill = refill_screen(frame)
    if refill:
        return refill
    challenge = challenge_continue(frame)
    if challenge:
        return challenge
    if is_ready(frame):
        return "board"
    if tutorial(frame):
        return "tutorial"
    if reward_popup(frame):
        return "reward"
    if level_menu(frame):
        x, _ = CLICK["stage_start"]
        if active_card(frame, x) and not cleared_card(frame, x):
            return "stage_start"
        return "level_menu"
    if hub(frame):
        return "hub"
    team = team_screen(frame)
    if team:
        return team
    return "event_next" if event_next(frame) else result_screen(frame)
