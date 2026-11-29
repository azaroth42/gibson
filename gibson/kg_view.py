"""Build a self-contained HTML viewer for an episode's knowledge-graph annotation.

The page embeds the graph (and, optionally, the transcript lines that facts cite), so it opens from
disk with no server. Output that embeds transcript text should stay outside the repo.

Usage:
  python -m gibson.kg_view EPISODE.ttl [MORE.ttl ...] [--transcript transcript.jsonl] -o viewer.html [--open]

Example (Spout Lore S01E04):
  E=~/Development/home/gibson_corpus
  python -m gibson.kg_view $E/annotations/spoutlore_s01e04/export/s01e04.ttl \\
      $E/annotations/spoutlore_s01e04/export/s01e04.utterances.ttl \\
      --transcript $E/episodes/spoutlore_s01e04/transcript.jsonl \\
      -o $E/annotations/spoutlore_s01e04/export/s01e04.viewer.html --open
"""
import argparse, json, os, re, webbrowser
from pathlib import Path

from rdflib import RDF, RDFS, BNode, Graph, Literal, URIRef

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = 'http://example.org/pbta-kg/schema#'
CLASSES_RDF = ROOT / 'ontology' / 'pbta-kg.classes.rdf'
TEMPLATE = Path(__file__).with_name('kg_view.html')

# first matching superclass decides the viewer category (order matters: Group before Agent, etc.)
CATEGORIES = [
    ('Utterance', 'utterance'), ('Assertion', 'assertion'), ('Action', 'mechanics'), ('Roll', 'mechanics'),
    ('RealWorldModification', 'mechanics'), ('RealWorldNumericState', 'mechanics'), ('GameActivity', 'session'),
    ('State', 'state'), ('Event', 'event'), ('Period', 'event'), ('Group', 'group'), ('Set', 'group'),
    ('Place', 'place'), ('Object', 'object'), ('Agent', 'agent'), ('Rule', 'rule'), ('Concept', 'concept'),
    ('Content', 'aux'), ('Timespan', 'aux'),
]


