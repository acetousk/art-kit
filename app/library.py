"""Library app backend. No GTK here, so it can be tested alone.

handle(uri) -> (status, mime, bytes). Paths come from the root dir:
  ROOT/Library (read-only), ROOT/Art (kid's files), ROOT/.cache/library.
"""
import datetime, hashlib, html, json, os, random, re, shutil, sqlite3, subprocess, threading
from urllib.parse import urlsplit, parse_qs, unquote, quote

APP = os.path.dirname(os.path.abspath(__file__))
IMG = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
MIME = {'.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.png': 'image/png',
        '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp',
        '.svg': 'image/svg+xml', '.txt': 'text/plain; charset=utf-8'}
LESSON = re.compile(r'^(\d{3}) (.+)$')
# Shelf names a kid understands. The folder names do not change.
LABELS = {'Revoy': "David Revoy's Studio"}
try:
    from PIL import Image, ImageOps  # python3-pillow: small thumbnails save memory on 2 GB
except ImportError:
    Image = None
try:
    import pypdfium2  # PDF first pages (From Family)
except ImportError:
    pypdfium2 = None
PDFIUM = threading.Lock()  # PDFium is not thread-safe: desktop.py shares this lock with the book download


def plain(md):
    """Markdown -> plain text for search snippets."""
    md = re.sub(r'(^|\n)\s*(#+|[-*]|\d+\.)\s+', ' ', md)
    return re.sub(r'\s+', ' ', re.sub(r'\*\*|__|`|^#+|\[|\]\([^)]*\)', '', md))


def short_name(path):
    """'Alphonse-Mucha_Zodiaque-La-Plume_111986.jpg' -> 'zodiaque-la-plume-111986.jpg' (the ID: two works can share a title)"""
    stem, ext = os.path.splitext(os.path.basename(path))
    parts, tag = stem.split('_'), '-' + hashlib.sha1(path.encode()).hexdigest()[:6]  # no ID: a tag from the path
    if len(parts) == 3 and parts[2].isdigit() and '/Inspiration/' in path:  # a catalog image only
        stem, tag = parts[1], '-' + re.sub(r'\W', '', parts[2])
    if re.match(r'page-\d+$', stem):  # a book page: add the book name
        stem = '-'.join(os.path.basename(os.path.dirname(path)).split('-')[:2]) + '-' + stem
    words = re.findall(r'[a-z0-9]+', stem.lower())
    return '-'.join(words[:4] if len(words) > 4 else words)[:40] + tag + ext.lower()


def parse_read(line):
    """'**Read:** A, PDF pages 3–4; B, section X' -> [(source, [3, 4]), ('B, section X', [])]"""
    out = []
    for seg in line.split('**Read:**', 1)[-1].split(';'):
        seg = seg.strip()
        m = re.match(r'^(.*?),?\s*PDF pages?\s+(.*)$', seg)
        if not m:
            if seg:
                out.append((seg, []))
            continue
        pages = []
        for a, b in re.findall(r'(\d+)(?:\s*(?:[–-]|to)\s*(\d+))?', re.sub(r'\([^)]*\)', '', m.group(2))):
            pages += range(int(a), int(b or a) + 1)
        out.append((m.group(1).strip(), pages))
    return out


