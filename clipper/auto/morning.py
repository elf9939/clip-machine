#!/usr/bin/env python3
"""Jarvis morning run: pull new clips -> AI picks + hooks (Brand Brain) -> cut -> quality check -> Clip Studio drafts -> text summary.
   ~/Projects/clipper/.venv/bin/python ~/Projects/clipper/auto/morning.py [--skip-fetch BATCH]
"""
import datetime, json, os, re, subprocess, sys, traceback
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from notify import send, status
from gemini import ask_json
PY = os.path.join(ROOT, '.venv', 'bin', 'python')
HUB_BATCH = os.path.expanduser('~/Projects/post-hub/batches')
DIR2PAGE = {'pulsevice': 'pulsevice', 'vicecityrp': 'vicecityrp', 'physix': 'gta6physix', 'kai': 'kai', 'adin': 'adin', 'n3on': 'n3on'}
AUTO = {'pulsevice', 'vicecityrp', 'gta6physix', 'kai', 'adin', 'n3on'}   # Dec 19: owner restarted all 6 pages.   # Nov 22: ALL active pages auto-post (owner: app too laggy to approve). Was: Vice City RP auto-posts (owner said Nov 18 it needs no approval); GTA 6 pages stay in APPROVAL MODE (Nov 18, GTA 6 launch): clips wait in Clip Studio; approving schedules TikTok + YouTube together. Restore {'pulsevice','vicecityrp','gta6physix','kai','adin','n3on'} to auto-post again.
# AUTO = {'pulsevice', 'vicecityrp', 'gta6physix', 'kai', 'adin', 'n3on'}   # pages that schedule themselves (no approval needed)
WANT = {'pulsevice': 6, 'vicecityrp': 5, 'gta6physix': 5, 'kai': 5, 'adin': 5, 'n3on': 5}   # Dec 19: all 6 pages back on   # adin paused Nov 19 (all recent TikToks restricted)   # drafts per morning
LOG = open(os.path.join(HERE, 'morning.log'), 'a')

def log(*a):
    print(*a, flush=True); print(datetime.datetime.now().strftime('%H:%M'), *a, file=LOG, flush=True)

def brain(page):
    return open(os.path.join(ROOT, 'brain', '_shared.md')).read() + '\n' + open(os.path.join(ROOT, 'brain', page + '.md')).read()

def recent_posts(page):
    """Captions this page already posted/scheduled, so the AI doesn't repeat a story told by another clipper."""
    import urllib.request
    try:
        acc = {'pulsevice': 'cmwcu0zfb008w01lm4h5gv59d', 'vicecityrp': 'cmwcw1agy009501lmehe4420r', 'gta6physix': 'cmwcw8bo5009601lmexy736z1',
               'kai': 'cmwcvr8px009401lmtfla7j8u', 'adin': 'cmwcvc7ar009101lma8hncs5e', 'n3on': 'cmwcu6hns008x01lm6udwhqus'}[page]
        key = open(os.path.expanduser('~/.posthub_key')).read().strip(); out = []
        for stt in ('SCHEDULED', 'COMPLETED', 'DRAFT'):
            d = json.load(urllib.request.urlopen(urllib.request.Request(f'https://post-hub-nine.vercel.app/api/posts?status={stt}', headers={'Authorization': 'Bearer ' + key}), timeout=60))
            out += [p.get('text', '')[:90] for p in d.get('posts', []) if (p.get('platforms') or [{}])[0].get('connectionId') == acc]
        return out[:40]
    except Exception: return []


def has_burned_captions(src, s, e, words_path=None):
    """OCR 3 frames from the bottom of the source. If the on-screen text matches the words being spoken, the clip already has subtitles."""
    import shutil, tempfile
    if not shutil.which('tesseract'): return False
    spoken = set()
    try: spoken = {w['w'].lower().strip('.,!?') for w in json.load(open(words_path)) if w['e'] > s - 1 and w['s'] < e + 1 and len(w['w'].strip('.,!?')) >= 3}
    except Exception: pass
    hits = 0
    for k in (0.3, 0.55, 0.8):
        t = s + (e - s) * k; img = tempfile.mktemp(suffix='.png')
        subprocess.run([os.path.expanduser('~/.local/bin/ffmpeg'), '-y', '-loglevel', 'error', '-ss', str(t), '-i', src, '-frames:v', '1',
                        '-vf', 'crop=iw:ih*0.42:0:ih*0.58,scale=iw*2:-1,format=gray', img])
        out = subprocess.run(['tesseract', img, '-', '--psm', '11'], capture_output=True, text=True).stdout.lower()
        seen = set(re.findall(r'[a-z]{3,}', out))
        if (len(seen & spoken) >= 2) if spoken else (len(seen) >= 4): hits += 1
    return hits >= 2

