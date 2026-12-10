# Dark layered-ridge wallpaper for the demo WS 1 plate. Run from demo/plates:
#   python3 scenes/wallpaper.py  -> wallpaper.jpg (4K) + wallpaper.png (1080p, matugen input)
import numpy as np
from PIL import Image, ImageFilter
W,H=3840,2160
rng=np.random.default_rng(7)
y=np.linspace(0,1,H)[:,None]; x=np.linspace(0,1,W)[None,:]
# sky: deep indigo top -> teal glow near horizon
top=np.array([10,14,30]); mid=np.array([22,44,70]); hor=np.array([64,120,138])
t=np.clip(y/0.62,0,1)
sky=(top*(1-t)**1.6+mid*(1-(1-t)**1.6))[...,None].squeeze()
sky=np.broadcast_to(top,(H,W,3)).astype(float)*(1-t[...,None])**1.4+np.broadcast_to(mid,(H,W,3))*(1-(1-t[...,None])**1.4)
glow=np.exp(-(((x-0.62)/0.32)**2+((y-0.6)/0.12)**2))[...,None]
img=sky+glow*(hor-mid)*0.9
# stars
n=900; sx=rng.integers(0,W,n); sy=rng.integers(0,int(H*0.45),n); b=rng.random(n)**3*90
for X,Y,B in zip(sx,sy,b): img[Y,X]+=B
def ridge(base,amp,freqs,seed):
    r=np.random.default_rng(seed); xs=np.linspace(0,1,W); h=np.full(W,base)
    for f,a in freqs: h+=amp*a*np.sin(2*np.pi*(f*xs+r.random()))
    return h
layers=[(0.58,0.05,[(1.3,1),(3.1,.5),(7.2,.25),(17,.08)],[28,52,72],1),
        (0.66,0.05,[(1.1,1),(2.7,.6),(6.3,.3),(15,.1)],[18,36,54],2),
        (0.75,0.045,[(0.9,1),(2.3,.5),(5.1,.3),(13,.12)],[12,24,38],3),
        (0.86,0.04,[(0.7,1),(1.9,.6),(4.4,.25),(11,.1)],[8,15,25],4)]
Y=np.arange(H)[:,None]
for base,amp,fr,col,seed in layers:
    h=(ridge(base,amp,fr,seed)*H)[None,:]
    m=np.clip(Y-h+1.5,0,1)[...,None]
    haze=np.clip((Y-h)/(H*0.25),0,1)[...,None]
    c=np.array(col,float)*(1-0.25*haze)
    img=img*(1-m)+c*m
img+=rng.normal(0,1.6,img.shape)
im=Image.fromarray(np.clip(img,0,255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.6))
im.save('wallpaper.jpg', quality=95)
im.resize((1920,1080),Image.LANCZOS).save('wallpaper.png')
