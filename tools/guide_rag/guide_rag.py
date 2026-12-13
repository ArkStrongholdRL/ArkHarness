"""Retrieval over the scraped Skland 序列I guides (docs/records/skland-guides-20261212/guides.json) plus the hand-written 运营摘记.md.

Standard library only. The guides are mostly structured (commander, per-stage season bonds, regular bonds, operators, a short
`operationIdea`), so the index is hybrid: structured filters (commander, bond, operator) plus BM25 over CJK bigrams and whole names.
Authors are deliberately not indexed or returned; only the public guide URL is kept.

  python guide_rag.py build GUIDES_JSON [NOTES_MD] OUT_INDEX_JSON
  python guide_rag.py search INDEX_JSON "query" [--bond 灵巧] [--commander 罗素] [--operator 塞雷娅] [-k 5]
"""
import collections
import json
import math
import re
import sys
from pathlib import Path

CJK = re.compile(r'[一-鿿]')
WORD = re.compile(r'[A-Za-z0-9_]+')
K1, B = 1.4, 0.72


def tokens(text, names=()):
    """CJK bigrams + unigrams, ascii words, and every known name as one extra token."""
    text = (text or '').lower()
    out = []
    for run in re.findall(r'[一-鿿]+', text):
        out += list(run)
        out += [run[i:i + 2] for i in range(len(run) - 1)]
    out += WORD.findall(text)
    out += [n.lower() for n in names if n]
    return out


def stage_view(s):
    return dict(r=[s.get('startRound'), s.get('endRound')], idea=(s.get('operationIdea') or '').strip(),
                season=[b['name'] for b in s.get('seasonBonds') or []],
                regular=[b['name'] for b in s.get('regularBonds') or []],
                ops=[dict(name=o.get('name'), skill=o.get('skillName'), module=o.get('moduleName'), merge=o.get('mergeLevel'))
                     for o in s.get('operators') or []],
                equip=[(e.get('name') if isinstance(e, dict) else str(e)) for e in s.get('equipment') or []][:12])


