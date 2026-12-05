"""Small CUDA Driver API owner; NVIDIA supplies nvcuda.dll. No Torch/CuPy."""
import ctypes as C
from holodori.cuda import Buffer, CudaDriver
import numpy as np

RGB_TO_CHW=r'''
.version 6.0
.target sm_50
.address_size 64
.visible .entry rgb_to_chw(.param .u64 source, .param .u64 output, .param .u32 pixels)
{
 .reg .pred %p;
 .reg .b32 %r<10>;
 .reg .b64 %d<10>;
 .reg .f32 %f<3>;
 ld.param.u64 %d0, [source];
 ld.param.u64 %d1, [output];
 ld.param.u32 %r0, [pixels];
 mov.u32 %r1, %ctaid.x;
 mov.u32 %r2, %ntid.x;
 mov.u32 %r3, %tid.x;
 mad.lo.u32 %r4, %r1, %r2, %r3;
 setp.ge.u32 %p, %r4, %r0;
 @%p bra DONE;
 mul.wide.u32 %d2, %r4, 3;
 add.u64 %d3, %d0, %d2;
 ld.global.u8 %r5, [%d3];
 ld.global.u8 %r6, [%d3+1];
 ld.global.u8 %r7, [%d3+2];
 cvt.rn.f32.u32 %f0, %r5;
 cvt.rn.f32.u32 %f1, %r6;
 cvt.rn.f32.u32 %f2, %r7;
 mul.rn.f32 %f0, %f0, 0f3B808081;
 mul.rn.f32 %f1, %f1, 0f3B808081;
 mul.rn.f32 %f2, %f2, 0f3B808081;
 mul.wide.u32 %d4, %r4, 4;
 mul.wide.u32 %d5, %r0, 4;
 add.u64 %d6, %d1, %d4;
 st.global.f32 [%d6], %f0;
 add.u64 %d7, %d6, %d5;
 st.global.f32 [%d7], %f1;
 add.u64 %d8, %d7, %d5;
 st.global.f32 [%d8], %f2;
 DONE:
 ret;
}
'''

class PackedPreprocessor:
    def __init__(self,driver):
        self.driver=driver;self.module=C.c_void_p();self.function=C.c_void_p()
        text=C.create_string_buffer(RGB_TO_CHW.encode())
        try:
            driver.call('cuModuleLoadData',C.byref(self.module),C.cast(text,C.c_void_p))
            driver.call('cuModuleGetFunction',C.byref(self.function),self.module,b'rgb_to_chw')
        except BaseException:self.close();raise
    def launch(self,rgb,output,pixels,stream):
        src=C.c_uint64(rgb);dst=C.c_uint64(output);count=C.c_uint(pixels)
        args=(C.c_void_p*3)(C.cast(C.byref(src),C.c_void_p),C.cast(C.byref(dst),C.c_void_p),C.cast(C.byref(count),C.c_void_p))
        self.driver.call('cuLaunchKernel',self.function,(pixels+255)//256,1,1,256,1,1,0,stream,args,None)
    def close(self):
        if self.module.value:self.driver.call('cuModuleUnload',self.module);self.module=C.c_void_p()
