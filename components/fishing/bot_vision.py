from dataclasses import dataclass
import cv2
import numpy as np


@dataclass
class Detection:
    tap: bool = False
    tap_pixels: int = 0
    player_center: tuple[float, float] | None = None
    player_box: tuple[int, int, int, int] | None = None
    fish_center: tuple[float, float] | None = None
    fish_box: tuple[int, int, int, int] | None = None
    track_present: bool = False
    track_box: tuple[int, int, int, int] | None = None
    action_button: tuple[float, float] | None = None
    scene: str = 'unknown'
    confidence: float = 0.0
    catch_result: bool = False

    @property
    def minigame(self):
        return self.track_present and self.player_center is not None and self.fish_center is not None


def components(mask, offset=(0, 0)):
    _, _, stats, centers = cv2.connectedComponentsWithStats(mask)
    return [dict(x=int(s[0]+offset[0]), y=int(s[1]+offset[1]), w=int(s[2]),
                 h=int(s[3]), area=int(s[4]), cx=float(c[0]+offset[0]), cy=float(c[1]+offset[1]))
            for s, c in zip(stats[1:], centers[1:])]


def box(c):
    return c['x'], c['y'], c['w'], c['h']


def close_buttons(cyan, w, h, minimum_circularity=.68):
    contours, _ = cv2.findContours(cyan, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for contour in contours:
        x, y, cw, ch = cv2.boundingRect(contour)
        if not (.55*w < x < .99*w and .015*h < y < .55*h
                and .022*w < cw < .065*w and .035*h < ch < .12*h
                and .8 < cw/ch < 1.25):
            continue
        perimeter = cv2.arcLength(contour, True)
        if 4*np.pi*cv2.contourArea(contour)/max(perimeter**2, 1) < minimum_circularity:
            continue
        patch = cyan[y:y+ch, x:x+cw]
        inner_patch = patch[int(ch*.22):int(ch*.78), int(cw*.22):int(cw*.78)]
        marks = [c for c in components(inner_patch) if c['w'] > .24*cw and c['h'] > .24*ch
                 and abs(c['cx']-inner_patch.shape[1]/2) < .12*cw
                 and abs(c['cy']-inner_patch.shape[0]/2) < .12*ch]
        if not marks:
            continue
        mark = max(marks,key=lambda c:c['area'])
        mx,my,mw,mh = box(mark)
        if not .75 < mw/mh < 1.3 or mark['area']/(mw*mh) >= .90:
            continue
        yy, xx = np.indices((21,21))
        diagonal = (abs(xx-yy)<3) | (abs(xx+yy-20)<3)
        checks = (inner_patch, inner_patch[my:my+mh,mx:mx+mw])
        diagonal_a,diagonal_b = abs(xx-yy)<3,abs(xx+yy-20)<3
        if any(min((inner := cv2.resize(candidate,(21,21)) > 128)[diagonal_a].mean(),inner[diagonal_b].mean()) > .45
               and inner[diagonal].mean() > .60
               and inner[~diagonal].mean() < .58 for candidate in checks):
            found.append((x+cw/2, y+ch/2))
    return found


def bottom_action_button(cyan, white, w, h):
    bx0, by0 = int(.55*w), int(.82*h)
    mask = cyan[by0:int(.985*h), bx0:int(.98*w)]
    buttons = [c for c in components(mask, (bx0, by0))
               if .10*w<c['w']<.32*w and .038*h<c['h']<.135*h
               and 2.4<c['w']/c['h']<6.5
               and c['area']/(c['w']*c['h'])>.45 and c['cx']>.68*w]
    for button in sorted(buttons,key=lambda c:c['cx'],reverse=True):
        x,y,bw,bh = button['x'],button['y'],button['w'],button['h']
        pad,edge = max(3,round(.18*bh)),max(1,round(.06*bh))
        left,right = x+round(.18*bw),x+round(.82*bw)
        top,bottom = y+round(.30*bh),y+round(.70*bh)
        borders = (
            white[max(0,y-pad):y+edge,left:right],
            white[y+bh-edge:min(h,y+bh+pad),left:right],
            white[top:bottom,max(0,x-pad):x+edge],
            white[top:bottom,x+bw-edge:min(w,x+bw+pad)],
        )
        if any(p.size==0 for p in borders):
            continue
        coverage = [(p>0).mean(axis=1 if i<2 else 0).max() for i,p in enumerate(borders)]
        if min(coverage)<.65:
            continue
        inside = white[y+round(.15*bh):y+round(.85*bh),left:right]
        glyphs = [c for c in components(inside) if c['h']>.20*bh
                  and c['area']>.004*bw*bh]
        if len(glyphs)<2 or not (.02<(inside>0).mean()<.55):
            continue
        return x+bw/2,y+bh/2
    return None


def reward_strip(hsv, w, h):
    roi = hsv[int(.23*h):int(.75*h)]
    reference = np.median(np.concatenate((roi[:, :max(1, int(.08*w))],
                                         roi[:, int(.92*w):]), axis=1), axis=1)
    diff = abs(roi.astype(np.float32)-reference[:, None, :])
    hue_diff = np.minimum(diff[:, :, 0], 180-diff[:, :, 0])
    same = (hue_diff < 8) & (diff[:, :, 1] < 35) & (diff[:, :, 2] < 35)
    outer = np.median(np.concatenate((hsv[:max(1,int(.08*h)), :max(1,int(.08*w))],
                                     hsv[int(.92*h):, :max(1,int(.08*w))]),axis=0),axis=(0,1))
    neutral = (reference[:, 1] <= 25) & (reference[:, 2] < 190) & (abs(reference[:,2]-outer[2]) > 30)
    rows = (same.mean(axis=1) > .84) & ((reference[:, 1] > 25) | neutral) & (reference[:, 2] > 55)
    runs = np.split(np.flatnonzero(rows), np.flatnonzero(np.diff(np.flatnonzero(rows)) > 1)+1)
    return any(len(run) > .15*h for run in runs)


def catch_result_card(hsv, cream, w, h):
    paper_mask = cv2.inRange(hsv, np.array((0,0,200)), np.array((180,65,255)))
    paper = (paper_mask[int(.16*h):int(.82*h),int(.56*w):int(.94*w)]>0).mean()
    if paper < .48:
        return False
    x0,x1,y0,y1 = int(.51*w),int(.73*w),int(.015*h),int(.16*h)
    header = hsv[y0:y1,x0:x1]
    yellow = cv2.inRange(header,np.array((18,45,160)),np.array((42,255,255)))
    blue = cv2.inRange(header,np.array((105,100,140)),np.array((132,255,255)))
    letters = [c for c in components(yellow) if .008*w<c['w']<.075*w
               and .016*h<c['h']<.15*h and c['area']>.00015*w*h]
    if len(letters)<3 or cv2.countNonZero(blue)<.0008*w*h:
        return False
    aligned = [c for c in letters if abs(c['cy']-np.median([m['cy'] for m in letters]))<.025*h]
    if len(aligned)<3:
        return False
    left = min(c['x'] for c in aligned)
    right = max(c['x']+c['w'] for c in aligned)
    return .085*w<right-left<.21*w


def bite_prompt(hsv, w, h):
    x0,x1,y0,y1 = int(.40*w),int(.60*w),int(.55*h),int(.88*h)
    pink = cv2.inRange(hsv[y0:y1,x0:x1],np.array((140,100,150)),np.array((170,255,255)))
    badges = [c for c in components(pink,(x0,y0))
              if .025*w<c['w']<.085*w and .045*h<c['h']<.16*h
              and .75<c['w']/c['h']<1.3 and c['area']/(c['w']*c['h'])>.55]
    for c in badges:
        bx,by,bw,bh = c['x'],c['y'],c['w'],c['h']
        inner = hsv[by+int(.12*bh):by+int(.88*bh),bx+int(.25*bw):bx+int(.75*bw)]
        white = cv2.inRange(inner,np.array((0,0,210)),np.array((180,65,255)))
        marks = components(white)
        stems = [m for m in marks if .20*bh<m['h']<.60*bh and .07*bw<m['w']<.30*bw]
        dots = [m for m in marks if .08*bh<m['h']<.30*bh and .08*bw<m['w']<.30*bw]
        if not any(dot['cy']>stem['cy'] and abs(dot['cx']-stem['cx'])<.10*bw
                   for stem in stems for dot in dots):
            continue
        tx0,tx1 = max(0,round(c['cx']-.13*w)),min(w,round(c['cx']+.13*w))
        ty0,ty1 = max(0,round(by-2.8*bh)),max(0,round(by-.25*bh))
        text = hsv[ty0:ty1,tx0:tx1]
        yellow = cv2.inRange(text,np.array((20,35,195)),np.array((38,255,255)))
        blue = cv2.inRange(text,np.array((108,130,160)),np.array((127,255,255)))
        outlines,_ = cv2.findContours(blue,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        enclosed = np.zeros_like(blue)
        cv2.drawContours(enclosed,outlines,-1,255,cv2.FILLED)
        light = cv2.inRange(text,np.array((0,0,210)),np.array((180,65,255)))
        letter_mask = cv2.bitwise_and(cv2.bitwise_or(yellow,light),enclosed)
        if cv2.countNonZero(blue)<=.12*bw*bh:
            continue
        for mask in (yellow,letter_mask):
            letters = [m for m in components(mask) if .06*bw<m['w']<1.2*bw
                       and .20*bh<m['h']<1.15*bh and m['area']>.015*bw*bh]
            for line in letters:
                aligned = [m for m in letters if abs(m['cy']-line['cy'])<.025*h]
                if len(aligned)<3:
                    continue
                left = min(m['x'] for m in aligned)
                right = max(m['x']+m['w'] for m in aligned)
                if not (1.4*bw<right-left<3.2*bw and abs((left+right)/2+tx0-c['cx'])<.50*bw):
                    continue
                return True,cv2.countNonZero(pink)
    return False,cv2.countNonZero(pink)


def _analyze(frame, language='auto'):
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    d = Detection()
    x0, x1, y0, y1 = int(.60*w), int(.79*w), int(.02*h), int(.94*h)
    roi = hsv[y0:y1, x0:x1]
    gold = cv2.inRange(roi, np.array((10,70,60)), np.array((24,255,255)))
    gold = cv2.morphologyEx(gold, cv2.MORPH_CLOSE, np.ones((3,3), np.uint8))
    tracks = [c for c in components(gold,(x0,y0)) if c['h']>.55*h
              and .035*w<c['w']<.14*w and c['area']>.005*w*h]
    if tracks:
        track = max(tracks, key=lambda c:c['h'])
        d.track_present, d.track_box, d.scene = True, box(track), 'reel'
        tx, ty, tw, th = d.track_box
        lx, rx = round(tx+.14*tw), round(tx+.55*tw)
        lane = hsv[ty:ty+th, lx:rx]
        yellow = cv2.inRange(lane, np.array((20,20,175)), np.array((37,255,255)))
        rows = np.flatnonzero((yellow>0).mean(axis=1)>.18)
        if rows.size:
            groups = np.split(rows,np.flatnonzero(np.diff(rows)>.075*h)+1)
            valid = [g for g in groups if .022*h<g[-1]-g[0]+1<.31*h and len(g)>.008*h]
            if valid:
                group = max(valid,key=len)
                top, bottom = int(group[0]),int(group[-1])+1
                d.player_box = (lx,ty+top,rx-lx,bottom-top)
                d.player_center = ((lx+rx)/2,ty+(top+bottom)/2)
        fx0, fx1 = max(0,tx), min(w, round(tx+.68*tw))
        fishmask = cv2.inRange(hsv[ty:ty+th,fx0:fx1],np.array((84,150,165)),np.array((103,255,255)))
        fishmask = cv2.morphologyEx(fishmask,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        fishes = [c for c in components(fishmask,(fx0,ty))
                  if .018*w<c['w']<.075*w and .018*h<c['h']<.09*h
                  and .75<c['w']/c['h']<2.4 and c['area']>.00013*w*h]
        if not fishes:
            pale = cv2.inRange(hsv[ty:ty+th,fx0:fx1],
                               np.array((84,65,165)),np.array((103,255,255)))
            pale = cv2.morphologyEx(pale,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
            broad_rows = (pale>0).sum(axis=1) > .40*tw
            pale[~broad_rows] = 0
            fishes = [c for c in components(pale,(fx0,ty))
                      if .38*tw<c['w']<.075*w and .018*h<c['h']<.09*h
                      and .75<c['w']/c['h']<2.4 and c['area']>.00013*w*h]
        if fishes:
            fish = max(fishes,key=lambda c:c['area'])
            d.fish_box = box(fish)
            d.fish_center = (fish['x']+fish['w']/2,fish['y']+fish['h']/2)
        d.confidence = 1.0 if d.minigame else .4
        return d

    ui_masks = [cv2.inRange(hsv,np.array((lo,70,140)),np.array((hi,255,255)))
                for lo,hi in ((84,135),(0,20),(21,44),(45,83),(136,179))]
    reward_visible = reward_strip(hsv,w,h)
    get_visible = False
    if reward_visible:
        for brightness in (238,220,205):
            get_mask = cv2.inRange(hsv[int(.04*h):int(.22*h),int(.40*w):int(.61*w)],
                                  np.array((0,0,brightness)),np.array((180,55,255)))
            letters = [c for c in components(get_mask) if .015*w<c['w']<.05*w
                       and .04*h<c['h']<.10*h and c['area']>.0003*w*h]
            if len(letters)>=3 and max(c['cy'] for c in letters)-min(c['cy'] for c in letters)<.025*h:
                get_visible = True
                break
    close_masks = []
    cx,cy = int(.55*w),int(.015*h)
    for lo,hi in ((79,140),(0,25),(16,49),(40,88),(131,179)):
        mask = np.zeros((h,w),np.uint8)
        mask[cy:int(.55*h),cx:int(.99*w)] = cv2.inRange(
            hsv[cy:int(.55*h),cx:int(.99*w)],np.array((lo,25,55)),np.array((hi,255,255)))
        close_masks.append(mask)
    neutral_close = np.zeros((h,w),np.uint8)
    neutral_close[cy:int(.55*h),cx:int(.99*w)] = cv2.inRange(
        hsv[cy:int(.55*h),cx:int(.99*w)],np.array((0,0,35)),np.array((179,24,190)))
    closes = [point for mask in close_masks for point in close_buttons(mask,w,h)]
    closes.extend(close_buttons(neutral_close,w,h,minimum_circularity=.50))
    cream = cv2.inRange(hsv,np.array((0,0,215)),np.array((180,65,255)))
    if closes:
        point = max(closes,key=lambda p:p[0])
        paper_left = (cream[int(.16*h):int(.84*h),int(.06*w):int(.46*w)]>0).mean()
        paper_right = (cream[int(.16*h):int(.84*h),int(.56*w):int(.94*w)]>0).mean()
        paper_right_header = (cream[int(.18*h):int(.24*h),int(.56*w):int(.94*w)]>0).mean()
        if (point[0]>.91*w and paper_left>.55 and paper_right>.55
                and paper_right_header>.65):
            d.scene, d.action_button, d.confidence = 'encyclopedia',point,.95
            return d
        if .62*w<point[0]<.87*w and .08*h<point[1]<.5*h:
            paper_mid = (cream[int(.30*h):int(.76*h),int(.28*w):int(.69*w)]>0).mean()
            paper_header = (cream[int(.16*h):int(.26*h),int(.28*w):int(.69*w)]>0).mean()
            if paper_mid>.65 or paper_header>.75:
                d.scene,d.action_button,d.confidence = 'item_detail',point,.95
                return d

    button_white = cv2.inRange(hsv,np.array((0,0,200)),np.array((180,65,255)))
    themed_button = np.zeros((h,w),np.uint8)
    bx,by = int(.55*w),int(.82*h)
    themed_button[by:int(.985*h),bx:int(.98*w)] = cv2.inRange(
        hsv[by:int(.985*h),bx:int(.98*w)],np.array((0,25,55)),np.array((179,255,255)))
    pale_edge = cv2.inRange(hsv,np.array((0,0,140)),np.array((179,65,255)))
    themed_button[pale_edge>0] = 0
    button = next((point for mask in ui_masks
                   if (point := bottom_action_button(mask,button_white,w,h))),None)
    if button is None:
        button = bottom_action_button(themed_button,button_white,w,h)
    if button is None:
        neutral_button = np.zeros((h,w),np.uint8)
        neutral_button[by:int(.985*h),bx:int(.98*w)] = cv2.inRange(
            hsv[by:int(.985*h),bx:int(.98*w)],np.array((0,0,35)),np.array((179,24,190)))
        button = bottom_action_button(neutral_button,button_white,w,h)
    d.catch_result = catch_result_card(hsv,cream,w,h)
    if d.catch_result:
        d.scene = 'result_continue'
        d.action_button = button or (.83*w,.915*h)
        d.confidence = .95 if button else .75
        return d
    if reward_visible and get_visible:
        if button:
            d.scene, d.action_button = 'reward_continue', button
        else:
            d.scene, d.action_button = 'reward', (.50*w,.87*h)
        d.confidence = .95
        return d

    if button and not reward_visible:
        d.action_button = button
        d.scene = 'action'
        d.confidence = .9
        return d

    d.tap,d.tap_pixels = bite_prompt(hsv,w,h)
    if not d.tap:
        from asset_vision import tap_art_prompt
        d.tap,_ = tap_art_prompt(hsv,w,h)
    if d.tap:
        d.tap, d.scene, d.confidence = True,'tap',.95
    elif reward_visible:
        d.scene = 'overlay_animation'
    return d


def analyze(frame, language='auto'):
    from app_locale import GAME_LANGUAGES
    h,w = frame.shape[:2]
    scale = min(1., 900/w)
    small = cv2.resize(frame,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA) if scale<1 else frame
    if language not in ('auto', *GAME_LANGUAGES.values()):
        raise ValueError(f'Unsupported game language: {language}')
    d = _analyze(small,language)
    if scale<1:
        for name in ('player_center','fish_center','action_button'):
            value = getattr(d,name)
            if value:
                setattr(d,name,tuple(v/scale for v in value))
        for name in ('player_box','fish_box','track_box'):
            value = getattr(d,name)
            if value:
                setattr(d,name,tuple(round(v/scale) for v in value))
        d.tap_pixels = round(d.tap_pixels/scale**2)
    return d
