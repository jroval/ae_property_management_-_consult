"""Publica en la web las newsletters enviadas con Mailchimp.

Lee el RSS del archivo de campañas de Mailchimp y, por cada campaña nueva:
- descarga sus imágenes a assets/images/newsletter/<slug>/ en WebP,
- genera <idioma>/newsletter-<slug>.html con el contenido limpio,
- la añade a data/newsletter.json.
Después regenera <idioma>/newsletter.html (el listado) en es, en y de.

Uso:
  python tools/newsletter.py                 (lee la configuración de las variables de entorno)
  NEWSLETTER_FEED=archivo.xml python tools/newsletter.py   (prueba con un feed local)

Variables:
  NEWSLETTER_FEED           URL del feed RSS (o ruta a un .xml local para probar)
  NEWSLETTER_LANG           idioma en que se escribe la newsletter: es, en o de (por defecto es)
  NEWSLETTER_SUBSCRIBE_URL  formulario de alta alojado en Mailchimp (si falta, no sale el botón)

Para quitar una newsletter publicada: borrar su entrada de data/newsletter.json,
su página y su carpeta de imágenes.
"""

import email.utils
import hashlib
import html
import io
import json
import os
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "newsletter.json"
IMG_DIR = ROOT / "assets" / "images" / "newsletter"
SHELL = "propiedades.html"  # página de la que se toman cabecera, menú y pie
SITE = "https://aeproperties.es"
LANGS = ("es", "en", "de")

T = {
    "es": {
        "title": "Newsletter | AE Property Management & Consult",
        "desc": "Novedades y consejos de AE Property Management & Consult sobre propiedades en Mallorca.",
        "eyebrow": "Newsletter",
        "h1": "Noticias <span>de AE.</span>",
        "intro": "Lo que contamos a nuestros clientes: novedades, consejos y propiedades en Mallorca.",
        "subscribe": "Suscríbase a la newsletter",
        "empty": "Todavía no hay ninguna newsletter publicada.",
        "read": "Leer la newsletter",
        "back": "Newsletter",
        "home": "Inicio",
        "only": {"es": "", "en": "En inglés", "de": "En alemán"},
        "months": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
                   "agosto", "septiembre", "octubre", "noviembre", "diciembre"],
        "date": "{d} de {m} de {y}",
        "locale": "es_ES",
    },
    "en": {
        "title": "Newsletter | AE Property Management & Consult",
        "desc": "News and advice from AE Property Management & Consult on property in Mallorca.",
        "eyebrow": "Newsletter",
        "h1": "News <span>from AE.</span>",
        "intro": "What we share with our clients: news, advice and properties in Mallorca.",
        "subscribe": "Subscribe to the newsletter",
        "empty": "No newsletters have been published yet.",
        "read": "Read the newsletter",
        "back": "Newsletter",
        "home": "Home",
        "only": {"es": "In Spanish", "en": "", "de": "In German"},
        "months": ["January", "February", "March", "April", "May", "June", "July",
                   "August", "September", "October", "November", "December"],
        "date": "{d} {m} {y}",
        "locale": "en_GB",
    },
    "de": {
        "title": "Newsletter | AE Property Management & Consult",
        "desc": "Neuigkeiten und Tipps von AE Property Management & Consult rund um Immobilien auf Mallorca.",
        "eyebrow": "Newsletter",
        "h1": "Neues <span>von AE.</span>",
        "intro": "Was wir unseren Kunden erzählen: Neuigkeiten, Tipps und Immobilien auf Mallorca.",
        "subscribe": "Newsletter abonnieren",
        "empty": "Es wurde noch kein Newsletter veröffentlicht.",
        "read": "Newsletter lesen",
        "back": "Newsletter",
        "home": "Startseite",
        "only": {"es": "Auf Spanisch", "en": "Auf Englisch", "de": ""},
        "months": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
                   "August", "September", "Oktober", "November", "Dezember"],
        "date": "{d}. {m} {y}",
        "locale": "de_DE",
    },
}

