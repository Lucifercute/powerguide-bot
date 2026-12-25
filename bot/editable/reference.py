"""The user's style reference prepared for the background and the passport.

A picture or a PDF goes to the models as it is (they read PDF themselves); a long PDF — its
cover and typical pages, a brand book — its pages about slides, colours, fonts and graphics. A PPTX gives:
up to 4 characteristic slides as a PDF, its empty layout (background, logos, footers) as the
background, the fonts its text really uses and where the layout puts the slide number.
LibreOffice converts on the server; on a Windows machine without it PowerPoint does (local runs).
"""
import asyncio
import copy
import glob
import logging
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image as PILImage
from pptx import Presentation

from bot.llm import Image, LLMError
from bot import i18n

log = logging.getLogger(__name__)

IMAGE_TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}
DOCUMENT_TYPES = {'.pdf': 'application/pdf', '.pptx': None}
MAX_SLIDES = 5  # PDF pages or PPTX slides the models see: the cover and 4 typical inner pages


class UnreadableReference(ValueError):
    """The reference cannot be read; the message is for the user."""


@dataclass
class Reference:
    parts: list[Image]  # what the models see
    kind: str  # 'image', 'pdf', 'pptx'
    layout: bytes | None = None  # PPTX: the empty layout, PNG in its own proportions
    fonts: list[str] = field(default_factory=list)  # PPTX: fonts of the real text, most used first
    slide_number: dict | None = None  # PPTX: {'x','y','w','h' (% of the slide), 'size' (pt), 'color', 'align'}
    brandbook: bool = False  # PDF: a brand book (bot.editable.brandbook)
    slide_pages: list[int] = field(default_factory=list)  # a brand book: pages (among parts) that may show a slide sample
    graphic_pages: list[int] = field(default_factory=list)  # a brand book: pages (among parts), the most drawing first


def kind_of(path: str | Path) -> str:
    suffix = Path(path).suffix.lower()
    return 'pdf' if suffix == '.pdf' else 'pptx' if suffix == '.pptx' else 'image'


async def prepare(path: str | Path, soffice: str | None, ask=None) -> Reference:
    """ask: prompt 04k (Pipeline.brandbook_terms) — whether a long PDF is a brand book and the words to find
    its pages by; without it a PDF is never taken for a brand book."""
    path = Path(path)
    kind = kind_of(path)
    if kind == 'image':
        return Reference([Image(path.read_bytes(), IMAGE_TYPES.get(path.suffix.lower(), 'image/png'))], kind)
    if kind == 'pdf':
        if ask is not None:
            await classify(path, ask)
        data = await asyncio.to_thread(pdf_pages, path)
        _, book = pages_of(path)
        cache = path.with_suffix('.pages.json')
        info = json.loads(cache.read_text(encoding='utf-8')) if cache.is_file() else {}
        return Reference([Image(data, 'application/pdf')], kind, brandbook=book, slide_pages=info.get('slides', []),
                         graphic_pages=info.get('graphic', []))
    cache = path.with_suffix('.reference.json')
    pdf, layout = path.with_suffix('.slides.pdf'), path.with_suffix('.layout.png')
    if not (cache.is_file() and pdf.is_file() and layout.is_file()):
        await asyncio.to_thread(_convert_pptx, path, pdf, layout, soffice)
        info = {'fonts': pptx_fonts(path), 'slide_number': slide_number(path)}
        cache.write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
    info = json.loads(cache.read_text(encoding='utf-8'))
    return Reference([Image(pdf.read_bytes(), 'application/pdf')], kind, layout.read_bytes(),
                     info['fonts'], info['slide_number'])




PAGES_VERSION = 2  # .pages.json: 2 — a brand book found by the words of prompt 04k and the bookmarks