class Library:
    def __init__(self, root, launch=None):
        self.lib = os.path.join(root, 'Library')
        self.art = os.path.join(root, 'Art')
        self.cache = os.path.join(root, '.cache', 'library')
        self.launch = launch or (lambda argv: subprocess.Popen(argv))
        with open(os.path.join(APP, 'books-map.json'), encoding='utf-8') as f:
            self.books = json.load(f)
        self.deck = []

    # ---------- helpers ----------
    def url(self, path):
        """library:// URL for a file under Library or the cache."""
        for base, host in ((self.lib, 'lib'), (self.cache, 'cache'), (self.art, 'art')):
            if path.startswith(base + os.sep):
                return 'library://%s/%s' % (host, quote(os.path.relpath(path, base)))
        raise ValueError(path)

    def inside(self, rel, base=None):
        base = base or self.lib
        p = os.path.realpath(os.path.join(base, rel))
        if not p.startswith(os.path.realpath(base) + os.sep):
            raise ValueError('outside library')
        return p

    def done(self):
        try:
            with open(os.path.join(self.art, '.library-log'), encoding='utf-8') as f:
                return {l.rstrip('\n').split('\t', 1)[1] for l in f if '\t' in l}
        except FileNotFoundError:
            return set()

    def credits(self):
        c = {}
        try:
            with open(os.path.join(self.lib, 'Inspiration', 'CREDITS.txt'), encoding='utf-8') as f:
                for l in f:
                    p = l.rstrip('\n').split('|')
                    if len(p) == 4 and not l.startswith('#'):
                        c[(p[0], p[1])] = p[3].replace(', CC0', '').replace(' / ', ' · ')
        except FileNotFoundError:
            pass
        return c

    def images(self, coll):
        d = os.path.join(self.lib, 'Inspiration', coll)
        return sorted(f for f in os.listdir(d) if f.lower().endswith(IMG))

    def image(self, coll, f, credits=None):
        credits = self.credits() if credits is None else credits
        p = os.path.join(self.lib, 'Inspiration', coll, f)
        return {'coll': coll, 'file': f, 'url': self.url(p), 'rel': os.path.relpath(p, self.lib), 'thumb': self.thumb_url(p),
                'credit': credits.get((coll, f), '')}

    def thumb_url(self, p):
        return self.url(p).replace('library://lib/', 'library://thumb/', 1).replace('library://art/', 'library://thumb/art/', 1)

    def thumb(self, rel, px=400):
        """A 400 px JPEG (a PDF: its first page, px long side) in ~/.cache/library/thumbs, made on first use. No Pillow: the original."""
        src = self.inside(rel[4:], self.art) if rel.startswith('art/') else self.inside(rel)  # art/: My picks
        pdf = src.lower().endswith('.pdf')
        if Image is None and not pdf:
            return src
        st = os.stat(src)  # a new or changed file gets a new key
        t = os.path.join(self.cache, 'thumbs', hashlib.sha1(('%s|%d|%d|%d|%d' % (rel, px, st.st_ino, st.st_size, st.st_mtime_ns))
                         .encode()).hexdigest() + ('.png' if pdf else '.jpg'))
        if not os.path.exists(t):
            os.makedirs(os.path.dirname(t), exist_ok=True)
            if pdf:
                tmp = t[:-4] + '-tmp'  # only a good page goes in the cache
                try:  # the first page, px on the long side
                    with PDFIUM:
                        doc = pypdfium2.PdfDocument(src)
                        doc[0].render(scale=px / max(doc[0].get_size())).to_pil().save(tmp + '.png', 'PNG')
                        doc.close()
                except Exception:
                    if os.path.exists(tmp + '.png'):
                        os.remove(tmp + '.png')
                    raise ValueError('cannot show this PDF')
                os.replace(tmp + '.png', t)
                return t
            with Image.open(src) as im:
                im.draft('RGB', (400, 400))  # JPEG: decode small, uses less memory
                im.thumbnail((400, 400))  # shrink first: less memory
                im = ImageOps.exif_transpose(im)  # a phone photo: upright
                if im.mode in ('RGBA', 'LA') or 'transparency' in im.info:
                    rgba = im.convert('RGBA')
                    bg = Image.new('RGB', rgba.size, (239, 232, 216))  # match #efe8d8 mat
                    bg.paste(rgba, mask=rgba.getchannel('A'))
                    im = bg
                else:
                    im = im.convert('RGB')
                im.save(t + '.tmp', 'JPEG', quality=82)
            os.replace(t + '.tmp', t)
        return t

    # ---------- tutorials ----------
    def topics(self):
        t, done = os.path.join(self.lib, 'Tutorials'), self.done()
        out = []
        order = ['Drawing', 'Painting', 'Nature and Landscapes', 'Anime and Storybook',
                 'Revoy', 'Design', 'Lettering', 'Interior Design', '3D Drawing']
        key = lambda n: (order.index(n) if n in order else len(order), n)
        for name in sorted(os.listdir(t), key=key) if os.path.isdir(t) else []:
            ls = self.lessons(name, done)
            if ls:
                out.append({'name': name, 'label': LABELS.get(name, name), 'count': len(ls), 'done': sum(l['done'] for l in ls)})
        return out

    def lessons(self, topic, done=None):
        done = self.done() if done is None else done
        d = os.path.join(self.lib, 'Tutorials', topic)
        out = []
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            m = LESSON.match(name)
            if m and os.path.isfile(os.path.join(d, name, 'README.md')):
                out.append({'dir': name, 'num': m.group(1), 'title': m.group(2),
                            'done': '%s/%s' % (topic, name) in done})
        return out

    def page(self, book, n):
        p = os.path.join(self.lib, 'Books', book, 'page-%03d.png' % n)
        return {'book': book, 'page': n, 'url': self.url(p) if os.path.exists(p) else '',
                'rel': os.path.relpath(p, self.lib)}

    def lesson(self, topic, dir):
        import markdown
        text = open(os.path.join(self.inside(os.path.join('Tutorials', topic, dir)), 'README.md'), encoding='utf-8').read()
        pages, other, head, body = [], [], {}, []
        text, _, source = text.partition('\n---\nSource:')
        for line in text.splitlines():
            m = re.match(r'\*\*(You make|Builds on|Time|Read):\*\*\s*(.*?)\s*$', line)
            if m:
                head[m.group(1)] = m.group(2)
            else:  # drop "(Norton, PDF 20)": the Source line names the book
                body.append(re.sub(r'\s*\([^()]*\bPDF (pages? )?\d[^()]*\)', '', line))
            if line.startswith('**Read:**'):
                for src, nums in parse_read(line):
                    if not nums:
                        other.append(src)
                    elif src in self.books:
                        pages += [dict(self.page(self.books[src], n), source=src) for n in nums]
                    else:
                        other.append(src + ' (book not found)')
        ls = self.lessons(topic)
        i = [l['dir'] for l in ls].index(dir)
        nums = re.findall(r'\d{3}', head.get('Builds on', ''))  # the last one is the one just before
        first = next(({'dir': l['dir'], 'title': l['title']} for l in ls if nums and l['num'] == max(nums)), None)
        make_raw = head.get('You make', '')
        make = re.sub(r'~/Art/([^/]+)/([^/\s]+\.\w+)', r'<b>\2</b> in your \1 folder', html.escape(make_raw))
        m_kra = re.search(r'~/Art/([^/\n]+/[^/\s]+\.kra)\b', make_raw)
        make_rel = m_kra.group(1) if m_kra else ''
        make_exists = bool(make_rel and os.path.isfile(os.path.join(self.art, make_rel)))
        html_ = re.sub(r'You should see:?\s*', '<span class="see">✓ You should see: </span>', markdown.markdown('\n'.join(body)))
        return {'topic': topic, 'label': LABELS.get(topic, topic), 'dir': dir, 'title': ls[i]['title'], 'num': ls[i]['num'],
                'done': ls[i]['done'], 'html': html_, 'pages': pages, 'other': other,
                'make': make, 'make_rel': make_rel, 'make_exists': make_exists, 'time': head.get('Time', ''), 'first': first,
                'builds': head.get('Builds on', '') if len(nums) > 1 else '',  # more than one: show them all
                'source': '; '.join(x for x in (head.get('Read', ''), source.strip()) if x),
                'prev': ls[i - 1]['dir'] if i > 0 else '', 'next': ls[i + 1]['dir'] if i + 1 < len(ls) else ''}

    def start_lesson(self, rel):
        """Create ~/Art/<rel> from blank.kra if missing, then open it in Krita (zero manual path typing)."""
        if not rel or not rel.lower().endswith('.kra'):
            raise ValueError('not a Krita lesson file')
        dst = self.inside(rel, self.art)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst):
            tpl = next((t for t in ('/opt/art-kit/dock/blank.kra',
                                    '/usr/share/krita/templates/texture/.source/Texture2048x20488bitsrgb.kra')
                        if os.path.isfile(t)), None)
            if tpl:
                tmp = dst + '.tmp'
                shutil.copyfile(tpl, tmp)
                os.chmod(tmp, 0o644)
                os.replace(tmp, dst)
        self.launch(['krita', dst] if os.path.exists(dst) else ['krita'])
        return {'ok': True, 'name': os.path.basename(dst)}

    def mark_done(self, topic, dir):
        os.makedirs(self.art, exist_ok=True)
        with open(os.path.join(self.art, '.library-log'), 'a', encoding='utf-8') as f:
            f.write('%s\t%s/%s\n' % (datetime.datetime.now().isoformat(timespec='seconds'), topic, dir))
        return {'ok': True}

    def book_page(self, book, n):
        r = self.page(book, n)
        r['prev'] = n - 1 if self.page(book, n - 1)['url'] else 0
        r['next'] = n + 1 if self.page(book, n + 1)['url'] else 0
        return r

    # ---------- inspire ----------
    def collections(self):
        d = os.path.join(self.lib, 'Inspiration')
        return [{'name': c, 'count': len(self.images(c)),
                 'cover': next((self.thumb_url(os.path.join(d, c, f)) for f in self.images(c)), '')} for c in sorted(os.listdir(d))
                if os.path.isdir(os.path.join(d, c))] if os.path.isdir(d) else []

    def lucky(self):
        if not self.deck:  # no repeats until all are seen
            self.deck = [(c['name'], f) for c in self.collections() for f in self.images(c['name'])]
            random.shuffle(self.deck)
        if not self.deck:
            return {}
        return self.image(*self.deck.pop())

    def save(self, rel):
        src = self.inside(rel)
        dst = os.path.join(self.art, 'Favorites')
        os.makedirs(dst, exist_ok=True)
        shutil.copy2(src, os.path.join(dst, os.path.basename(src)))
        return {'ok': True}

    def picks(self):
        d = os.path.join(self.art, 'Favorites')
        return [{'url': self.url(os.path.join(d, f)), 'thumb': self.thumb_url(os.path.join(d, f)), 'name': f, 'rel': f, 'art': 1}
                for f in sorted(os.listdir(d)) if f.lower().endswith(IMG)] if os.path.isdir(d) else []

    def krita(self, rel, art=False):
        """Copy the picture to ~/Art/Inspire with a short name, so she can save it. Then open the copy."""
        src = self.inside(rel, os.path.join(self.art, 'Favorites') if art else None)
        dst = os.path.join(self.art, 'Inspire', short_name(src))
        if '/From Family/' in src:  # a new photo with the same name gets a new copy; the old copy keeps her changes
            st, (stem, ext) = os.stat(src), os.path.splitext(dst)
            dst = stem + '-' + hashlib.sha1(b'%d|%d' % (st.st_mtime_ns, st.st_size)).hexdigest()[:12] + ext
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst):  # keep her changes if she opened it before
            shutil.copyfile(src, dst + '.tmp')  # a full disk leaves only the .tmp, so a retry copies again
            os.chmod(dst + '.tmp', 0o644)
            os.replace(dst + '.tmp', dst)
        self.launch(['krita', dst])
        return {'ok': True, 'name': os.path.basename(dst)}

    # ---------- family + note ----------
    def family(self):
        d = os.path.join(self.lib, 'From Family')
        out = []
        for f in sorted(os.path.relpath(os.path.join(r, n), d) for r, _, ns in os.walk(d) for n in ns):  # also subfolders
            p, ext = os.path.join(d, f), os.path.splitext(f)[1].lower()
            if ext in IMG:
                out.append({'name': f, 'kind': 'image', 'url': self.url(p), 'thumb': self.thumb_url(p), 'rel': os.path.relpath(p, self.lib)})
            elif ext == '.txt':
                out.append({'name': f, 'kind': 'text', 'text': open(p, errors='replace', encoding='utf-8').read()})
            elif ext == '.pdf':  # the first page, made when the picture shows
                out.append({'name': f, 'kind': 'image', 'url': self.thumb_url(p) + '?big=1', 'thumb': self.thumb_url(p)})
        return out

    def note(self, text):
        d = os.path.join(self.art, 'Notes')
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, datetime.datetime.now().strftime('%Y-%m-%d-%H%M%S') + '.txt')
        while os.path.exists(p):  # two notes in one second: two files
            p = p[:-4] + '-1.txt'
        with open(p, 'x', encoding='utf-8') as f:
            f.write(text.rstrip() + '\n')
        self.draft('')  # saved: the draft is empty again
        return {'ok': True, 'file': os.path.basename(p)}

    def draft(self, text=None):
        """The note she has not saved yet. It stays when she leaves Notes or the app closes."""
        p = os.path.join(self.art, 'Notes', '.draft')
        if text is None:
            return {'text': open(p, errors='replace', encoding='utf-8').read() if os.path.exists(p) else ''}
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + '.tmp', 'w', encoding='utf-8') as f:  # a failed write keeps the last draft
            f.write(text)
        os.replace(p + '.tmp', p)
        return {'ok': True}

    def notes(self):
        """Her notes, newest first."""
        d = os.path.join(self.art, 'Notes')
        out = []
        for f in sorted(os.listdir(d), reverse=True) if os.path.isdir(d) else []:
            if f.endswith('.txt'):
                try:
                    when = datetime.datetime.strptime(f[:15], '%Y-%m-%d-%H%M').strftime('%a %d %b %Y, %H:%M')
                except ValueError:
                    when = f[:-4]
                out.append({'when': when, 'file': f, 'text': open(os.path.join(d, f), errors='replace', encoding='utf-8').read()})
        return out

    def delete_note(self, f):
        """Move the note to Notes/Deleted (the backup keeps it, a parent can bring it back)."""
        d = os.path.join(self.art, 'Notes')
        p = self.inside(f, d)
        os.makedirs(os.path.join(d, 'Deleted'), exist_ok=True)
        dst = os.path.join(d, 'Deleted', os.path.basename(p))
        while os.path.exists(dst):  # never replace an older deleted note
            dst = dst[:-4] + '-1.txt'
        os.replace(p, dst)
        return {'ok': True}

    # ---------- search ----------
    def search(self, q):
        words = re.findall(r'\w+', q)
        db = os.path.join(self.lib, 'index.sqlite')
        if not words or not os.path.exists(db):
            return {'lessons': [], 'pages': [], 'images': []}
        fts = ' '.join('"%s"*' % w for w in words)
        con = sqlite3.connect('file:%s?mode=ro' % quote(db), uri=True)
        out = {'lessons': [], 'pages': [], 'images': []}
        credits = self.credits()
        whole = [re.compile(r'\b%s\b' % re.escape(w), re.I) for w in words]
        rows = con.execute("SELECT kind, title, ref, snippet(docs, 3, char(1), char(2), '…', 14), body FROM docs "
                           "WHERE docs MATCH ? ORDER BY rank LIMIT 200", (fts,)).fetchall()
        # Title with the whole word first, then the whole word in the text, then "cat" in "catch".
        rows.sort(key=lambda x: 0 if all(w.search(x[1]) for w in whole) else 1 if all(w.search(x[4]) for w in whole) else 2)
        for kind, title, ref, snip, _ in rows:
            snip = html.escape(plain(snip)).replace('\x01', '<b>').replace('\x02', '</b>')
            a, b = ref.split('/', 1)
            r = {'title': title, 'snippet': snip}
            if kind == 'lesson':
                r.update(topic=a, dir=b, title=LABELS.get(a, a) + ' · ' + b)
            elif kind == 'page':
                r.update(book=a, page=int(b))
            else:
                r.update(self.image(a, b, credits))
            if len(out[kind + 's']) < 30:
                out[kind + 's'].append(r)
        con.close()
        return out

    # ---------- dispatcher ----------
    def handle(self, uri):
        u = urlsplit(uri)
        host, path = u.netloc.lower(), unquote(u.path).lstrip('/')
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if host == 'ui':
                p = self.inside(path or 'index.html', os.path.join(APP, 'ui'))
            elif host == 'lib':
                p = self.inside(path)
            elif host == 'cache':
                p = self.inside(path, self.cache)
            elif host == 'thumb':
                p = self.thumb(path, 1600 if 'big' in q else 400)  # big: the viewer (a PDF page)
            elif host == 'art':  # her own pictures (My picks)
                p = self.inside(path, self.art)
            elif host == 'api':
                f = {'topics': lambda: self.topics(),
                     'lessons': lambda: self.lessons(q['topic']),
                     'lesson': lambda: self.lesson(q['topic'], q['dir']),
                     'start_lesson': lambda: self.start_lesson(q['rel']),
                     'done': lambda: self.mark_done(q['topic'], q['dir']),
                     'page': lambda: self.book_page(q['book'], int(q['page'])),
                     'collections': lambda: self.collections(),
                     'collection': lambda: [self.image(q['name'], f) for f in self.images(q['name'])],
                     'lucky': lambda: self.lucky(),
                     'save': lambda: self.save(q['rel']),
                     'krita': lambda: self.krita(q['rel'], q.get('art')),
                     'picks': lambda: self.picks(),
                     'delnote': lambda: self.delete_note(q['file']),
                     'draft': lambda: self.draft(q.get('text', '')) if 'set' in q else self.draft(),
                     'family': lambda: self.family(),
                     'note': lambda: self.note(q['text']),
                     'notes': lambda: self.notes(),
                     'search': lambda: self.search(q.get('q', ''))}[path]
                return 200, 'application/json', json.dumps(f()).encode()
            else:
                raise ValueError('bad host')
            with open(p, 'rb') as fh:
                return 200, MIME.get(os.path.splitext(p)[1].lower(), 'application/octet-stream'), fh.read()
        except Exception as e:  # show the error in the UI, never crash the app
            return 404, 'application/json', json.dumps({'error': str(e)}).encode()