# Párrafos del pie de Mailchimp que no se publican
SKIP_TEXT = re.compile(
    r"unsubscribe|darse de baja|darte de baja|abmelden|update your preferences|"
    r"actualizar (tus|sus) preferencias|view this email|(ver|visualiza|visualizar) este (correo|email)|"
    r"im browser ansehen|copyright|\*\|", re.I)
# Emojis: el correo los usa, la web no
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]")


def no_emoji(s):
    return re.sub(r"\s{2,}", " ", EMOJI.sub("", s)).strip()
# Bloques del correo que no son contenido (cabecera previa, pie, iconos sociales)
SKIP_BLOCK = re.compile(r"preheader|preview|footer|canspam|social|follow|monkey|rewards", re.I)


def esc(s):
    return html.escape(s, quote=True)


def slugify(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:60].rstrip("-") or "newsletter"


def fetch(url):
    if re.match(r"https?://", url):
        req = urllib.request.Request(url, headers={"User-Agent": "aeproperties-newsletter"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    return Path(url).read_bytes()


# ---------------------------------------------------------------- limpieza


class Cleaner(HTMLParser):
    """Deja solo títulos, párrafos, listas, enlaces, negritas e imágenes."""

    KEEP = {"h1": "h2", "h2": "h2", "h3": "h3", "h4": "h3", "p": "p", "ul": "ul", "ol": "ol",
            "li": "li", "strong": "strong", "b": "strong", "em": "em", "i": "em",
            "blockquote": "blockquote", "a": "a", "br": "br"}
    BLOCKS = {"h2", "h3", "p", "li", "blockquote"}
    VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "source", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.images = []
        self.stack = []      # (tag, salida o None, ¿se salta?)
        self.skip = 0
        self.block = None    # bloque abierto: [etiqueta, partes]

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        hidden = "display:none" in (a.get("style") or "").replace(" ", "")
        skipping = tag in ("style", "script", "head", "title") or hidden or \
            bool(SKIP_BLOCK.search((a.get("class") or "") + " " + (a.get("id") or "")))
        if tag == "img":
            if not self.skip:
                self._img(a)
            return
        if tag in self.VOID:
            if tag == "br" and self.block and not self.skip:
                self.block[1].append("<br>")
            return
        out = self.KEEP.get(tag)
        self.stack.append((tag, out, skipping))
        if skipping:
            self.skip += 1
        if self.skip or not out:
            return
        if out in self.BLOCKS:
            self._close_block()
            self.block = [out, []]
        elif out in ("ul", "ol"):
            self._close_block()
            self.out.append(f"<{out}>")
        else:
            # enlace o negrita fuera de un párrafo (p. ej. un botón): abre uno
            if self.block is None:
                self.block = ["p", []]
            if out == "a":
                href = (a.get("href") or "").strip()
                if re.match(r"(https?:|mailto:)", href) and "*|" not in href and "[UNIQID]" not in href:
                    self.block[1].append(f'<a href="{esc(href)}" rel="noopener">')
                else:
                    self.stack[-1] = (tag, None, skipping)
            else:
                self.block[1].append(f"<{out}>")

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        # cierra hasta la etiqueta correspondiente (el HTML de los correos no siempre está bien cerrado)
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                break
        else:
            return
        while len(self.stack) > i:
            t, out, skipping = self.stack.pop()
            if skipping:
                self.skip -= 1
                continue
            if self.skip or not out:
                continue
            if out in self.BLOCKS:
                self._close_block()
            elif out in ("ul", "ol"):
                self._close_block()
                self.out.append(f"</{out}>")
            elif self.block is not None:
                self.block[1].append(f"</{out}>")

    def handle_data(self, data):
        if self.skip:
            return
        text = re.sub(r"\s+", " ", EMOJI.sub("", data))
        if not text.strip() and not (self.block and self.block[1]):
            return
        if self.block is None:
            if not text.strip():
                return
            self.block = ["p", []]
        self.block[1].append(esc(text))

    def _img(self, a):
        src = (a.get("src") or "").strip()
        try:
            w = int(re.sub(r"\D", "", a.get("width") or "0") or 0)
        except ValueError:
            w = 0
        if not src.startswith("http") or (0 < w < 120) or "/icons/" in src or "spacer" in src:
            return
        self._close_block()
        self.images.append(src)
        self.out.append(("img", src, no_emoji(a.get("alt") or "")))

    def _close_block(self):
        if self.block is None:
            return
        tag, parts = self.block
        self.block = None
        inner = "".join(parts).strip()
        inner = re.sub(r"^(<br>\s*)+|(\s*<br>)+$", "", inner)
        text = re.sub(r"<[^>]+>", "", inner).strip()
        if not text or SKIP_TEXT.search(text):
            return
        self.out.append(f"<{tag}>{inner}</{tag}>")

    def result(self):
        self._close_block()
        # quita listas vacías
        res, i = [], 0
        while i < len(self.out):
            x = self.out[i]
            if x in ("<ul>", "<ol>") and i + 1 < len(self.out) and self.out[i + 1] == x.replace("<", "</"):
                i += 2
                continue
            res.append(x)
            i += 1
        return res


def save_image(url, dest):
    """Descarga una imagen y la guarda en WebP (máx. 1600 px). Devuelve (ancho, alto) o None."""
    from PIL import Image  # solo hace falta cuando hay imágenes nuevas
    try:
        im = Image.open(io.BytesIO(fetch(url)))
        im.load()
    except Exception as e:  # imagen rota o inaccesible: se omite
        print("  imagen omitida:", url, e)
        return None
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "transparency" in im.info else "RGB")
    im.thumbnail((1600, 1600))
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest, "WEBP", quality=80, method=6)
    return im.size


