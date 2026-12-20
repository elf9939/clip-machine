#!/usr/bin/env python3
"""Daily batch fetcher: top viewer-made clips per page -> download (gap-checked) -> transcribe.
   .venv/bin/python fetch.py <batch_name>
   Writes work/<batch>/<page>/NN.mp4 + NN.words.json + index.txt (title, views, transcript with times)
   for Claude to pick trims/hooks, then split.py renders.
"""
import json, os, re, subprocess, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clip import YTDLP, FFMPEG, BIN, ROOT

UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'
GTA = lambda c: 'grand theft auto' in (c.get('category') or {}).get('name', '').lower()
NOT_GTA = lambda c: not GTA(c)
GTA6 = lambda c: 'grand theft auto vi' in (c.get('category') or {}).get('name', '').lower()   # "Grand Theft Auto VI (GTA)"
NO_GAMBLING = lambda c: not any(w in (c.get('category') or {}).get('name', '').lower() for w in ('slots', 'casino', 'gambling', 'poker'))   # TikTok 'Regulated Goods'
GTA5 = lambda c: GTA(c) and not GTA6(c)                                                       # GTA RP still runs on GTA V
# English GTA 6 streamers (the category is full of Polish/Turkish/Spanish streams); live English GTA VI streamers are added at run time
ENGLISH_GTA6 = {'xqc', 'asmongold', 'n3on', 'adinross', 'kaicenat', 'jynxzi', 'lacy', 'sneako', 'buddha', 'dasmehdi', 'ramee', 'cuvey', 'stableronaldo', 'caseoh_', 'capped', 'madhousetv', 'hstikkytokky', 'imeliminator', 'barrybagheera', 'sway', 'sangtar', 'markynextdoor', 'mrcurrys6', 'dubzmusic'}

# page -> list of (platform, channel, how many, filter)
PAGES = {   # GTA 6 launch (Nov 18): every page is GTA 6 except Vice City RP, which stays GTA RP (GTA V servers)
    'kai':        [('twitchcat', 'kaicenat', 10, None), ('twitch', 'kaicenat', 10, None)],   # Kai's clips labeled GTA 6 by Twitch first, then his other clips (AI checks)                                    # Twitch has no game label: the AI inspector keeps only GTA 6 clips
    'adin':       [('kick', 'adinross', 9, NO_GAMBLING)],   # Dec 19: back on, any non-gambling Adin moment (he mostly streams slots now)
    'n3on':       [('kick', 'n3on', 12, NO_GAMBLING)],   # Nov 19: N3on's normal stream clips (IRL etc.) did 1-3K views on YouTube; GTA 6 only left the page empty
    'pulsevice':  [('kickcat', 'grand-theft-auto-vi', 10, None), ('twitchcat', 'Grand Theft Auto VI', 10, None), ('kick', 'xqc', 4, GTA6), ('kick', 'asmongold', 4, GTA6),
                   ('twitch', 'lacy', 4, None), ('twitch', 'jynxzi', 4, None), ('twitch', 'caseoh_', 3, None), ('twitch', 'stableronaldo', 3, None)],   # Twitch: AI keeps only GTA 6
    'vicecityrp': [('kick', 'buddha', 6, GTA5), ('kick', 'dasmehdi', 3, GTA5), ('kick', 'ramee', 3, GTA5), ('twitchcat', 'Grand Theft Auto V', 8, None)],   # Dec 19: Twitch GTA V (RP) category added, Kick RP ran dry
    'physix':     [('kickcat', 'grand-theft-auto-vi', 14, None), ('twitchcat', 'Grand Theft Auto VI', 14, None), ('kick', 'xqc', 4, GTA6)],   # Twitch shroud/summit1g dropped Nov 18: they were playing WoW, not GTA 6
}

used_file = os.path.join(ROOT, 'work', 'used_clips.txt')
used = set(open(used_file).read().split()) if os.path.exists(used_file) else set()
for f in [os.path.join(ROOT, 'work', d, 'list.txt') for d in ('gta', 'kick')]:
    if os.path.exists(f): used |= {l.split()[1] for l in open(f) if len(l.split()) > 1}


