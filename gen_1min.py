import os, re, io, json, base64, wave, sys, urllib.request
from dotenv import load_dotenv

BASE = r'C:\Users\chand\.gemini\antigravity\scratch\sutra-ins-02-telugu-script'
load_dotenv(os.path.join(BASE, '.env'))
KEY = os.environ['SARVAM_API_KEY']
out = os.path.join(BASE, 'client_samples', 'sarvam_1min')
os.makedirs(out, exist_ok=True)

t = open(os.path.join(BASE, 'SUTRA-INS-02_Telugu_Master_Script.md'), encoding='utf-8').read()
ep = t.split('### Episode 1:')[1].split('### Episode 2:')[0]
sections = [l.strip()[1:-1] for l in ep.splitlines() if l.strip().startswith('"') and l.strip().endswith('"')]

# Emotion map per section: (label, pace, temperature, pause_ms_between_sentences)
# Sarvam has no emotion tags, so emotion = pace + temperature (expressiveness) + pause length.
EMOTION = [
    ('HOOK - urgent, curious, ad-energy', 1.02, 0.85, 450),
    ('DISCLAIMER - serious, trustworthy, steady', 0.92, 0.45, 500),
    ('PROBLEM - concerned, emphatic', 0.98, 0.75, 400),
    ('CTA - warm, confident, motivating', 1.02, 0.80, 450),
]

plan = []  # (section_idx, text, pace, temp, pause)
for si, s in enumerate(sections):
    label, pace, temp, pause = EMOTION[si]
    sents = [p.strip() for p in re.split(r'(?<=[?.])(?<!\.\.)\s+(?=\S)', s) if p.strip()]
    # merge short sentences (e.g. the greeting) into the next one so nothing is clipped
    merged = []
    buf = ''
    for x in sents:
        buf = (buf + ' ' + x).strip()
        if len(buf) >= 60:
            merged.append(buf)
            buf = ''
    if buf:
        if merged:
            merged[-1] += ' ' + buf
        else:
            merged.append(buf)
    for i, m in enumerate(merged):
        last = i == len(merged) - 1
        p, tp, pa = pace, temp, pause
        if m.endswith('?'):
            p, tp, pa = pace + 0.02, min(0.9, temp + 0.1), 700   # rhetorical question: lift
        if re.search(r'\d', m):
            p -= 0.05                                              # slow down on numbers
        plan.append((si, m, round(p, 2), tp, 1000 if last else pa))

with open(os.path.join(out, 'emotion_plan.md'), 'w', encoding='utf-8') as f:
    f.write('# Episode 1 ad-style emotion plan\n\n')
    for i, (si, m, p, tp, pa) in enumerate(plan, 1):
        f.write(f'{i}. [{EMOTION[si][0]}] pace={p} temp={tp} pause={pa}ms\n   {m}\n\n')

H = {'api-subscription-key': KEY, 'Content-Type': 'application/json'}


def run(sp):
    frames, params = [], None
    for si, m, p, tp, pa in plan:
        body = {'text': m, 'target_language_code': 'te-IN', 'model': 'bulbul:v3', 'speaker': sp,
                'pace': p, 'temperature': tp, 'speech_sample_rate': 24000}
        d = json.loads(urllib.request.urlopen(
            urllib.request.Request('https://api.sarvam.ai/text-to-speech', json.dumps(body).encode(), H)).read())
        w = wave.open(io.BytesIO(base64.b64decode(d['audios'][0])))
        params = params or w.getparams()
        frames.append(w.readframes(w.getnframes()))
        frames.append(b'\x00' * (int(w.getframerate() * pa / 1000) * w.getsampwidth() * w.getnchannels()))
    fn = os.path.join(out, f'Episode1_1min_v3_{sp}.wav')
    o = wave.open(fn, 'wb')
    o.setparams(params)
    for f in frames:
        o.writeframes(f)
    o.close()
    print('SAVED', fn, os.path.getsize(fn), flush=True)


s0=[x for x in plan if x[0]==0]; s1=[x for x in plan if x[0]==1][:2]; s1[-1]=s1[-1][:4]+(1000,); plan=s0+s1; print('chunks', len(plan))
for sp in sys.argv[1:]:
    run(sp)