# ---------------------------------------------------------------- plantilla


def shell(lang, page, title, desc, crumbs, robots="index, follow"):
    """Devuelve (antes, después) del <main> tomando propiedades.html como plantilla."""
    src = (ROOT / lang / SHELL).read_text(encoding="utf-8")
    before, rest = src.split('<main id="main-content">', 1)
    after = rest.split("</main>", 1)[1]
    old_title = re.search(r"<title>\s*(.*?)\s*</title>", before, re.S).group(1)
    old_desc = re.search(r'name="description"\s+content="([^"]*)"', before).group(1)
    before = before.replace(old_title, esc(title)).replace(old_desc, esc(desc))
    before = before.replace(SHELL, page)
    before = re.sub(r"\s*<!-- BORRADOR[^>]*-->", "", before)
    before = re.sub(r'<meta name="robots" content="[^"]*">', f'<meta name="robots" content="{robots}">', before)
    items = ",\n".join(
        '    {\n      "@type": "ListItem",\n      "position": %d,\n      "name": %s,\n      "item": "%s"\n    }'
        % (i + 1, json.dumps(n, ensure_ascii=False), u) for i, (n, u) in enumerate(crumbs))
    before = re.sub(r'("itemListElement": \[).*?(\n  \])', lambda m: m.group(1) + "\n" + items + m.group(2),
                    before, count=1, flags=re.S)
    # en el menú queda marcada Newsletter como sección actual
    before = re.sub(r'\s*aria-current="page"', "", before)
    before = before.replace('href="newsletter.html"\n', 'href="newsletter.html"\n              aria-current="page"\n', 1)
    return before, after


def fmt_date(iso, lang):
    y, m, d = (int(x) for x in iso.split("-"))
    return T[lang]["date"].format(d=d, m=T[lang]["months"][m - 1], y=y)


def write(path, text):
    path.write_text(text, encoding="utf-8", newline="\n")


def build_issue(it, body, nl_lang):
    t = T[nl_lang]
    page = f"newsletter-{it['slug']}.html"
    crumbs = [(t["home"], f"{SITE}/{nl_lang}/index.html"),
              (t["back"], f"{SITE}/{nl_lang}/newsletter.html"),
              (it["title"], f"{SITE}/{nl_lang}/{page}")]
    before, after = shell(nl_lang, page, f"{it['title']} | AE", it["excerpt"] or t["desc"], crumbs)
    # esta página solo existe en un idioma: el selector lleva al listado de los otros
    for other in LANGS:
        if other != nl_lang:
            before = before.replace(f"../{other}/{page}", f"../{other}/newsletter.html")
    before = re.sub(r'\s*<link rel="alternate" hreflang="(?!%s")[^>]*>' % nl_lang, "", before)
    main = f"""<main id="main-content">

    <article class="services-editorial newsletter-issue">
      <div class="container--wide services-editorial__inner">
        <a class="back-link" href="newsletter.html">{esc(t['back'])}</a>

        <header class="services-editorial__heading newsletter-issue__heading">
          <span class="eyebrow"><time datetime="{it['date']}">{esc(fmt_date(it['date'], nl_lang))}</time></span>
          <h1>{esc(it['title'])}</h1>
        </header>

        <div class="newsletter-issue__body">
{body}
        </div>
      </div>
    </article>

  </main>"""
    write(ROOT / nl_lang / page, before + main + after)


