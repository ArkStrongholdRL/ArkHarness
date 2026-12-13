"""Remove the tiles a map device (盐坨子炮) shells from a stage's deployTiles, per variant (the cannon fires at a fixed point:
pos + dirVec * distance, 3x3 splash, saltCannon.js). usage: python tools/patch_hazard_tiles.py <engine dir> [--dry]  (backs up stages.json once)."""
import json, os, shutil, sys
eng = sys.argv[1]; dry = '--dry' in sys.argv
f = os.path.join(eng, 'data/versions/act3autochess-v3_1/stages.json')
D = json.load(open(f)); V = {'UP': (1, 0), 'RIGHT': (0, 1), 'DOWN': (-1, 0), 'LEFT': (0, -1)}
changed = {}
for sid, S in D.items():
    cs = [d for d in S.get('devices', []) if d.get('role') == 'cannon' and d.get('cannon')]
    if not cs: continue
    haz = set()
    for c in cs:
        dr, dc = V[c['dir']]; r, cc = c['pos']; dist = c['cannon']['distance']; tr, tc = r + dr * dist, cc + dc * dist
        haz |= {(tr + a, tc + b) for a in (-1, 0, 1) for b in (-1, 0, 1)}
    for var, v in S['deployTiles'].items():
        for k in ('melee', 'rangedOnly'):
            if not isinstance(v.get(k), list): continue
            keep = [t for t in v[k] if tuple(t) not in haz]
            if len(keep) != len(v[k]): changed[f'{sid}/{var}/{k}'] = len(v[k]) - len(keep); v[k] = keep
print('removed', changed)
if not dry and changed:
    bak = f + '.prehazard'
    if not os.path.exists(bak): shutil.copy(f, bak)
    json.dump(D, open(f, 'w'), ensure_ascii=False, separators=(',', ':'))
    print('written', f)
