import urllib.request, json, base64, os, re, wave, io, sys

BASE = r'C:\Users\chand\.gemini\antigravity\scratch\sutra-ins-02-telugu-script'
src = os.path.join(BASE, 'SUTRA-INS-02_Telugu_Master_Script.md')
out = os.path.join(BASE, 'client_samples')
os.makedirs(out, exist_ok=True)

t = open(src, encoding='utf-8').read()
ep = t.split('### Episode 1:')[1].split('### Episode 2:')[0]

sections = []
for line in ep.splitlines():
    m = re.match(r'^\*\*\(.*?\)[^\n]*\*\*\s*$', line.strip())
    s = line.strip()
    if s.startswith('"') and s.endswith('"'):
        sections.append(s[1:-1])
print('sections', len(sections))

beats = []
for s in sections:
    parts = [p.strip() for p in re.split(r'(?<=[?.])(?<!\.\.)\s+(?=\S)', s) if p.strip()]
    for i, p in enumerate(parts):
        last = i == len(parts) - 1
        pause = 900 if last else (650 if p.endswith('?') else 450)
        beats.append((p, 0.95 if p.endswith('?') else 0.92, pause))
print('beats', len(beats))

H = {'api-subscription-key': 'sk_zdy3424h_Rw9CxTOJfm8tz2oVSNZu8rpW', 'Content-Type': 'application/json'}


def run(sp):
    frames, params = [], None
    for text, pace, pause in beats:
        p = {'text': text, 'target_language_code': 'te-IN', 'model': 'bulbul:v3', 'speaker': sp,
             'pace': pace, 'temperature': 0.75, 'speech_sample_rate': 24000}
        for attempt in range(3):
            try:
                d = json.loads(urllib.request.urlopen(
                    urllib.request.Request('https://api.sarvam.ai/text-to-speech', json.dumps(p).encode(), H)).read())
                break
            except Exception:
                if attempt == 2:
                    raise
        w = wave.open(io.BytesIO(base64.b64decode(d['audios'][0])))
        params = params or w.getparams()
        frames.append(w.readframes(w.getnframes()))
        frames.append(b'\x00' * (int(w.getframerate() * pause / 1000) * w.getsampwidth() * w.getnchannels()))
    fn = os.path.join(out, f'Episode1_v3_{sp}.wav')
    o = wave.open(fn, 'wb')
    o.setparams(params)
    for f in frames:
        o.writeframes(f)
    o.close()
    print('SAVED', fn, os.path.getsize(fn), flush=True)


for sp in sys.argv[1:]:
    run(sp)
