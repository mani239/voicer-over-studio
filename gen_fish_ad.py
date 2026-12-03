import os, re, io, json, wave, sys, urllib.request

BASE = r'C:\Users\chand\.gemini\antigravity\scratch\sutra-ins-02-telugu-script'
md = os.path.join(BASE, 'SUTRA-INS-02_Telugu_Master_Script.md')
t = open(md, encoding='utf-8').read()
head, rest = t.split('### Episode 1:', 1)
ep1, tail = rest.split('### Episode 2:', 1)

# Numbers/symbols the TTS read wrongly -> Telugu words. Wording unchanged, only script form.
FIX = [
    ('100%', 'వంద శాతం'),
    ('Episode 2 లో', 'ఎపిసోడ్ రెండు లో'),
    ('Episode 2', 'ఎపిసోడ్ రెండు'),
    ('2.5 నుండి 3 లక్షలు', 'రెండున్నర నుండి మూడు లక్షలు'),
    ('5 లక్షల', 'ఐదు లక్షల'),
    ('4 నుండి 5 pages', 'నాలుగు నుండి ఐదు pages'),
    ('45-minute', 'నలభై ఐదు నిమిషాల'),
    ('traps', 'ట్రాప్స్'),
]
for a, b in FIX:
    ep1 = ep1.replace(a, b)
open(md, 'w', encoding='utf-8').write(head + '### Episode 1:' + ep1 + '### Episode 2:' + tail)

sections = [l.strip()[1:-1] for l in ep1.splitlines() if l.strip().startswith('"') and l.strip().endswith('"')]
K = 'sk-fish-UiLMSzkKLWCfJbKJUWDThRNqkMJvMrZTdqulXjMgpla08LVuw'
out = os.path.join(BASE, 'client_samples', 'fish_ad_style')
os.makedirs(out, exist_ok=True)
SPEED = [1.08, 0.95, 1.0, 1.05]  # hook urgent, disclaimer steady, problem, CTA warm
voices = {
    'male_Venky': '2d3cced47ef44345b62e3b4224b9ad12',
    'male_Karthik': '3c4f38ade425426192794d5731bbef36',
    'male_MaleTelugu': '3fa40f9596bb4f0c8cd1d796eac43fa5',
    'female_Prakatana': 'd5fddc382ee94bb1ada92a77beb626b6',
    'female_Sravani': '37eadcf844804e9b83d7fc931368114e',
    'female_TeluguFemale1': '735a2e696d1d4131902f519a2759b31b',
}
for name, rid in voices.items():
    frames, params = [], None
    for i, s in enumerate(sections):
        body = {'text': s, 'reference_id': rid, 'format': 'wav', 'prosody': {'speed': SPEED[i], 'volume': 0}}
        req = urllib.request.Request('https://api.fish.audio/v1/tts', json.dumps(body).encode(),
                                     {'Authorization': 'Bearer ' + K, 'Content-Type': 'application/json',
                                      'model': 's2.1-pro-free'})
        w = wave.open(io.BytesIO(urllib.request.urlopen(req).read()))
        params = params or w.getparams()
        frames.append(w.readframes(w.getnframes()))
        frames.append(b'\x00' * (int(w.getframerate() * 0.8) * w.getsampwidth() * w.getnchannels()))
    fn = os.path.join(out, f'Episode1_AD_fish_{name}.wav')
    o = wave.open(fn, 'wb')
    o.setparams(params)
    for f in frames:
        o.writeframes(f)
    o.close()
    print('SAVED', fn, os.path.getsize(fn), flush=True)