def build(guides_path, notes_path, out_path):
    raw = json.loads(Path(guides_path).read_text(encoding='utf-8'))
    docs = []
    for g in raw['guides']:
        stages = [stage_view(s) for s in g['stages']]
        if not stages:
            continue
        cmd = [dict(id=x.get('id'), name=x.get('name'), initiator=x.get('initiator')) for x in g.get('strategies') or []]
        st = g.get('stats') or {}
        names = set()
        for s in stages:
            names.update(s['season'] + s['regular'] + [o['name'] for o in s['ops'] if o['name']])
        names.update(c['name'] for c in cmd if c['name'])
        names.update(c['initiator'] for c in cmd if c['initiator'])
        text = ' '.join([g['title']] + [c['name'] or '' for c in cmd] + [s['idea'] for s in stages])
        docs.append(dict(kind='guide', id=g['guideId'], title=g['title'], url=g['url'], phase=g.get('phase'), version=g.get('gameVersion'),
                         published=(g.get('publishedAt') or '')[:10], likes=st.get('liked', 0), collected=st.get('collected', 0),
                         viewed=st.get('viewed', 0), commander=cmd, stages=stages, text=text, names=sorted(names)))
    if notes_path and Path(notes_path).exists():
        head, body = '', []
        for line in Path(notes_path).read_text(encoding='utf-8').splitlines():
            if line.startswith('## '):
                head = line[3:].strip()
            elif line.startswith('- '):
                body.append((head, line[2:].strip()))
        for i, (head, line) in enumerate(body):
            title = re.match(r'\*\*(.+?)\*\*', line)
            docs.append(dict(kind='note', id=f'note-{i}', title=title.group(1) if title else line[:20], section=head, url=None,
                             text=re.sub(r'\[[^\]]*\]\([^)]*\)', '', line), names=[head], commander=[], stages=[],
                             likes=0, collected=0, viewed=0))
    inv = collections.defaultdict(list)
    lens = []
    for i, d in enumerate(docs):
        tf = collections.Counter(tokens(d['title'] + ' ' + d['text'], d['names']))
        for t in d['names']:
            tf[t.lower()] += 2  # a name match counts more than a stray character pair
        lens.append(sum(tf.values()))
        for t, c in tf.items():
            inv[t].append((i, c))
    index = dict(source=raw.get('source'), collectedAt=raw.get('collectedAt'), docs=docs, lens=lens, avg=sum(lens) / len(lens),
                 inv={t: p for t, p in inv.items()})
    Path(out_path).write_text(json.dumps(index, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    return len(docs)


class Index:
    def __init__(self, path):
        d = json.loads(Path(path).read_text(encoding='utf-8'))
        self.docs, self.lens, self.avg, self.inv = d['docs'], d['lens'], d['avg'], d['inv']
        self.meta = dict(source=d.get('source'), collectedAt=d.get('collectedAt'), docs=len(self.docs))

    @staticmethod
    def _has(doc, field, value):
        v = value.lower()
        if field == 'bond':
            return any(v in b.lower() for s in doc['stages'] for b in s['season'] + s['regular'])
        if field == 'commander':
            return any(v in (c['name'] or '').lower() or v in (c['initiator'] or '').lower() or v == (c['id'] or '').lower()
                       for c in doc['commander'])
        if field == 'operator':
            return any(v in (o['name'] or '').lower() for s in doc['stages'] for o in s['ops'])
        return True

    def search(self, query, k=5, bond=None, commander=None, operator=None, kind=None):
        scores = collections.defaultdict(float)
        n = len(self.docs)
        for t, qtf in collections.Counter(tokens(query)).items():
            post = self.inv.get(t)
            if not post:
                continue
            idf = math.log(1 + (n - len(post) + 0.5) / (len(post) + 0.5))
            for i, c in post:
                scores[i] += idf * c * (K1 + 1) / (c + K1 * (1 - B + B * self.lens[i] / self.avg)) * (1 + 0.15 * min(qtf, 3))
        pool = scores.keys() if query.strip() else range(n)
        out = []
        for i in pool:
            d = self.docs[i]
            if kind and d['kind'] != kind:
                continue
            if any(val and not self._has(d, f, val) for f, val in (('bond', bond), ('commander', commander), ('operator', operator))):
                continue
            pop = math.log1p(d['likes'] * 3 + d['collected'] * 2 + d['viewed'] * 0.05)
            out.append((scores.get(i, 0.0) + 0.25 * pop, i))
        out.sort(reverse=True)
        return [self.docs[i] | dict(score=round(s, 3)) for s, i in out[:k]]

    def get(self, doc_id):
        return next((d for d in self.docs if d['id'] == doc_id), None)

    def bond_lineups(self, bond, top=8):
        """Final-stage statistics over guides whose final stage has `bond` as a season (core) bond."""
        hits = []
        for d in self.docs:
            if d['kind'] != 'guide' or not d['stages']:
                continue
            f = max(d['stages'], key=lambda s: (s['r'][1] or 0, s['r'][0] or 0))
            if any(bond.lower() in b.lower() for b in f['season']):
                hits.append((d, f))
        if not hits:
            return dict(bond=bond, guides=0)
        reg, ops, cmds = collections.Counter(), collections.Counter(), collections.Counter()
        for d, f in hits:
            reg.update(set(f['regular']))
            ops.update({o['name'] for o in f['ops'] if o['name']})
            cmds.update(c['name'] for c in d['commander'] if c['name'])
        n = len(hits)
        best = sorted(hits, key=lambda h: -(h[0]['likes'] * 3 + h[0]['collected'] * 2 + h[0]['viewed'] * 0.05))[:3]
        return dict(bond=bond, guides=n,
                    regularBonds=[(b, round(c / n, 2)) for b, c in reg.most_common(top)],
                    operators=[(o, round(c / n, 2)) for o, c in ops.most_common(top * 2)],
                    commanders=cmds.most_common(top),
                    examples=[dict(title=d['title'], url=d['url'], idea=f['idea'], likes=d['likes']) for d, f in best])


def stage_index(stages, round_no):
    def distance(stage):
        start, end = stage["r"]
        if not start and not end:
            return float("inf")
        return max((start or round_no) - round_no, round_no - (end or round_no), 0)

    return min(range(len(stages)), key=lambda i: distance(stages[i]))


def render(doc, brief=True, round_no=None):
    if doc['kind'] == 'note':
        return f"[摘记·{doc.get('section')}] {doc['text']}"
    cmd = '/'.join(c['name'] for c in doc['commander'] if c['name']) or '未标注指挥官'
    head = f"《{doc['title']}》 指挥官:{cmd} 赞{doc['likes']}/藏{doc['collected']} {doc['url']}"
    lines = [head]
    stages = doc['stages'] if not brief else doc['stages'][-2:]
    if round_no and doc['stages']:
        i = stage_index(doc['stages'], round_no)
        stages = doc['stages'][i:i + 2]
    for s in stages:
        r = 'R' + '-'.join(str(x) for x in s['r'] if x is not None) if any(s['r']) else '总览'
        ops = '、'.join(o['name'] + (f"({o['skill']})" if o.get('skill') else '') for o in s['ops'] if o['name'])
        lines.append(f"  {r} 主盟约:{'、'.join(s['season']) or '无'} 副盟约:{'、'.join(s['regular']) or '无'} 干员:{ops}"
                     + (f" 思路:{s['idea']}" if s['idea'] else ''))
    return '\n'.join(lines)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'build':
        a = sys.argv[2:]
        print('docs', build(a[0], a[1] if len(a) == 3 else None, a[-1]))
    elif len(sys.argv) > 2 and sys.argv[1] == 'search':
        ix, q, rest = Index(sys.argv[2]), sys.argv[3], sys.argv[4:]
        opt = {rest[i].lstrip('-'): rest[i + 1] for i in range(0, len(rest) - 1, 2)}
        for d in ix.search(q, int(opt.get('k', 5)), opt.get('bond'), opt.get('commander'), opt.get('operator')):
            print(d['score'], render(d))
    else:
        print(__doc__)