# ---- duplicate-moment guard: remembers WHAT WAS SAID in every posted clip (30 days), so the same moment
# clipped by a different viewer (new link, new caption) is never posted twice on a page ----
MOMENTS = os.path.join(ROOT, 'data', 'moments.json')
def load_moments():
    try: m = json.load(open(MOMENTS))
    except Exception: m = {}
    cut = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    return {pg: [x for x in v if x.get('d', '') >= cut] for pg, v in m.items()}
def moment_words(words_path, s, e):
    try: return {re.sub(r'[^a-z0-9]', '', w['w'].lower()) for w in json.load(open(words_path)) if w['e'] > s and w['s'] < e and len(re.sub(r'[^a-z0-9]', '', w['w'].lower())) >= 3}
    except Exception: return set()
def same_moment(a, b):
    return len(a) >= 6 and len(b) >= 6 and len(a & b) / min(len(a), len(b)) >= 0.6

def owner_feedback():
    """Recent reasons the owner rejected clips in Clip Studio — the picker avoids those problems."""
    try:
        import urllib.request
        key = open(os.path.expanduser('~/.posthub_key')).read().strip()
        fb = json.load(urllib.request.urlopen(urllib.request.Request('https://post-hub-nine.vercel.app/api/studio?feedback=1', headers={'Authorization': 'Bearer ' + key}), timeout=60)).get('feedback', [])
    except Exception: return ''
    rows = [f"- {x['reason']} (\"{x.get('caption', '')[:60]}\")" for x in fb[-15:]]
    return ('The owner REJECTED these recent clips — avoid clips with the same problems:\n' + '\n'.join(rows) + '\n') if rows else ''

def pick(page, index_txt, n):
    prompt = f"""You pick and title short-form clips for a TikTok clip page. Follow these page rules exactly:
{brain(page)}

{owner_feedback()}
ALREADY POSTED on this page (do NOT pick a clip about the same moment/story, even from a different clipper):\n{chr(10).join('- ' + c for c in recent_posts(page)) or '- (none)'}\n\nBelow are today's raw clips (number | streamer | views | length | title, then the transcript with [start-end] seconds).
Choose up to {n} clips that will do best (fewer if the rest are weak or break the rules).{' APPROVAL MODE: the owner reviews every clip, so include borderline-but-decent moments instead of skipping them; still never break the hard rules.' if not AUTO else ''} For each give a trim inside the clip.
For each pick also choose the page mascot's two reactions (it pops in at the start and again at the payoff):
"react_start" from: shocked, pointing, thinking, cringe, unimpressed  ·  "react_end" from: laughing, cryinglaugh, hype, facepalm, slowclap, cringe, unimpressed
(fail or bad play -> facepalm/cringe; genuinely impressive -> slowclap/hype; funniest moments -> cryinglaugh; confusing "wait what" -> thinking; mid/boring take -> unimpressed).
Return JSON: {{"picks":[{{"clip":"07","start":1.0,"end":30.0,"hook":"...","caption":"... #tags","react_start":"shocked","react_end":"cryinglaugh","why":"short reason"}}],
"skipped":"one short sentence on what you skipped and why"}}

RAW CLIPS:
{index_txt[:60000]}"""
    return ask_json(prompt)

MIN_PER_PAGE = 3   # never finish a run with an empty page
TWITCH_STREAMERS = {'kaicenat', 'lacy', 'jynxzi', 'caseoh_', 'stableronaldo', 'shroud', 'summit1g'}
GTA6_PAGES = {'pulsevice', 'gta6physix'}   # Dec 19: Kai/Adin back to their best moments (GTA 6-only left them empty)   # n3on: any good N3on moment (not gambling)   # GTA 6 launch: only GTA 6 clips on these pages
RUN_STARTED = datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%S')