async def classify(path: Path, ask) -> None:
    """A long PDF with a text layer: prompt 04k reads an excerpt — a brand book or not, the words of its
    language — and the code picks its pages (brandbook.pages). Cached next to it, with what was made
    from the old choice (the cut PDF, page pictures) dropped. Without readable text (only OCR would
    read it) or when it is not a brand book: the usual pages. A failed request is not cached."""
    from . import brandbook
    cache = path.with_suffix('.pages.json')
    if cache.is_file() and json.loads(cache.read_text(encoding='utf-8')).get('v') == PAGES_VERSION:
        return
    book = await asyncio.to_thread(brandbook.read, path)
    info = {'v': PAGES_VERSION, 'pages': picked(len(book.texts)) if book else [], 'brandbook': False,
            'slides': [], 'graphic': []}
    if book is not None and len(book.texts) > MAX_SLIDES and brandbook.readable(book):
        try:
            terms = await ask(brandbook.excerpt(book))
        except LLMError as e:
            log.warning('brand book check failed, the usual pages: %s', e)
            return
        if isinstance(terms, brandbook.Terms):
            info['terms'] = terms.model_dump()
            found = brandbook.pages(book, terms)
            if found:
                info.update(pages=found[0], brandbook=True, slides=found[1], graphic=found[2])
    for old in [path.with_suffix('.pages.pdf'), *path.parent.glob(glob.escape(path.stem) + '.page*.png')]:
        old.unlink(missing_ok=True)
    cache.write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')


def pages_of(path: Path) -> tuple[list[int], bool]:
    """1-based pages of a PDF the models see and whether it is a brand book (classify's cache; without
    it the cover and pages spread evenly)."""
    import pikepdf
    cache = path.with_suffix('.pages.json')
    if cache.is_file():
        info = json.loads(cache.read_text(encoding='utf-8'))
        return info['pages'], info['brandbook']
    try:
        with pikepdf.open(path) as pdf:
            return picked(len(pdf.pages)), False
    except Exception:  # a PDF pikepdf cannot read: the models get it as it is
        return [], False


def pdf_pages(path: Path) -> bytes:
    """The PDF the models see: as it is when short; else its pages_of (cached)."""
    import pikepdf
    small = path.with_suffix('.pages.pdf')
    if small.is_file():
        return small.read_bytes()
    pages, _ = pages_of(path)
    try:
        pdf = pikepdf.open(path)
    except Exception:  # a PDF pikepdf cannot read: the models get it as it is
        return path.read_bytes()
    with pdf:
        if len(pdf.pages) <= MAX_SLIDES:
            return path.read_bytes()
        out = pikepdf.new()
        for n in pages:
            out.pages.append(pdf.pages[n - 1])
        out.save(small)
    return small.read_bytes()


# PPTX surgery with python-pptx: a deck of the picked slides and a deck of one empty layout slide.

def picked(count: int) -> list[int]:
    """1-based page numbers: all of a short document; else the cover and 4 pages spread over its
    middle (the first two after the cover and the last two are often contents and contacts)."""
    if count <= MAX_SLIDES:
        return list(range(1, count + 1))
    lo, hi = (4, count - 2) if count >= 12 else (2, count)
    inner = MAX_SLIDES - 1
    return sorted({1, *(round(lo + i * (hi - lo) / (inner - 1)) for i in range(inner))})


def _keep(prs, numbers):
    ids = prs.slides._sldIdLst
    for number, sld in reversed(list(enumerate(list(ids), 1))):
        if number not in numbers:
            prs.part.drop_rel(sld.rId)
            ids.remove(sld)


def slides_deck(src: Path, out: Path) -> None:
    prs = Presentation(src)
    count = len(prs.slides)
    if not count:
        raise UnreadableReference('В презентации нет слайдов')
    _keep(prs, picked(count))
    prs.save(out)


def layout_deck(src: Path, out: Path) -> None:
    """One slide on the layout of slide 2 (or 1): no placeholders except its own footer and date."""
    prs = Presentation(src)
    count = len(prs.slides)
    model = prs.slides[min(2, count) - 1]
    keep = [copy.deepcopy(s._element) for s in model.placeholders
            if s.placeholder_format.type is not None and s.placeholder_format.type.name in ('FOOTER', 'DATE')]
    layout = model.slide_layout
    _keep(prs, [])
    slide = prs.slides.add_slide(layout)
    for shape in list(slide.placeholders):
        shape._element.getparent().remove(shape._element)
    for element in keep:
        slide.shapes._spTree.append(element)
    prs.save(out)


