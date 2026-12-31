"""Validation, bounded downsampling and conservative duplicate checks."""
from io import BytesIO
import warnings
from PIL import Image, ImageOps, ImageChops, ImageStat
import pyvips

pyvips.cache_set_max(0)
MAX_DOWNLOAD=20*1024*1024
ACCEPT=('JPEG','PNG','WEBP','BMP','GIF','TIFF')
LIMIT=2560

class TooLarge(ValueError): pass

def white_rgb(im):
    if im.mode=='RGB': return im
    if 'A' in im.getbands() or 'transparency' in im.info:
        rgba=im.convert('RGBA')
        canvas=Image.new('RGB',im.size,'white')
        canvas.paste(rgba,mask=rgba.getchannel('A'))
        return canvas
    return im.convert('RGB')

def encode(im):
    im=white_rgb(im)
    w,h=im.size
    if max(w,h)>min(w,h)*20:
        # Pad very narrow images without cropping text.
        pad=(max(w,h)+19)//20
        im=ImageOps.pad(im,(max(w,pad),max(h,pad)),color='white')
    out=BytesIO()
    im.save(out,format='JPEG',quality=91)
    if out.tell()>9_500_000:
        out=BytesIO()
        im.save(out,format='JPEG',quality=80)
    return out.getvalue()

def prepare(data):
    if len(data)>MAX_DOWNLOAD: raise TooLarge()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            with Image.open(BytesIO(data),formats=ACCEPT) as im:
                fmt=im.format
                w,h=im.size
                if getattr(im,'is_animated',False) or getattr(im,'n_frames',1)!=1:
                    raise ValueError('animation')
                if w*h>85_000_000 or max(w,h)>65000:
                    raise TooLarge()
                if fmt in ('WEBP','GIF','BMP','TIFF') and w*h>18_000_000:
                    raise TooLarge()
                shrink=max(w,h)>LIMIT or len(data)>8_000_000
                keep=fmt in ('JPEG','PNG') and not shrink and max(w,h)<=20*min(w,h)
                if keep:
                    im.verify()
                    with Image.open(BytesIO(data),formats=(fmt,)) as check:
                        check.load()
                    return data
                if fmt in ('JPEG','PNG') and shrink:
                    # The decoder streams input, avoiding a full-size uncompressed PNG in RAM.
                    thumb=pyvips.Image.thumbnail_buffer(data,LIMIT,height=LIMIT,size='down',
                                                       fail_on='error')
                    if thumb.hasalpha(): thumb=thumb.flatten(background=[255])
                    if max(thumb.width,thumb.height)<=20*min(thumb.width,thumb.height):
                        result=thumb.jpegsave_buffer(Q=90,strip=True)
                        if len(result)<=9_500_000: return result
                    with Image.open(BytesIO(thumb.jpegsave_buffer(Q=88,strip=True))) as small:
                        return encode(small)
                im.thumbnail((LIMIT,LIMIT),Image.Resampling.LANCZOS)
                return encode(ImageOps.exif_transpose(im))
    except (Image.DecompressionBombError,Image.DecompressionBombWarning):
        raise TooLarge() from None
    except (OSError,EOFError,SyntaxError,OverflowError,pyvips.Error,TypeError,IndexError,KeyError):
        raise ValueError('invalid raster') from None

def thumb(data,side):
    with Image.open(BytesIO(data),formats=('JPEG','PNG','WEBP')) as im:
        im.draft('RGB',(side*2,side*2))
        rgb=white_rgb(ImageOps.exif_transpose(im))
        return rgb.resize((side,side),Image.Resampling.LANCZOS)

def signature(data):
    with Image.open(BytesIO(data),formats=('JPEG','PNG','WEBP')) as im:
        w,h=im.size
        if im.getexif().get(274,1) in (5,6,7,8): w,h=h,w
    return w/h,thumb(data,32).tobytes()

def likely_same(data,ratio,small,other,path):
    # Allow JPEG recompression while guarding against different text on the same template.
    if not (0.994<ratio/other['ratio']<1.006): return False
    a=Image.frombytes('RGB',(32,32),small)
    b=Image.frombytes('RGB',(32,32),other['pixels'])
    if max(ImageStat.Stat(a).stddev)<6 and small!=other['pixels']: return False
    if max(ImageStat.Stat(ImageChops.difference(a,b)).rms)>3.0: return False
    diff=ImageChops.difference(thumb(data,256),thumb(path.read_bytes(),256))
    return max(ImageStat.Stat(diff).rms)<4.0 and max(mx for mn,mx in diff.getextrema())<48
