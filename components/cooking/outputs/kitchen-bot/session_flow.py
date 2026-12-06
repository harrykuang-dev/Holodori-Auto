"""Only recognize the kitchen's bottom-right Next/OK/Play control."""
import cv2,numpy as np
import diagnostic_store as diagnostics

def has_next_button(canonical):
    roi=canonical[760:810,1190:1460]
    hsv=cv2.cvtColor(roi,cv2.COLOR_BGR2HSV)
    mask=(hsv[:,:,0]>=80)&(hsv[:,:,0]<=110)&(hsv[:,:,1]>100)&(hsv[:,:,2]>170)
    return int(mask.sum())>2000

def advance_to_order(desktop,model,directory,deadline_seconds=45):
    import time,json
    directory.mkdir(parents=True,exist_ok=True)
    deadline=time.monotonic()+deadline_seconds;last_click=0;number=0
    after=None
    with diagnostics.open_log(directory/'transitions.jsonl') as log:
        while time.monotonic()<deadline:
            if desktop.should_stop() or not desktop.focused():return False
            packet=desktop.capture_packet(after=after)
            if packet is None:
                time.sleep(.1)
                continue
            frame=packet.image
            canonical,top,scale=model.normalize(frame);state=model.screen_state.classify(canonical)
            if state['phase']=='order':return True
            if state['phase'] in ['unknown','playing','results'] and has_next_button(canonical) and time.monotonic()-last_click>1.2:
                number+=1;file=directory/f'transition-{number:02}.jpg'
                if not diagnostics.save_frame(file,frame):cv2.imwrite(str(file),frame)
                if not desktop.click(round(1300*scale),round(785*scale+top),capture_rect=packet.rect):return False
                after=desktop.last_click_profile['mouse_down_dispatch_started']
                log.write(json.dumps({'image':str(file.resolve()),'state':state,'point':[1300,785],'at':round(time.time()*1000)})+'\n');log.flush();last_click=time.monotonic()
            time.sleep(.1)
    return False