def load_ontology():
    onto = Graph()
    onto.parse(CLASSES_RDF, format='xml')
    supers = {}
    def closure(c):
        if c not in supers:
            supers[c] = set()
            for p in onto.objects(c, RDFS.subClassOf):
                supers[c] |= {p} | closure(p)
        return supers[c]
    return closure


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('ttl', nargs='+', help='Turtle files (annotation, generated utterances, ...)')
    ap.add_argument('--transcript', help='transcript.jsonl ({start, end, speaker, text} per line)')
    ap.add_argument('-o', '--out', required=True)
    ap.add_argument('--title')
    ap.add_argument('--open', action='store_true', help='open the result in the default browser')
    args = ap.parse_args()

    closure = load_ontology()
    g = Graph(bind_namespaces='core')
    segment_of = {}
    for path in args.ttl:
        text = Path(path).expanduser().read_text()
        g.parse(data=text, format='turtle')
        seg = Path(path).stem.split('.')[-1] if '.' in Path(path).stem else 'main'
        for line in text.splitlines():
            m = re.match(r'# SEGMENT: (\w+)', line)
            if m: seg = m.group(1)
            m = re.match(r'^([A-Za-z_]\w*:\S+)', line)
            if m and not line.startswith('@'): segment_of.setdefault(m.group(1), seg)

    namespaces = sorted(((p, str(ns)) for p, ns in g.namespaces() if p not in ('xml', 'owl')),
                        key=lambda kv: -len(kv[1]))
    def compact(iri):
        s = str(iri)
        for p, ns in namespaces:
            if s.startswith(ns): return (f'{p}:' if p else '') + s[len(ns):]
        return s

    def category(types):
        sup = set()
        for t in types: sup |= {t} | closure(t)
        for local, cat in CATEGORIES:
            if URIRef(SCHEMA + local) in sup: return cat
        return 'other'
    def frame(types):
        sup = set()
        for t in types: sup |= {t} | closure(t)
        if URIRef(SCHEMA + 'FictionalEntity') in sup: return 'fiction'
        if URIRef(SCHEMA + 'RealWorldEntity') in sup: return 'real'
        return ''

    def value(o, depth=0):
        if isinstance(o, BNode) and depth < 4:
            return {'bn': describe(o, depth + 1)}
        if isinstance(o, (URIRef, BNode)): return {'ref': compact(o)}
        dt = compact(o.datatype) if isinstance(o, Literal) and o.datatype else ''
        return {'lit': str(o), 'dt': dt}

    def describe(n, depth=0):
        types = list(g.objects(n, RDF.type))
        props = []
        for p, o in sorted(g.predicate_objects(n), key=lambda po: str(po[0])):
            if p == RDF.type: continue
            props.append([compact(p), value(o, depth)])
        return {'types': [compact(t) for t in types], 'cat': category(types), 'props': props}

    # transcript lines for utterance nodes (matched on the Timespan start, to the second)
    lines = []
    if args.transcript:
        lines = [json.loads(l) for l in open(Path(args.transcript).expanduser())]
    def utterance_line(n):
        ts = g.value(n, URIRef(SCHEMA + 'timespan'))
        start = g.value(ts, URIRef(SCHEMA + 'earliest_start')) if ts is not None else None
        if start is None or not lines: return None
        t = start.toPython(); secs = t.hour * 3600 + t.minute * 60 + t.second
        best = min(lines, key=lambda l: (abs(int(l['start']) - secs), l['start']))
        return {'start': best['start'], 'end': best['end'], 'speaker': best['speaker'], 'text': best['text']} \
            if abs(best['start'] - secs) <= 3 else {'start': secs}

    nodes = {}
    for s in {s for s in g.subjects() if isinstance(s, URIRef)}:
        d = describe(s)
        cid = compact(s)
        d['id'] = cid
        d['frame'] = frame(list(g.objects(s, RDF.type)))
        d['seg'] = segment_of.get(cid, '')
        names = [(g.value(nm, URIRef(SCHEMA + 'content')), g.value(nm, URIRef(SCHEMA + 'classified_as')))
                 for nm in g.objects(s, URIRef(SCHEMA + 'name'))]
        primary = [str(c) for c, k in names if k is not None and str(k).endswith('/PrimaryName')]
        label = primary[0] if primary else (str(names[0][0]) if names and names[0][0] else None)
        if label is None:
            local = re.sub(r'^[a-z]+:', '', cid)
            label = re.sub(r'^(e|s|as|sc|a|r|m|q)_', '', local).replace('_', ' ') if '_' in local else local
        d['label'] = label
        if d['cat'] == 'utterance':
            d['utt'] = utterance_line(s)
            if d['utt'] and d['utt'].get('text'):
                words = d['utt']['text'].split()
                d['label'] = f"{label}: " + ' '.join(words[:6]) + ('…' if len(words) > 6 else '')
        nodes[cid] = d

    # story time: earliest source utterance, following established_by through actions/assertions
    EST = 'established_by'
    memo = {}
    def when(cid, stack=()):
        if cid in memo: return memo[cid]
        n = nodes.get(cid)
        if n is None or cid in stack: return None
        if n.get('utt') and n['utt'].get('start') is not None:
            memo[cid] = n['utt']['start']; return memo[cid]
        times = [when(v['ref'], stack + (cid,)) for p, v in n['props'] if p == EST and 'ref' in v]
        times = [t for t in times if t is not None]
        memo[cid] = min(times) if times else None
        return memo[cid]
    for cid, n in nodes.items(): n['t'] = when(cid)

    payload = {'title': args.title or Path(args.ttl[0]).stem, 'nodes': list(nodes.values()),
               'prefixes': {p: ns for p, ns in namespaces}}
    html = TEMPLATE.read_text().replace('/*__KG_DATA__*/null', json.dumps(payload, ensure_ascii=False).replace('</', '<\\/'))
    out = Path(args.out).expanduser()
    out.write_text(html)
    print(f'{len(nodes)} nodes, {len(g)} triples -> {out}')
    if args.open: webbrowser.open(out.resolve().as_uri())


if __name__ == '__main__':
    main()