def main():
    args = sys.argv[1:]
    batch = args[1] if args[:1] == ['--skip-fetch'] else 'auto-' + datetime.date.today().strftime('%Y%m%d')
    problems, made = [], {}
    status('chief', 'working', 'Daily run started'); status('research', 'working', 'Pulling new clips from the streamers…')
    if args[:1] != ['--skip-fetch']:
        log('fetch', batch)
        r = subprocess.run(['nice', '-n', '10', PY, os.path.join(ROOT, 'fetch.py'), batch], capture_output=True, text=True)
        open(os.path.join(HERE, 'fetch.log'), 'a').write(r.stdout + r.stderr)
        if 'BATCH DONE' not in r.stdout: problems.append('clip download step crashed (see auto/fetch.log)')
    work = os.path.join(ROOT, 'work', batch); jobs, picks_meta = [], []
    MOM = load_moments(); dup_skips = 0
    nraw = sum(len([f for f in fs if f.endswith('.words.json')]) for _, _, fs in os.walk(work)) if os.path.isdir(work) else 0
    status('research', 'done' if nraw else 'error', f'{nraw} new clips pulled + transcribed'); status('writers', 'working', 'Reading transcripts, picking the best moments…')
    for d, page in DIR2PAGE.items():
        idx = os.path.join(work, d, 'index.txt')
        if not os.path.exists(idx): problems.append(f'{page}: no new clips found'); continue
        try: res = pick(page, open(idx).read(), WANT[page])
        except Exception as e: problems.append(f'{page}: AI picker failed ({str(e)[:80]})'); continue
        meta = {}
        for line in open(idx):
            m = re.match(r'^## (\d+) \| (\S+) \| (\d+) views', line)
            if m: meta[m.group(1)] = (m.group(2), int(m.group(3)))
        for i, p in enumerate(res.get('picks', [])):
            c = str(p.get('clip', '')).zfill(2); src = os.path.join(work, d, c + '.mp4')
            try: s, e = float(p['start']), float(p['end'])
            except Exception: continue
            if not os.path.exists(src) or not (10 <= e - s <= 50): continue
            mw = moment_words(os.path.join(work, d, c + '.words.json'), s, e)
            seen_before = MOM.get(page, []) + [{'w': list(x['moment_words'])} for x in picks_meta if x['page'] == page]
            if any(same_moment(mw, set(x['w'])) for x in seen_before):
                dup_skips += 1; log(page, c, 'skipped: same moment already posted'); continue
            slug = re.sub(r'[^a-z0-9]+', '_', p.get('hook', 'clip').lower())[:28].strip('_')
            out = os.path.join(ROOT, 'out', batch, page, f'{i + 1:02d}_{slug}.mp4')
            burned = has_burned_captions(src, s, e, os.path.join(work, d, c + '.words.json'))
            if burned: log(page, c, 'already has captions -> hook only')
            jobs.append({'src': src, 'words': '' if burned else os.path.join(work, d, c + '.words.json'), 'start': s, 'end': e,
                         'hook': p.get('hook', ''), 'out': out, 'layout': 'full', 'cx': 0.5, 'mascot': page, 'mwords': os.path.join(work, d, c + '.words.json'),
                         'react_start': p.get('react_start'), 'react_end': p.get('react_end')})
            picks_meta.append({'file': out, 'page': page, 'caption': p.get('caption', ''), 'hook': p.get('hook', ''), 'moment_words': sorted(mw),
                               'source': meta.get(c, ('?', 0))[0], 'views': meta.get(c, ('?', 0))[1]})
        log(page, len(res.get('picks', [])), 'picked |', res.get('skipped', ''))
    status('writers', 'done', f'{len(picks_meta)} clips picked, hooks + captions written')
    if jobs:
        status('edit', 'working', f'Cutting {len(jobs)} clips…')
        jf = os.path.join(work, 'auto_jobs.json'); json.dump(jobs, open(jf, 'w'), indent=1)
        r = subprocess.run(['nice', '-n', '10', PY, os.path.join(ROOT, 'split.py'), jf], capture_output=True, text=True, cwd=ROOT)
        LOG.write(r.stdout[-3000:] + r.stderr[-2000:])
        picks_meta = [p for p in picks_meta if os.path.exists(p['file'])]
        status('edit', 'done', f'{len(picks_meta)} clips cut (9:16, blurred edges, captions)'); status('qa', 'working', 'AI is watching every clip and scoring it…')
        # ---- quality inspector: the AI watches each finished clip, scores it, fixes it or drops it ----
        from review import review
        sys.path.insert(0, ROOT); from split import render as render_one
        byfile = {j['out']: j for j in jobs}; kept, dropped, fixed, scores, near = [], 0, 0, [], []
        for pm in picks_meta:
            need6 = pm['page'] in GTA6_PAGES and pm.get('source', '').lower() in TWITCH_STREAMERS   # Kick clips are already labeled GTA VI by Kick
            try: rv = review(pm['file'], pm['hook'], pm['caption'], need6)
            except Exception as e: log('review failed', str(e)[:80]); kept.append(pm); continue
            ov = int(rv.get('overall') or 0); scores.append(ov); pm['score'] = ov; pm['issues'] = rv.get('issues', [])[:3]
            log(pm['page'], 'QA', ov, rv.get('verdict'), '|', '; '.join(pm['issues'])[:160])
            if need6 and rv.get('is_gta6') is False and int(rv.get('overall') or 0) < 60:
                dropped += 1; log(pm['page'], 'dropped: not GTA 6'); near.append(pm); continue
            orig = int((rv.get('scores') or {}).get('originality') or 100)
            if rv.get('watermark') or orig < (35 if not AUTO else 50):   # TikTok's "unoriginal content" penalty: don't post copied/branded footage
                dropped += 1; log(pm['page'], 'dropped: unoriginal risk', orig, 'watermark' if rv.get('watermark') else ''); os.remove(pm['file']); continue   # never rescued
            if rv.get('regulated') or rv.get('mature'):   # TikTok hides these from For You (Regulated Goods / Mature Themes)
                dropped += 1; log(pm['page'], 'dropped: For You risk', rv.get('risk_reason', '')); os.remove(pm['file']); continue
            if rv.get('verdict') == 'skip' and ov < (30 if not AUTO else 45):
                dropped += 1; near.append(pm); continue
            fx = rv.get('fixes') or {}; j = byfile.get(pm['file'])
            ts, te = float(fx.get('trim_start') or 0), float(fx.get('trim_end') or 0)
            new_hook = (fx.get('hook') or '').strip()
            if j and (ts >= 0.4 or te >= 0.4 or (new_hook and new_hook != pm['hook'] and len(new_hook) <= 60)):
                j2 = dict(j); j2['start'] = j['start'] + min(ts, 6); j2['end'] = j['end'] - min(te, 8)
                if new_hook: j2['hook'] = new_hook
                if j2['end'] - j2['start'] >= 8:
                    try: render_one(j2); pm['hook'] = j2['hook']; fixed += 1
                    except Exception as e: log('re-render failed', str(e)[:80])
            cap = (fx.get('caption') or '').strip()
            if cap and '#' in cap and 'follow' in cap.lower(): pm['caption'] = cap
            kept.append(pm)
        # NEVER-EMPTY GUARANTEE: every page gets at least MIN_PER_PAGE clips; the best near-misses (not watermarked/reposts) fill the gap
        rescued = 0
        for pg in DIR2PAGE.values():
            have = sum(1 for x in kept if x['page'] == pg)
            for pm in sorted([x for x in near if x['page'] == pg], key=lambda x: -x.get('score', 0))[:max(0, MIN_PER_PAGE - have)]:
                pm['caption'] = pm['caption']; pm['near_miss'] = True; kept.append(pm); near.remove(pm); rescued += 1
                log(pg, 'rescued near-miss for review, score', pm.get('score'))
        for pm in near:
            if os.path.exists(pm['file']): os.remove(pm['file'])
        if rescued: problems.append(f'{rescued} lower-scoring clips added so every page has something to review')
        picks_meta = kept
        for pm in picks_meta:   # remember these moments for 30 days
            if pm.get('moment_words'): MOM.setdefault(pm['page'], []).append({'w': pm['moment_words'], 'd': datetime.date.today().isoformat()})
        os.makedirs(os.path.dirname(MOMENTS), exist_ok=True); json.dump(MOM, open(MOMENTS, 'w'))
        if dup_skips: log('duplicate moments skipped:', dup_skips)
        for pm in picks_meta: pm.pop('moment_words', None)
        avg = round(sum(scores) / len(scores)) if scores else 0
        status('qa', 'done', f'AI scored {len(scores)} clips (avg {avg}/100): {fixed} improved, {dropped} weak ones dropped')
        pf = os.path.join(work, 'auto_picks.json'); json.dump(picks_meta, open(pf, 'w'), indent=1)
        r = subprocess.run(['python3', os.path.join(HUB_BATCH, 'studio_push.py'), pf], capture_output=True, text=True)
        LOG.write(r.stdout[-3000:] + r.stderr[-2000:])
        for ln in r.stdout.splitlines():
            if ln.startswith('DRAFTED'): made[ln.split()[1]] = made.get(ln.split()[1], 0) + 1
            if ln.startswith(('REJECTED', 'UPLOAD FAILED', 'DRAFT FAILED')): problems.append(ln[:90])
    scheduled = {}
    if made:   # auto-approve fresh drafts on AUTO pages -> next open posting slot
        import urllib.request
        hub = 'https://post-hub-nine.vercel.app'; key = open(os.path.expanduser('~/.posthub_key')).read().strip()
        hdr = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key, 'Origin': hub}
        try:
            drafts = json.load(urllib.request.urlopen(urllib.request.Request(hub + '/api/studio', headers=hdr), timeout=120)).get('drafts', [])
            run_started = RUN_STARTED
            for dft in drafts:
                if dft.get('page') not in AUTO: continue
                if (dft.get('created') or '') < run_started: continue   # only today's new clips; older drafts are a saved bank for slow days
                r = json.load(urllib.request.urlopen(urllib.request.Request(hub + '/api/studio', data=json.dumps({'action': 'approve', 'postId': dft['id']}).encode(), headers=hdr), timeout=120))
                if r.get('ok'): scheduled[dft['page']] = scheduled.get(dft['page'], 0) + 1
                else: problems.append(f"{dft['page']}: couldn't auto-schedule ({r.get('error', '')[:40]})")
        except Exception as e: problems.append(f'auto-schedule failed ({str(e)[:60]})')
        for pg in sorted(scheduled):   # newest clips first: fresh ones take today's earliest slots
            try: urllib.request.urlopen(urllib.request.Request(hub + '/api/studio', data=json.dumps({'action': 'repack', 'page': pg, 'postId': 'x' * 10}).encode(), headers=hdr), timeout=300)
            except Exception as e: problems.append(f'{pg}: reorder failed ({str(e)[:40]})')
    try:   # every new clip also goes to YouTube Shorts at the same time (not only the winners)
        import urllib.request
        import ast; _t = open(os.path.join(HERE, 'shorts.py')).read(); _i = _t.index('PAIR = '); PAIR = ast.literal_eval(_t[_i + 7:_t.index('}', _i) + 1])   # read the channel map without running shorts.py
        hub = 'https://post-hub-nine.vercel.app'; key = open(os.path.expanduser('~/.posthub_key')).read().strip()
        hdr = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key, 'Origin': hub}
        call = lambda path, body=None: json.load(urllib.request.urlopen(urllib.request.Request(hub + path, data=json.dumps(body).encode() if body else None, headers=hdr), timeout=240))
        allp = call('/api/posts?all=1')['posts']; yt_have = {(p['platforms'][0]['accountName'], (p.get('mediaUrls') or [''])[0].rsplit('/', 1)[-1]) for p in allp if p['platforms'][0]['platform'] == 'YOUTUBE'}   # Dec 20: match by file name; each upload gets a new CDN folder, so full URLs never matched and Studio-approved clips were posted to YouTube twice
        sent = 0
        for p in allp:
            pl = p['platforms'][0]
            if p['status'] != 'SCHEDULED' or pl['platform'] != 'TIKTOK' or pl['accountName'] not in PAIR or (p.get('createdAt') or '') < RUN_STARTED: continue
            media = (p.get('mediaUrls') or pl.get('mediaUrls') or [None])[0]
            if not media or any(m == media.rsplit('/', 1)[-1] for _, m in yt_have): continue
            r = call('/api/post', {'accountIds': [PAIR[pl['accountName']][0]], 'contentType': 'VIDEO', 'text': p['text'], 'mediaUrls': [media], 'scheduledAt': p['scheduledAt']})
            sent += bool((r.get('results') or [{}])[0].get('ok'))
        log('youtube shorts cross-posted:', sent)
    except Exception as e: problems.append(f'YouTube cross-post failed ({str(e)[:60]})')
    short = [pg for pg in DIR2PAGE.values() if made.get(pg, 0) < MIN_PER_PAGE]
    if short: problems.append('Short on clips today: ' + ', '.join(f'{pg} ({made.get(pg, 0)})' for pg in short))
    status('distribution', 'done', f'{sum(scheduled.values())} clips scheduled automatically')
    total = sum(made.values())
    lines = [f"🎬 {sum(scheduled.values())} new clips scheduled automatically"] if AUTO else [f"🎬 {sum(made.values())} new GTA 6 clips waiting for your OK in Clip Studio"]
    lines += [f"• {k}: {v} scheduled" for k, v in sorted(scheduled.items())]
    held = {k: v for k, v in made.items() if k not in AUTO}
    if held: lines.append('Saved as drafts (pages still warming): ' + ', '.join(f'{k} {v}' for k, v in sorted(held.items())))
    if problems: lines.append('⚠️ ' + '; '.join(problems[:5]))
    send('\n'.join(lines)); log('done', total, problems)
    status('chief', 'error' if problems else 'done', ('⚠️ ' + problems[0]) if problems else f'All good — {sum(scheduled.values())} new clips scheduled')

if __name__ == '__main__':
    try: main()
    except Exception:
        send('⚠️ Jarvis morning run crashed: ' + traceback.format_exc()[-300:]); raise