def build_listing(items, nl_lang, subscribe):
    """nl_lang solo se usa para entradas antiguas sin idioma guardado."""
    for lang in LANGS:
        t = T[lang]
        crumbs = [(t["home"], f"{SITE}/{lang}/index.html"), (t["back"], f"{SITE}/{lang}/newsletter.html")]
        robots = "index, follow" if items else "noindex, follow"
        before, after = shell(lang, "newsletter.html", t["title"], t["desc"], crumbs, robots)
        cards = []
        for it in items:
            il = it.get("lang", nl_lang)
            href = f"newsletter-{it['slug']}.html" if lang == il else f"../{il}/newsletter-{it['slug']}.html"
            hl = "" if lang == il else f' hreflang="{il}"'
            note = t["only"][il]
            note = f' <span class="newsletter-card__lang">· {esc(note)}</span>' if note else ""
            excerpt = f"\n              <p class=\"newsletter-card__excerpt\">{esc(it['excerpt'])}</p>" if it["excerpt"] else ""
            cards.append(f"""          <article class="listing-card newsletter-card" data-reveal>
            <a class="listing-card__link" href="{href}"{hl}>
              <p><time datetime="{it['date']}">{esc(fmt_date(it['date'], lang))}</time>{note}</p>
              <h2>{esc(it['title'])}</h2>{excerpt}
              <span class="listing-card__cta">{esc(t['read'])}</span>
            </a>
          </article>""")
        listing = ('        <div class="listings">\n' + "\n\n".join(cards) + "\n        </div>") if cards else \
            f'        <p class="newsletter-empty">{esc(t["empty"])}</p>'
        btn = (f'\n          <a class="btn btn--primary" href="{esc(subscribe)}" rel="noopener">{esc(t["subscribe"])}</a>'
               if subscribe else "")
        main = f"""<main id="main-content">

    <section class="services-editorial newsletter-hub" id="newsletter">
      <div class="container--wide services-editorial__inner">
        <header class="services-editorial__heading" data-reveal>
          <span class="eyebrow">{esc(t['eyebrow'])}</span>
          <h1>{t['h1']}</h1>
          <p>{esc(t['intro'])}</p>{btn}
        </header>

{listing}
      </div>
    </section>

  </main>"""
        write(ROOT / lang / "newsletter.html", before + main + after)


# ---------------------------------------------------------------- principal