def english_gta6_live():
    """English streamers live in GTA VI right now (adds new names to the allow-list)."""
    out = set()
    for page in (1, 2, 3):
        try:
            d = json.load(urllib.request.urlopen(urllib.request.Request(f'https://kick.com/stream/livestreams/en?page={page}&limit=24&sort=desc&subcategory=grand-theft-auto-vi', headers={'User-Agent': UA}), timeout=30))
            out |= {s['channel']['slug'] for s in d.get('data', []) if (s.get('language') or '').lower() in ('english', 'en') and GTA6({'category': (s.get('categories') or [{}])[0]})}
        except Exception: break
    return out


def kick_cat_list(slug):
    """Most-viewed GTA 6 clips across Kick, English streamers only."""
    eng = ENGLISH_GTA6 | english_gta6_live(); out = []
    pages = []
    for span in ('day', 'week'):
        cur = None
        for _ in range(8):          # page through ~160 clips per span (Kick uses a cursor)
            q = f'https://kick.com/api/v2/clips?category={slug}&sort=view&time={span}' + (f'&cursor={cur}' if cur else '')
            try: data = json.load(urllib.request.urlopen(urllib.request.Request(q, headers={'User-Agent': UA}), timeout=30))
            except Exception as e: print('  kick category list failed', span, e, flush=True); break
            pages.append(data); cur = data.get('nextCursor')
            if not cur: break
    for data in pages:
        for c in data.get('clips', []):
            ch = (c.get('channel') or {}).get('slug', '').lower()
            if ch not in eng or c['clip_url'] in used or any(c['clip_url'] == o['url'] for o in out): continue
            out.append({'url': c['clip_url'], 'title': c.get('title', ''), 'views': c.get('views', 0), 'kick': True, 'dur': c.get('duration', 0), 'streamer': ch})
    return out


def kick_list(ch, flt):
    """A channel's most-viewed clips: day, week and month, paging through Kick's cursor (Dec 19: page 1 alone ran dry for N3on/Adin)."""
    out = []
    for span in ('day', 'week', 'month'):
        cur = None
        for pg in range(5):
            data = {}
            for k in range(4 if pg == 0 else 2):   # Kick throttles cloud servers (429 or an empty list): wait and retry instead of giving up on the page
                try:
                    req = urllib.request.Request(f'https://kick.com/api/v2/channels/{ch}/clips?sort=view&time={span}' + (f'&cursor={cur}' if cur else ''), headers={'User-Agent': UA, 'Accept': 'application/json'})
                    data = json.load(urllib.request.urlopen(req, timeout=30))
                    if data.get('clips') or span == 'day': break
                    print(f'  kick list empty for {ch} ({span}), retrying', flush=True)
                except Exception as e: print('  kick list failed', ch, span, str(e)[:60], flush=True)
                import time; time.sleep(8 * (k + 1))
            for c in data.get('clips', []):
                if flt and not flt(c): continue
                if c['clip_url'] in used or any(c['clip_url'] == o['url'] for o in out): continue
                out.append({'url': c['clip_url'], 'title': c.get('title', ''), 'views': c.get('views', 0), 'kick': True,
                            'dur': c.get('duration', 0)})
            cur = data.get('nextCursor')
            if not cur or len(out) >= 60: break
        if len(out) >= 60: break
    return out


def _twitch_keys():
    """Owner's own Twitch developer app (official Helix API). Cloud: env secrets; Mac: ~/.twitch_keys (id on line 1, secret on line 2)."""
    cid, sec = os.environ.get('TWITCH_CLIENT_ID'), os.environ.get('TWITCH_CLIENT_SECRET')
    if not (cid and sec):
        f = os.path.expanduser('~/.twitch_keys')
        if not os.path.exists(f): raise KeyError('no Twitch API keys yet')
        cid, sec = (open(f).read().split() + ['', ''])[:2]
    return cid, sec