def pptx_fonts(src: Path) -> list[str]:
    """Fonts the slides' text really uses, by characters; theme references resolved."""
    import zipfile
    z = zipfile.ZipFile(src)
    names = z.namelist()
    theme_name = next((n for n in names if n.startswith('ppt/theme/theme')), None)
    theme = z.read(theme_name).decode('utf-8', 'replace') if theme_name else ''
    major = re.search(r'<a:majorFont>\s*<a:latin typeface="([^"]*)"', theme)
    minor = re.search(r'<a:minorFont>\s*<a:latin typeface="([^"]*)"', theme)
    themed = {'+mj-lt': major.group(1) if major else '', '+mn-lt': minor.group(1) if minor else ''}
    count = Counter()
    for n in names:
        if re.fullmatch(r'ppt/slides/slide\d+\.xml', n):
            x = z.read(n).decode('utf-8', 'replace')
            for run in re.findall(r'<a:r>(.*?)</a:r>', x, re.S):
                f = re.search(r'<a:latin typeface="([^"]*)"', run)
                f = themed.get(f.group(1) if f else '+mn-lt', f.group(1) if f else '')
                if f:
                    count[f] += sum(len(t) for t in re.findall(r'<a:t>([^<]*)</a:t>', run))
    return [f for f, _ in count.most_common(3)]


def slide_number(src: Path) -> dict | None:
    """Where and how the deck shows the slide number: from a slide that has it, else None."""
    prs = Presentation(src)
    W, H = prs.slide_width, prs.slide_height
    for slide in prs.slides:
        for shape in slide.shapes:
            numbered = 'type="slidenum"' in shape._element.xml  # a number field in any text box
            if not numbered and not (shape.is_placeholder and shape.placeholder_format.type is not None
                                     and shape.placeholder_format.type.name == 'SLIDE_NUMBER'):
                continue
            box = shape
            if shape.width is None:  # position inherited from the layout
                box = next((p for p in slide.slide_layout.placeholders
                            if p.placeholder_format.type is not None and p.placeholder_format.type.name == 'SLIDE_NUMBER'), None)
                if box is None or box.width is None:
                    continue
            xml = shape._element.xml + (box._element.xml if box is not shape else '')
            size = re.search(r'\bsz="(\d+)"', xml)
            color = re.search(r'<a:srgbClr val="([0-9A-Fa-f]{6})"', xml)
            align = re.search(r'\balgn="(\w+)"', xml)
            return {'x': box.left / W * 100, 'y': box.top / H * 100, 'w': box.width / W * 100, 'h': box.height / H * 100,
                    'size': int(size.group(1)) / 100 if size else 12, 'color': color.group(1) if color else None,
                    'align': align.group(1) if align else 'r'}
    return None


# Converters: LibreOffice (server) or PowerPoint (a Windows machine without LibreOffice).

def _convert_pptx(src: Path, pdf: Path, layout: Path, soffice: str | None) -> None:
    with tempfile.TemporaryDirectory(prefix='pg-ref-') as folder:
        folder = Path(folder)
        slides, empty = folder / 'slides.pptx', folder / 'layout.pptx'
        slides_deck(src, slides)
        layout_deck(src, empty)
        if soffice:
            _soffice(soffice, slides, 'pdf', folder)
            _soffice(soffice, empty, 'png:impress_png_Export:{"PixelWidth":{"type":"long","value":"2400"}}', folder)
            if not (folder / 'layout.png').is_file():  # an older LibreOffice: no size option
                _soffice(soffice, empty, 'png', folder)
        elif os.name == 'nt' and shutil.which('powershell'):
            _powerpoint(slides, folder / 'slides.pdf', empty, folder / 'layout.png')
        else:
            raise UnreadableReference('Презентацию PowerPoint сейчас не получается прочитать. Пришлите картинку или PDF.')
        if not ((folder / 'slides.pdf').is_file() and (folder / 'layout.png').is_file()):
            raise UnreadableReference('Не удалось прочитать презентацию. Пришлите картинку или PDF.')
        shutil.move(folder / 'slides.pdf', pdf)
        shutil.move(folder / 'layout.png', layout)