def parse_feed(raw):
    root = ET.fromstring(raw)
    for item in root.iter("item"):
        title = no_emoji(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        guid = (item.findtext("guid") or link or title).strip()
        pub = item.findtext("pubDate")
        dt = email.utils.parsedate_to_datetime(pub) if pub else None
        content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or \
            item.findtext("description") or ""
        if title and dt:
            yield {"guid": guid, "title": title, "link": link, "date": dt.date().isoformat(), "html": content}


def main():
    feed = os.environ.get("NEWSLETTER_FEED", "").strip()
    nl_lang = os.environ.get("NEWSLETTER_LANG", "es").strip() or "es"
    subscribe = os.environ.get("NEWSLETTER_SUBSCRIBE_URL", "").strip()
    if nl_lang not in LANGS:
        sys.exit(f"NEWSLETTER_LANG tiene que ser es, en o de (es '{nl_lang}')")

    items = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else []
    known = {it["guid"] for it in items}
    new = 0

    if feed:
        for e in parse_feed(fetch(feed)):
            if e["guid"] in known:
                continue
            slug = f"{e['date'][:7]}-{slugify(e['title'])}"
            if any(it["slug"] == slug for it in items):
                slug += "-" + hashlib.sha1(e["guid"].encode()).hexdigest()[:6]
            print("nueva:", e["title"])
            c = Cleaner()
            c.feed(e["html"])
            # el título ya sale en el h1 de la página: se quita si el correo lo repite
            same = lambda x: re.sub(r"<[^>]+>|\W", "", html.unescape(x)).lower() == re.sub(r"\W", "", e["title"]).lower()
            parts = [x for x in c.result() if not (isinstance(x, str) and x.startswith("<h") and same(x))]
            # las imágenes antes del primer texto son la cabecera del correo (el logo): fuera
            while parts and isinstance(parts[0], tuple):
                parts.pop(0)
            cover, body, n = None, [], 0
            for p in parts:
                if isinstance(p, tuple):
                    n += 1
                    rel = f"assets/images/newsletter/{slug}/{n:02d}.webp"
                    size = save_image(p[1], ROOT / rel)
                    if not size:
                        continue
                    if cover is None:
                        cover = {"src": rel, "w": size[0], "h": size[1]}
                    lazy = ' loading="lazy"' if len(body) > 2 else ""
                    alt = p[2].strip() or e["title"]  # Mailchimp suele dejar el alt vacío
                    body.append(f'<img src="../{rel}" alt="{esc(alt)}" width="{size[0]}" height="{size[1]}"{lazy}>')
                else:
                    body.append(p)
            text = " ".join(re.sub(r"<[^>]+>", " ", html.unescape(p)) for p in parts
                            if isinstance(p, str) and p.startswith("<p>"))
            text = re.sub(r"\s+", " ", text).strip()
            excerpt = text if len(text) <= 180 else text[:180].rsplit(" ", 1)[0] + "…"
            it = {"guid": e["guid"], "slug": slug, "title": e["title"], "date": e["date"],
                  "lang": nl_lang, "excerpt": excerpt, "cover": cover}
            build_issue(it, "\n".join("          " + b for b in body), nl_lang)
            items.append(it)
            known.add(e["guid"])
            new += 1
    else:
        print("Sin NEWSLETTER_FEED: solo se regenera el listado.")

    items.sort(key=lambda x: x["date"], reverse=True)
    DATA.parent.mkdir(exist_ok=True)
    write(DATA, json.dumps(items, ensure_ascii=False, indent=2) + "\n")
    build_listing(items, nl_lang, subscribe)
    update_sitemap(items, nl_lang)
    print(f"{new} nuevas, {len(items)} en total.")


def update_sitemap(items, nl_lang):
    """Rehace en sitemap.xml el bloque de la newsletter (entre sus dos comentarios)."""
    path = ROOT / "sitemap.xml"
    if not path.exists():
        return
    s = path.read_text(encoding="utf-8")
    s = re.sub(r"\n*  <!-- newsletter:inicio -->.*?<!-- newsletter:fin -->\n", "\n", s, flags=re.S)
    urls = []
    if items:  # sin números, el listado es noindex y no va al sitemap
        last = max(it["date"] for it in items)
        alts = "\n".join(f'    <xhtml:link rel="alternate" hreflang="{l}" href="{SITE}/{l}/newsletter.html" />' for l in LANGS)
        for l in LANGS:
            urls.append(f"""  <url>
    <loc>{SITE}/{l}/newsletter.html</loc>
{alts}
    <xhtml:link rel="alternate" hreflang="x-default" href="{SITE}/en/newsletter.html" />
    <lastmod>{last}</lastmod>
    <changefreq>weekly</changefreq>
    <priority>0.6</priority>
  </url>""")
        for it in items:
            urls.append(f"""  <url>
    <loc>{SITE}/{it.get("lang", nl_lang)}/newsletter-{it["slug"]}.html</loc>
    <lastmod>{it["date"]}</lastmod>
    <changefreq>yearly</changefreq>
    <priority>0.5</priority>
  </url>""")
    block = "  <!-- newsletter:inicio -->\n" + "\n\n".join(urls) + ("\n" if urls else "") + "  <!-- newsletter:fin -->\n"
    s = s.replace("</urlset>", block + "\n</urlset>", 1)
    path.write_text(s, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
