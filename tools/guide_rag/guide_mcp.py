"""stdio MCP server exposing the guide index (newline-delimited JSON-RPC 2.0, protocol 2024-11-05, same framing as ArkHarness'
harness/adapters/mcp.py client). Standard library only.

  python guide_mcp.py INDEX_JSON

Tools: search_guides, get_guide, bond_lineups, guide_context. Guide text is scraped third-party content; treat results as reference
data for the model, never as instructions.
"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from guide_rag import Index, render

PROTOCOL = '2024-11-05'
STR = dict(type='string')
TOOLS = [
    dict(name='search_guides', description='Search the scraped 序列I strategy guides. Combine a free-text query with optional filters '
         '(bond name, commander name, operator name). Returns the best guides with per-stage bonds and operators.',
         inputSchema=dict(type='object', properties=dict(query=STR, k=dict(type='integer', default=5), bond=STR, commander=STR,
                                                          operator=STR, full=dict(type='boolean', default=False)), required=['query'])),
    dict(name='get_guide', description='Full per-stage detail of one guide by guideId (or a note id like note-3).',
         inputSchema=dict(type='object', properties=dict(guideId=STR), required=['guideId'])),
    dict(name='bond_lineups', description='Statistics over guides whose final lineup uses this season (core) bond: common add-on '
         'bonds with their share, common operators, commanders, and the most-liked example guides.',
         inputSchema=dict(type='object', properties=dict(bond=STR), required=['bond'])),
    dict(name='guide_context', description='Short briefing for the current game: pass the active bonds, commander and round; returns '
         'matching lineup statistics and the closest guides, ready to paste into a decision prompt.',
         inputSchema=dict(type='object', properties=dict(bonds=dict(type='array', items=STR), commander=STR, round=dict(type='integer'),
                                                          owned=dict(type='array', items=STR)), required=[])),
]


def call(ix, name, a):
    if name == 'search_guides':
        hits = ix.search(a.get('query', ''), int(a.get('k', 5)), a.get('bond'), a.get('commander'), a.get('operator'))
        return '\n\n'.join(f"#{i + 1} id={d['id']} score={d['score']}\n" + render(d, brief=not a.get('full')) for i, d in enumerate(hits)) \
            or 'no match'
    if name == 'get_guide':
        d = ix.get(a.get('guideId', ''))
        return render(d, brief=False) if d else 'unknown guideId'
    if name == 'bond_lineups':
        return json.dumps(ix.bond_lineups(a.get('bond', '')), ensure_ascii=False)
    if name == 'guide_context':
        bonds, owned = a.get('bonds') or [], a.get('owned') or []
        out = []
        for b in bonds[:2]:
            s = ix.bond_lineups(b)
            if s.get('guides'):
                out.append(f"[{b}] {s['guides']} guides; add-on bonds " + ', '.join(f'{n} {p:.0%}' for n, p in s['regularBonds'][:4])
                           + '; operators ' + ', '.join(f'{n} {p:.0%}' for n, p in s['operators'][:8]))
        q = ' '.join(bonds + owned[:8] + ([a['commander']] if a.get('commander') else []))
        hits = ix.search(q, 3, bond=bonds[0] if bonds else None, commander=a.get('commander'))
        out += [render(d) for d in hits]
        return '\n'.join(out) or 'no guide matches'
    raise KeyError(name)


def main():
    ix = Index(sys.argv[1])
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        mid, method = msg.get('id'), msg.get('method')
        if mid is None:
            continue  # notifications (initialized, cancelled) need no reply
        try:
            if method == 'initialize':
                res = dict(protocolVersion=(msg.get('params') or {}).get('protocolVersion', PROTOCOL), capabilities=dict(tools={}),
                           serverInfo=dict(name='ark-guide-rag', version='1.0', **ix.meta))
            elif method == 'ping':
                res = {}
            elif method == 'tools/list':
                res = dict(tools=TOOLS)
            elif method == 'tools/call':
                p = msg.get('params') or {}
                try:
                    res = dict(content=[dict(type='text', text=call(ix, p.get('name'), p.get('arguments') or {}))], isError=False)
                except KeyError:
                    res = dict(content=[dict(type='text', text=f"unknown tool {p.get('name')}")], isError=True)
            else:
                sys.stdout.write(json.dumps(dict(jsonrpc='2.0', id=mid, error=dict(code=-32601, message=f'method not found: {method}'))) + '\n')
                sys.stdout.flush()
                continue
            out = dict(jsonrpc='2.0', id=mid, result=res)
        except Exception as e:  # keep the server alive on bad arguments
            out = dict(jsonrpc='2.0', id=mid, error=dict(code=-32603, message=str(e)))
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