def _soffice(soffice, src, target, outdir):
    from bot.limits import LIBREOFFICE
    with LIBREOFFICE, tempfile.TemporaryDirectory(prefix='soffice-') as profile:
        subprocess.run([soffice, '--headless', '--norestore', f'-env:UserInstallation={Path(profile).as_uri()}',
                        '--convert-to', target, '--outdir', str(outdir), str(src)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)


def _powerpoint(slides, pdf, empty, png):
    script = r'''param($slides, $pdf, $empty, $png)
$pp = New-Object -ComObject PowerPoint.Application
$p = $pp.Presentations.Open($slides, -1, 0, 0); $p.SaveAs($pdf, 32); $p.Close()
$e = $pp.Presentations.Open($empty, -1, 0, 0)
$w = [int](1350 * $e.PageSetup.SlideWidth / $e.PageSetup.SlideHeight)
$e.Slides(1).Export($png, 'PNG', $w, 1350); $e.Close()'''
    with tempfile.TemporaryDirectory(prefix='pg-pp-') as folder:
        ps1 = Path(folder) / 'convert.ps1'
        ps1.write_text(script, encoding='utf-8-sig')
        subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps1),
                        str(slides), str(pdf), str(empty), str(png)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)


# The layout drawn in its own proportions → a background of the slide's proportions without stretching.

def _components(im, cell=5):
    px = im.load()
    W, H = im.size
    gw, gh = W // cell, H // cell
    base = Counter(px[x, y] for x in range(0, W, 2) for y in range(0, H, 2)).most_common(1)[0][0]
    busy = set()
    for gx in range(gw):
        for gy in range(gh):
            vals = [px[x, y] for x in range(gx * cell, gx * cell + cell) for y in range(gy * cell, gy * cell + cell)]
            off = sum(1 for v in vals if sum(abs(a - b) for a, b in zip(v, base)) > 60)
            light = [sum(v) / 3 for v in vals]
            if off > len(vals) * .15 or max(light) - min(light) > 50:
                busy.add((gx, gy))
    seen, boxes = set(), []
    for start in sorted(busy):
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            x, y = stack.pop()
            comp.append((x, y))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    n = (x + dx, y + dy)
                    if n in busy and n not in seen:
                        seen.add(n)
                        stack.append(n)
        xs = [x for x, _ in comp]
        ys = [y for _, y in comp]
        boxes.append((min(xs) * cell, min(ys) * cell, min(W, (max(xs) + 1) * cell), min(H, (max(ys) + 1) * cell)))
    return base, boxes