def twitch_cat_list(game='Grand Theft Auto VI', hours=48, only=None):
    """Most-viewed English clips in Twitch's GTA 6 category (official Helix API)."""
    import datetime, urllib.parse
    cid, sec = _twitch_keys()
    tok = json.load(urllib.request.urlopen(urllib.request.Request('https://id.twitch.tv/oauth2/token', data=urllib.parse.urlencode({'client_id': cid, 'client_secret': sec, 'grant_type': 'client_credentials'}).encode()), timeout=30))['access_token']
    H = {'Client-Id': cid, 'Authorization': 'Bearer ' + tok}
    get = lambda path: json.load(urllib.request.urlopen(urllib.request.Request('https://api.twitch.tv/helix/' + path, headers=H), timeout=30))
    gid = get('games?name=' + urllib.parse.quote(game))['data'][0]['id']
    since = (datetime.datetime.utcnow() - datetime.timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%SZ')
    out, cur = [], None
    for _ in range(5):                      # up to 500 clips, most-viewed first
        d = get(f'clips?game_id={gid}&first=100&started_at={since}' + (f'&after={cur}' if cur else ''))
        for c in d['data']:
            if (c.get('language') or '').lower() not in ('en', 'en-gb') or c['url'] in used: continue
            if only and c['broadcaster_name'].lower() != only: continue
            out.append({'url': c['url'], 'title': c['title'], 'views': c['view_count'], 'kick': False, 'gta6': True,
                        'dur': c.get('duration', 0), 'streamer': c['broadcaster_name'].lower()})
        cur = (d.get('pagination') or {}).get('cursor')
        if not cur: break
    return out


def twitch_helix_chan(ch, days=30):
    """A streamer's most-viewed clips from the last `days` days (official Helix API, works from cloud servers)."""
    import datetime, urllib.parse
    cid, sec = _twitch_keys()
    tok = json.load(urllib.request.urlopen(urllib.request.Request('https://id.twitch.tv/oauth2/token', data=urllib.parse.urlencode({'client_id': cid, 'client_secret': sec, 'grant_type': 'client_credentials'}).encode()), timeout=30))['access_token']
    H = {'Client-Id': cid, 'Authorization': 'Bearer ' + tok}
    get = lambda path: json.load(urllib.request.urlopen(urllib.request.Request('https://api.twitch.tv/helix/' + path, headers=H), timeout=30))
    bid = get('users?login=' + ch)['data'][0]['id']
    since = (datetime.datetime.utcnow() - datetime.timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')
    out, cur = [], None
    for _ in range(3):
        d = get(f'clips?broadcaster_id={bid}&first=100&started_at={since}' + (f'&after={cur}' if cur else ''))
        for c in d['data']:
            if c['url'] in used: continue
            out.append({'url': c['url'], 'title': c['title'], 'views': c['view_count'], 'kick': False, 'dur': c.get('duration', 0)})
        cur = (d.get('pagination') or {}).get('cursor')
        if not cur: break
    return out


def twitch_list(ch):
    try:   # Dec 20: Helix first (30 days of clips); the yt-dlp page scrape only saw ~25 and came back empty for Kai
        out = twitch_helix_chan(ch)
        if out: return out
    except Exception as e: print(f'  helix clips failed for {ch}: {e}', flush=True)
    out = []
    for rng in ('24hr', '7d'):
        r = subprocess.run([YTDLP, '--flat-playlist', '--playlist-end', '25', '--print', '%(url)s\t%(view_count)s\t%(title)s',
                            f'https://www.twitch.tv/{ch}/clips?filter=clips&range={rng}'], capture_output=True, text=True)
        for ln in r.stdout.splitlines():
            u, v, t = (ln.split('\t') + ['', ''])[:3]
            if u in used or any(u == o['url'] for o in out): continue
            out.append({'url': u, 'title': t, 'views': int(v) if v.isdigit() else 0, 'kick': False, 'dur': 0})
        if len(out) >= 15: break
    return out


def gaps_ok(path):
    r = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-map', '0:v', '-f', 'framecrc', '-'], capture_output=True, text=True)
    pts = [int(l.split(',')[2]) for l in r.stdout.splitlines() if l and not l.startswith('#')]
    tb = re.search(r'#tb 0: (\d+)/(\d+)', r.stdout)
    if not pts or not tb: return False
    sec = int(tb.group(1)) / int(tb.group(2))
    return max((b - a) * sec for a, b in zip(pts, pts[1:])) < 0.2 if len(pts) > 1 else False


def main(batch):
    from faster_whisper import WhisperModel
    model = WhisperModel('small.en', device='cpu', compute_type='int8', cpu_threads=4)
    for page, srcs in PAGES.items():
        d = os.path.join(ROOT, 'work', batch, page); os.makedirs(d, exist_ok=True)
        idx_path = os.path.join(d, 'index.txt'); n = len([f for f in os.listdir(d) if f.endswith('.words.json')])
        for plat, ch, want, flt in srcs:
            if os.environ.get('CLOUD') and page in ('kai', 'adin', 'n3on'): want = min(want, 7)   # keep cloud minutes in budget
            try: cands = kick_list(ch, flt) if plat == 'kick' else kick_cat_list(ch) if plat == 'kickcat' else twitch_cat_list(only=ch, hours=96) if plat == 'twitchcat' and ch.islower() else twitch_cat_list(ch) if plat == 'twitchcat' else twitch_list(ch)
            except Exception as e: print(f'  {page}/{ch}: source unavailable ({str(e)[:60]})', flush=True); continue
            cands = sorted(cands, key=lambda c: -c['views'])
            print(f'{page}/{ch}: {len(cands)} new clips found, taking {want}', flush=True)
            got = 0
            for c in cands:
                if got >= want: break
                if c['dur'] and c['dur'] > 180: continue   # Dec 19: was 90; Kick clips run up to 180s and the AI trims a 12-45s moment
                n += 1; mp4 = os.path.join(d, f'{n:02d}.mp4')
                cmd = ['nice', '-n', '10', YTDLP, '-q', '--ffmpeg-location', BIN, '-f', 'best[height<=1080]/best', '-o', mp4]
                if c['kick']: cmd[4:4] = ['--hls-prefer-native', '--add-header', f'User-Agent:{UA}']
                subprocess.run(cmd + [c['url']])
                with open(used_file, 'a') as f: f.write(c['url'] + '\n')
                if not os.path.exists(mp4) or not gaps_ok(mp4):
                    print('  skip (download failed or skips frames):', c['title'], flush=True)
                    if os.path.exists(mp4): os.remove(mp4)
                    n -= 1; continue
                try:   # one odd clip must never crash the whole batch (a Jynxzi clip broke word-timestamps on Nov 18)
                    segs, info = model.transcribe(mp4, word_timestamps=True, vad_filter=True, language='en')
                    segs = list(segs)
                except Exception as e:
                    print('  skip (transcription failed):', c['title'][:40], str(e)[:60], flush=True)
                    os.remove(mp4); n -= 1; continue
                words = [{'w': w.word.strip(), 's': round(w.start, 2), 'e': round(w.end, 2)} for s in segs for w in (s.words or [])]
                json.dump(words, open(os.path.join(d, f'{n:02d}.words.json'), 'w'))
                lines = '\n'.join(f'   [{s.start:5.1f}-{s.end:5.1f}] {s.text.strip()}' for s in segs)
                with open(idx_path, 'a') as f:
                    f.write(f'\n## {n:02d} | {ch} | {c["views"]} views | {info.duration:.0f}s | {c["title"]}\n{lines}\n')
                got += 1
                print(f'  ✓ {page} {n:02d} {c["title"][:50]} ({c["views"]} views)', flush=True)
    print('BATCH DONE', flush=True)


if __name__ == '__main__':
    main(sys.argv[1])
