import urllib.request, json, base64, os, re, wave, io, sys

BASE = r'C:\Users\chand\.gemini\antigravity\scratch\sutra-ins-02-telugu-script'
out = os.path.join(BASE, 'client_samples')
t = open(os.path.join(BASE, 'SUTRA-INS-02_Telugu_Master_Script.md'), encoding='utf-8').read()
ep = t.split('### Episode 1:')[1].split('### Episode 2:')[0]
sections = [l.strip()[1:-1] for l in ep.splitlines() if l.strip().startswith('"') and l.strip().endswith('"')]
H = {'api-subscription-key': 'sk_zdy3424h_Rw9CxTOJfm8tz2oVSNZu8rpW', 'Content-Type': 'application/json'}


def run(sp):
    frames, params = [], None
    for s in sections:
        # same settings as the sample the user approved: whole block, pace 0.95, default temperature
        p = {'text': s, 'target_language_code': 'te-IN', 'model': 'bulbul:v3', 'speaker': sp,
             'pace': 0.95, 'speech_sample_rate': 24000}
        d = json.loads(urllib.request.urlopen(
            urllib.request.Request('https://api.sarvam.ai/text-to-speech', json.dumps(p).encode(), H)).read())
        w = wave.open(io.BytesIO(base64.b64decode(d['audios'][0])))
        params = params or w.getparams()
        frames.append(w.readframes(w.getnframes()))
        frames.append(b'\x00' * (int(w.getframerate() * 0.8) * w.getsampwidth() * w.getnchannels()))
    fn = os.path.join(out, f'Episode1_v3_{sp}_natural.wav')
    o = wave.open(fn, 'wb')
    o.setparams(params)
    for f in frames:
        o.writeframes(f)
    o.close()
    print('SAVED', fn, os.path.getsize(fn), flush=True)


for sp in sys.argv[1:]:
    run(sp)
