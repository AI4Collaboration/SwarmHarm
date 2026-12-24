"""Export the manuscript's editable SVG components at 6.75 inches with live text.

The embedded font instances are created in memory. No system font is required.
This exporter implements the primitives used by the three setup drawings.
"""
from pathlib import Path
import io
from base64 import b64encode
import re
from xml.etree import ElementTree as ET

from fontTools.ttLib import TTFont as OpenFont
from fontTools.varLib.instancer import instantiateVariableFont
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.basePen import BasePen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.svgLib.path import parse_path
from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

BASE = Path(__file__).resolve().parent
FONTS = BASE / 'fonts'
INTER = FONTS / 'Inter.woff2'
TERMES = FONTS / 'texgyretermes-bold.otf'


def register(font, name):
    stream = io.BytesIO()
    font.flavor = None
    font.save(stream)
    stream.seek(0)
    pdfmetrics.registerFont(TTFont(name, stream))


def face(serif, weight):
    name = 'TermesPrint-Bold' if serif else f'InterPrint-W{weight}'
    if name in pdfmetrics.getRegisteredFontNames():
        return name
    if serif:
        otf = OpenFont(TERMES)
        # ReportLab embeds quadratic fonts. Convert the heading outlines only
        # for the internal PDF subset, preserving the original advance widths.
        src = otf.getGlyphSet()
        cmap = {k:v for k,v in otf.getBestCmap().items() if 32 <= k < 127}
        order = ['.notdef'] + sorted(set(cmap.values()))
        builder = FontBuilder(otf['head'].unitsPerEm, isTTF=True)
        builder.setupGlyphOrder(order)
        builder.setupCharacterMap(cmap)
        outlines = {}
        for g in order:
            pen = TTGlyphPen(None)
            src[g].draw(Cu2QuPen(pen, max_err=.35, reverse_direction=True))
            outlines[g] = pen.glyph()
        builder.setupGlyf(outlines)
        builder.setupHorizontalMetrics({g:otf['hmtx'][g] for g in order})
        builder.setupHorizontalHeader(ascent=otf['hhea'].ascent, descent=otf['hhea'].descent)
        builder.setupNameTable(dict(familyName='Termes Print', styleName='Bold',
            fullName='Termes Print Bold', psName=name, uniqueFontIdentifier=name))
        builder.setupOS2(sTypoAscender=800, sTypoDescender=-220, usWinAscent=1050, usWinDescent=290)
        builder.setupPost()
        register(builder.font,name)
    else:
        var = OpenFont(INTER)
        restricted = instantiateVariableFont(var, {'wght':weight, 'opsz':14}, inplace=True)
        table = restricted['name']
        for k, val in [(1,name),(2,'Regular'),(4,name),(6,name)]:
            table.setName(val,k,3,1,1033)
            table.setName(val,k,1,0,0)
        register(restricted,name)
    return name


class CurvePen(BasePen):
    def __init__(self, path):
        super().__init__(None)
        self.p = path
    def _moveTo(self, a):
        self.p.moveTo(*a)
    def _lineTo(self, a):
        self.p.lineTo(*a)
    def _curveToOne(self, a,b,c):
        self.p.curveTo(*a,*b,*c)
    def _closePath(self):
        self.p.close()


def draw(c, n):
    kind = n.tag.rsplit('}',1)[-1]
    if kind in {'title','desc','defs','style'}:
        return
    c.saveState()
    for k, t in re.findall(r'([a-zA-Z]+)\(([^)]+)\)', n.get('transform','')):
        nums = [float(x) for x in re.split(r'[,\s]+', t)]
        if k == 'scale' and len(nums)==1:
            nums *= 2
        {'translate':c.translate,'matrix':c.transform,'rotate':c.rotate,'scale':c.scale}[k](*nums)
    def fl(k, default=0):
        return float(n.get(k, default))
    fill, edge = n.get('fill','black'), n.get('stroke','none')
    kw = dict(fill=int(fill!='none'),stroke=int(edge!='none'))
    if kw['fill'] and fill != 'black':
        c.setFillColor(HexColor("#FFFFFF" if fill=="white" else fill))
    if kw['stroke']:
        c.setStrokeColor(HexColor(edge))
        c.setLineWidth(fl('stroke-width',1))
    if 'opacity' in n.attrib:
        c.setStrokeAlpha(fl('opacity'))
        c.setFillAlpha(fl('opacity'))
    if 'stroke-dasharray' in n.attrib:
        c.setDash([float(z) for z in re.split(r'[,\s]+',n.get('stroke-dasharray'))])
    if kind in {'svg','g'}:
        for sub in n:
            draw(c,sub)
    elif kind == 'circle':
        c.circle(fl('cx'),fl('cy'),fl('r'),**kw)
    elif kind == 'ellipse':
        x,y,rx,ry = (fl(k) for k in ('cx','cy','rx','ry'))
        c.ellipse(x-rx,y-ry,x+rx,y+ry,**kw)
    elif kind == 'rect':
        c.roundRect(fl('x'),fl('y'),fl('width'),fl('height'),fl('rx'),**kw)
    elif kind == 'path':
        p=c.beginPath()
        parse_path(n.get('d'),CurvePen(p))
        c.drawPath(p,fillMode=1,**kw)
    elif kind=='text':
        name=face('Termes' in n.get('font-family',''),int(n.get('font-weight','500')))
        size=fl('font-size')
        c.translate(fl('x'),fl('y'))
        c.scale(1,-1)
        c.setFont(name,size)
        fn={'start':c.drawString,'middle':c.drawCentredString,'end':c.drawRightString}
        fn[n.get('text-anchor','start')](0,0,n.text)
    else:
        raise ValueError('Unhandled SVG element '+kind)
    c.restoreState()


def setup(out, source='framework', filename='fig1_framework'):
    out=Path(out)
    out.mkdir(exist_ok=True,parents=True)
    text=(BASE/(source+'.svg')).read_text(encoding='utf-8')
    css = '@font-face{font-family:Inter;font-style:normal;font-weight:100 900;src:url(data:font/woff2;base64,'+b64encode(INTER.read_bytes()).decode()+') format("woff2")}\n'
    css += '@font-face{font-family:"TeX Gyre Termes";font-style:normal;font-weight:700;src:url(data:font/otf;base64,'+b64encode(TERMES.read_bytes()).decode()+') format("opentype")}\n'
    css += 'text{font-optical-sizing:none;font-kerning:none;font-variant-ligatures:none}'
    text=text.replace('/* FONTS */',css)
    doc=ET.fromstring(text)
    x,y,w,h=map(float,doc.get('viewBox').split())
    scale=486/w
    target=out/filename
    target.with_suffix('.svg').write_text(text,encoding='utf-8')
    c=Canvas(str(target.with_suffix('.pdf')),pagesize=(486,h*scale),pageCompression=1,
             invariant=1,initialFontName=face(False,500),initialFontSize=9)
    c.setTitle(doc.find('{*}title').text)
    c.setSubject(doc.find('{*}desc').text)
    c.setAuthor('SwarmHarm')
    c.setLineJoin(1)
    c.setLineCap(1)
    c.translate(0,h*scale)
    c.scale(scale,-scale)
    draw(c,doc)
    c.showPage()
    c.save()
    print(f'{filename:<25}486 x {h*scale:.2f} pt')


if __name__=='__main__':
    setup(BASE.parent/'figures')
