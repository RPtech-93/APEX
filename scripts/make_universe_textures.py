# Builds the Apex Universe globe textures from the dashboard background video.
# usage: python3 make_universe_textures.py <dir containing bg.mp4> <frontend/public>
# (bg.mp4 = VIDEO_SRC in frontend/app/dashboard/layout.js). Writes apex-globe.jpg + apex-clouds.png.
import cv2, numpy as np, sys
S=sys.argv[1]; OUT=sys.argv[2]
rng=np.random.default_rng(7)
c=cv2.VideoCapture(f'{S}/bg.mp4'); srcs=[]
for f in [0,80,160,240]:
    c.set(1,f); ok,img=c.read()
    reg=img[330:1120, 560:1756].astype(np.float32)
    reg=cv2.GaussianBlur(reg,(0,0),0.8)
    blur=cv2.GaussianBlur(reg,(0,0),70)
    flat=reg/(blur+1)*np.array([96,130,74],np.float32)   # normalise lighting to a mid green
    srcs.append(np.clip(flat,0,255))
W,H=2048,1024; P=448; OV=160; step=P-OV
acc=np.zeros((H,W+P,3),np.float32); wsum=np.zeros((H,W+P,1),np.float32)
ramp=np.minimum(1,np.minimum(np.arange(P),np.arange(P)[::-1])/OV)
mask=(ramp[:,None]*ramp[None,:])[...,None]
for y in range(-OV, H, step):
    for x in range(0, W+1, step):
        s=srcs[rng.integers(len(srcs))]
        sy=rng.integers(0,s.shape[0]-P); sx=rng.integers(0,s.shape[1]-P)
        p=s[sy:sy+P, sx:sx+P]
        if rng.random()<0.5: p=p[:, ::-1]
        if rng.random()<0.3: p=p[::-1]
        y0,y1=max(0,y),min(H,y+P)
        acc[y0:y1, x:x+P]+=p[y0-y:y1-y]*mask[y0-y:y1-y]; wsum[y0:y1, x:x+P]+=mask[y0-y:y1-y]
img=acc/np.maximum(wsum,1e-3)
# wrap the overflow back onto the left edge so the seam is blended
over=img[:, W:W+P]; wo=wsum[:, W:W+P]; base=img[:, :P]; wb=wsum[:, :P]
img[:, :P]=(base*wb+over*wo)/np.maximum(wb+wo,1e-3)
img=img[:, :W]
# soften toward the poles (less pinching visible)
lat=np.abs(np.linspace(-1,1,H))[:,None,None]
# poles: fade into smooth row-averaged cloud cover so the sphere's UV pinch has no detail to streak
rowmean=np.repeat(cv2.GaussianBlur(img,(0,0),40).mean(axis=1,keepdims=True),W,axis=1)
polar=cv2.GaussianBlur(img,(0,0),30)*0.35+rowmean*0.65
k=np.clip((lat-0.55)/0.3,0,1)**1.5
img=img*(1-k)+polar*k
img=np.clip(img*1.08,0,255).astype(np.uint8)
cv2.imwrite(f'{OUT}/apex-globe.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 84])
# cloud layer: bright wisps of the same surface -> alpha png (white with alpha)
g=cv2.cvtColor(img,cv2.COLOR_BGR2GRAY).astype(np.float32)
hp=g-cv2.GaussianBlur(g,(0,0),25)
a=np.clip((hp-4)*9,0,255)
a=cv2.GaussianBlur(a,(0,0),1.5)
a=np.roll(a, W//3, axis=1)  # offset so clouds don't sit exactly on the same detail
cl=np.dstack([np.full_like(a,235),np.full_like(a,250),np.full_like(a,238),a]).astype(np.uint8)
cv2.imwrite(f'{OUT}/apex-clouds.png', cv2.resize(cl,(1024,512)))