def refit_background(data: bytes, width=1600, height=900) -> bytes:
    """Decor keeps its size and sticks to its side; bands across the slide stretch along it;
    a large element in the middle → the scaled layout cropped in the centre."""
    im = PILImage.open(io.BytesIO(data)).convert('RGB')
    if abs(im.width / im.height - width / height) < .02:
        out = im.resize((width, height), PILImage.LANCZOS)
    else:
        im = im.resize((round(im.width * height / im.height), height), PILImage.LANCZOS)
        base, boxes = _components(im, cell=max(4, height // 90))
        W = im.width
        wide = [b for b in boxes if b[2] - b[0] > W * .6 and not (b[0] <= W * .01 and b[2] >= W * .99)]
        if W > width or wide:
            k = max(width / im.width, height / im.height)
            im = im.resize((round(im.width * k), round(im.height * k)), PILImage.LANCZOS)
            x, y = (im.width - width) // 2, (im.height - height) // 2
            out = im.crop((x, y, x + width, y + height))
        else:
            out = PILImage.new('RGB', (width, height), base)
            m = 6
            for x0, y0, x1, y1 in boxes:
                x0, y0, x1, y1 = max(0, x0 - m), max(0, y0 - m), min(W, x1 + m), min(height, y1 + m)
                part = im.crop((x0, y0, x1, y1))
                if x0 <= W * .01 and x1 >= W * .99:
                    out.paste(part.resize((width, y1 - y0), PILImage.LANCZOS), (0, y0))
                elif (x0 + x1) / 2 < W / 2:
                    out.paste(part, (x0, y0))
                else:
                    out.paste(part, (x0 + width - W, y0))
    buf = io.BytesIO()
    out.save(buf, 'PNG')
    return buf.getvalue()


def add_slide_numbers(pptx_path: Path, spec: dict, font: str | None = None) -> None:
    """A slide-number field where the reference deck had it (all slides but the title one)."""
    from lxml import etree
    from pptx.util import Emu, Pt
    prs = Presentation(pptx_path)
    W, H = prs.slide_width, prs.slide_height
    align = {'l': 'l', 'ctr': 'ctr', 'r': 'r'}.get(spec.get('align'), 'r')
    for number, slide in enumerate(prs.slides, 1):
        if number == 1:
            continue
        box = slide.shapes.add_textbox(Emu(int(W * spec['x'] / 100)), Emu(int(H * spec['y'] / 100)),
                                       Emu(int(W * spec['w'] / 100)), Emu(int(H * spec['h'] / 100)))
        box.name = 'Slide Number'
        p = box.text_frame.paragraphs[0]._p
        a = 'http://schemas.openxmlformats.org/drawingml/2006/main'
        ppr = etree.SubElement(p, f'{{{a}}}pPr', algn=align)
        p.insert(0, ppr)
        fld = etree.SubElement(p, f'{{{a}}}fld', id='{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}', type='slidenum')
        rpr = etree.SubElement(fld, f'{{{a}}}rPr', lang=('en-US' if i18n.deck() == i18n.EN else 'ru-RU'), sz=str(int(round(spec.get('size', 12) * 100))))
        fill = etree.SubElement(rpr, f'{{{a}}}solidFill')
        etree.SubElement(fill, f'{{{a}}}srgbClr', val=(spec.get('color') or '7F7F7F').upper())
        if font:
            etree.SubElement(rpr, f'{{{a}}}latin', typeface=font)
            etree.SubElement(rpr, f'{{{a}}}cs', typeface=font)
        etree.SubElement(fld, f'{{{a}}}t').text = str(number)
    prs.save(pptx_path)


# A typical inner page of a PDF reference as a picture: the image model edits it into a background.

def typical_page(count: int) -> int:
    """1-based: the middle one of the inner pages the models see."""
    pages = picked(count)
    inner = pages[1:] or pages
    return inner[len(inner) // 2]


def pdf_page_png(path: Path, soffice: str | None, page: int = 0) -> bytes:
    """An inner page of a PDF as PNG (cached next to it): pikepdf cuts the page, LibreOffice
    draws it (the first page of a one-page PDF); on Windows without LibreOffice — Windows.Data.Pdf."""
    import pikepdf
    cached = path.with_suffix(f'.page{page}.png')
    if cached.is_file():
        return cached.read_bytes()
    pages, _ = pages_of(path)
    with pikepdf.open(path) as pdf:
        pages = pages or picked(len(pdf.pages))
        # page: the number among the pages the models saw (the layout's clean_page); else the typical one
        n = pages[page - 1] if 1 <= page <= len(pages) else typical_page(len(pdf.pages))
        one = pikepdf.new()
        one.pages.append(pdf.pages[n - 1])
        with tempfile.TemporaryDirectory(prefix='pg-page-') as folder:
            folder = Path(folder)
            single = folder / 'page.pdf'
            one.save(single)
            png = folder / 'page.png'
            if soffice:
                _soffice(soffice, single, 'png', folder)
            elif os.name == 'nt' and shutil.which('powershell'):
                _windows_pdf(single, png)
            if not png.is_file():
                raise UnreadableReference('Не удалось прочитать страницы PDF. Пришлите картинку страницы.')
            shutil.move(png, cached)
    return cached.read_bytes()


def _windows_pdf(pdf: Path, png: Path) -> None:
    script = r'''param($pdf, $png)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$g = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$a = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
function W($op, [Type]$t) { $x = $g.MakeGenericMethod($t).Invoke($null, @($op)); $x.Wait(-1) | Out-Null; $x.Result }
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
$f = W ([Windows.Storage.StorageFile]::GetFileFromPathAsync($pdf)) ([Windows.Storage.StorageFile])
$d = W ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($f)) ([Windows.Data.Pdf.PdfDocument])
$p = $d.GetPage(0); $s = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
$o = New-Object Windows.Data.Pdf.PdfPageRenderOptions; $o.DestinationWidth = 1600
$t = $a.Invoke($null, @($p.RenderToStreamAsync($s, $o))); $t.Wait(-1) | Out-Null
$n = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($s); $n.Position = 0
$fs = [System.IO.File]::Create($png); $n.CopyTo($fs); $fs.Close()'''
    with tempfile.TemporaryDirectory(prefix='pg-winpdf-') as folder:
        ps1 = Path(folder) / 'page.ps1'
        ps1.write_text(script, encoding='utf-8-sig')
        subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ps1), str(pdf), str(png)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
