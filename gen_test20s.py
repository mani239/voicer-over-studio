import os, io, json, base64, wave, urllib.request
from dotenv import load_dotenv

BASE = r'C:\Users\chand\.gemini\antigravity\scratch\sutra-ins-02-telugu-script'
load_dotenv(os.path.join(BASE, '.env'))
out = os.path.join(BASE, 'client_samples', 'test20s')
os.makedirs(out, exist_ok=True)

# ---------- Fish Audio: one ~20s sample with S2 emotion tags ----------
FISH_TEXT = (
    '[confident, warm] నమస్కారం. [pause] '
    'Health insurance card మీ wallet లో ఉంటే, hospital లో emergency వచ్చినప్పుడు... '
    '[curious] ఒక్క రూపాయి కూడా కట్టాల్సిన అవసరం లేదు అని మీరు నమ్ముతున్నారా? [pause] '
    '[serious] నిజానికి, ఈ రోజు మన దేశంలో జరుగుతున్న reality ఏంటంటే... [pause] '
    '[concerned, emphasis] insurance company ల దగ్గర చాలా claims reject అవుతున్నాయి, '
    'లేదా partial గా settle అవుతున్నాయి.'
)
FK = 'sk-fish-UiLMSzkKLWCfJbKJUWDThRNqkMJvMrZTdqulXjMgpla08LVuw'
body = {'text': FISH_TEXT, 'reference_id': 'd5fddc382ee94bb1ada92a77beb626b6', 'format': 'wav',
        'prosody': {'speed': 1.05, 'volume': 0}}
req = urllib.request.Request('https://api.fish.audio/v1/tts', json.dumps(body).encode(),
                             {'Authorization': 'Bearer ' + FK, 'Content-Type': 'application/json',
                              'model': 's2.1-pro-free'})
try:
    open(os.path.join(out, 'fish_Prakatana_20s_emotion.wav'), 'wb').write(urllib.request.urlopen(req).read())
    print('OK fish')
except urllib.error.HTTPError as e:
    print('ERR fish', e.code, e.read().decode()[:300])

# ---------- Sarvam v3: one male + one female, same 20s, no tags ----------
SK = os.environ['SARVAM_API_KEY']
CHUNKS = [
    ('నమస్కారం. Health insurance card మీ wallet లో ఉంటే, hospital లో emergency వచ్చినప్పుడు... '
     'ఒక్క రూపాయి కూడా కట్టాల్సిన అవసరం లేదు అని మీరు నమ్ముతున్నారా?', 1.0, 0.85, 800),
    ('నిజానికి, ఈ రోజు మన దేశంలో జరుగుతున్న reality ఏంటంటే... '
     'insurance company ల దగ్గర చాలా claims reject అవుతున్నాయి, లేదా partial గా settle అవుతున్నాయి.', 0.95, 0.7, 0),
]
for sp in ['shubh', 'pooja']:
    frames, params = [], None
    for text, pace, temp, pause in CHUNKS:
        b = {'text': text, 'target_language_code': 'te-IN', 'model': 'bulbul:v3', 'speaker': sp,
             'pace': pace, 'temperature': temp, 'speech_sample_rate': 24000}
        try:
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                'https://api.sarvam.ai/text-to-speech', json.dumps(b).encode(),
                {'api-subscription-key': SK, 'Content-Type': 'application/json'})).read())
        except urllib.error.HTTPError as e:
            print('ERR sarvam', sp, e.code, e.read().decode()[:200]); break
        w = wave.open(io.BytesIO(base64.b64decode(d['audios'][0])))
        params = params or w.getparams()
        frames.append(w.readframes(w.getnframes()))
        frames.append(b'\x00' * (int(w.getframerate() * pause / 1000) * w.getsampwidth() * w.getnchannels()))
    else:
        fn = os.path.join(out, f'sarvam_v3_{sp}_20s.wav')
        o = wave.open(fn, 'wb'); o.setparams(params)
        for f in frames: o.writeframes(f)
        o.close(); print('OK sarvam', sp)
